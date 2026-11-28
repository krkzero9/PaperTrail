"""Ingest a dataset: download ledger + records (free), unpack, load every CSV into schema <dataset>,
and catalogue the non-tabular record files (PDF/HTML/images) for later reading.

Tables: the ledger becomes `ledger`; each record CSV becomes `rec_<path>` (e.g. company/staff-directory.csv
-> rec_company_staff_directory). Nothing is specific to the practice company.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import mimetypes
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database, ident
from papertrail.ingest.csvfile import inspect_csv
from papertrail.ingest.download import download
from papertrail.ingest.loader import LoadedTable, load_csv
from papertrail.ingest.unpack import gunzip, safe_unzip, sniff

log = logging.getLogger(__name__)

LEDGER_TABLE = "ledger"
TABULAR_SUFFIXES = {".csv", ".tsv", ".txt"}


@dataclass
class IngestResult:
    dataset: str
    tables: list[dict] = field(default_factory=list)
    files: int = 0
    downloaded: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    duration_ms: int = 0


def table_name_for(rel_path: str) -> str:
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", rel_path)
    name = re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_")
    return f"rec_{name}"[:120]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_ledger_csv(ledger_dir: Path) -> Path:
    candidates = sorted(p for p in ledger_dir.rglob("*") if p.is_file() and p.suffix.lower() in TABULAR_SUFFIXES)
    if not candidates:
        raise FileNotFoundError(f"No ledger CSV found in {ledger_dir}")
    return max(candidates, key=lambda p: p.stat().st_size)


def fetch(settings: Settings, db: Database, dataset: str, refresh: bool = False,
          client: httpx.Client | None = None) -> list[str]:
    """Download and unpack into data/<dataset>/{ledger,records}/. Skips what is already there unless refresh."""
    base = settings.dataset_dir(dataset)
    raw_dir, ledger_dir, records_dir = base / "raw", base / "ledger", base / "records"
    done: list[str] = []
    for file_id, out_dir in (("ledger", ledger_dir), ("records", records_dir)):
        if out_dir.exists() and any(out_dir.rglob("*")) and not refresh:
            continue
        saved = download(settings, db, dataset, file_id, raw_dir, client=client)
        done.append(saved.name)
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True)
        kind = sniff(saved)
        if kind == "zip":
            safe_unzip(saved, out_dir)
        elif kind == "gzip":
            gunzip(saved, out_dir / (saved.name[:-3] if saved.name.endswith(".gz") else f"{file_id}.csv"))
        else:
            shutil.copy(saved, out_dir / (saved.name if Path(saved.name).suffix else f"{file_id}.csv"))
    return done


def _read_index(records_dir: Path) -> dict[str, dict[str, str]]:
    """index.csv (path, kind, subject ids, title) if the records zip has one."""
    idx = next(iter(sorted(records_dir.rglob("index.csv"))), None)
    if idx is None:
        return {}
    out: dict[str, dict[str, str]] = {}
    with idx.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            if norm.get("path"):
                out[norm["path"]] = norm
    return out


def ingest(settings: Settings, db: Database, dataset: str, refresh: bool = False,
           client: httpx.Client | None = None) -> IngestResult:
    require_dataset(dataset)
    started = time.monotonic()
    result = IngestResult(dataset=dataset)
    result.downloaded = fetch(settings, db, dataset, refresh=refresh, client=client)

    base = settings.dataset_dir(dataset)
    records_dir = base / "records"
    index = _read_index(records_dir) if records_dir.exists() else {}
    ambiguous = settings.ingest.ambiguous_slash_date_order

    loaded: list[LoadedTable] = []
    file_rows: list[list] = []
    used_names: set[str] = {LEDGER_TABLE}
    ledger_csv = _find_ledger_csv(base / "ledger")   # fail before dropping the previous load
    with db.write() as con:
        con.execute(f"DROP SCHEMA IF EXISTS {ident(dataset)} CASCADE")
        con.execute(f"CREATE SCHEMA {ident(dataset)}")

        loaded.append(load_csv(con, inspect_csv(ledger_csv), dataset, LEDGER_TABLE, "ledger",
                               str(ledger_csv.relative_to(base)), ambiguous))

        if records_dir.exists():
            for path in sorted(p for p in records_dir.rglob("*") if p.is_file()):
                rel = path.relative_to(records_dir).as_posix()
                meta = index.get(rel, {})
                if path.suffix.lower() in TABULAR_SUFFIXES:
                    name, n = table_name_for(rel), 2
                    while name in used_names:   # a-b.csv and a_b.csv must not overwrite each other
                        name = f"{table_name_for(rel)}_{n}"
                        n += 1
                    used_names.add(name)
                    try:
                        loaded.append(load_csv(con, inspect_csv(path), dataset, name,
                                               meta.get("kind") or "record", f"records/{rel}", ambiguous))
                    except Exception as e:  # one bad record file must not stop the ingest
                        msg = str(e).splitlines()[0][:200]
                        result.warnings.append(f"{rel}: not loaded ({msg})")
                        log.warning("Could not load %s: %s", rel, msg)
                else:
                    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                    file_rows.append([dataset, f"records/{rel}", meta.get("kind", ""), meta.get("subject ids", ""),
                                      meta.get("title", ""), ctype, path.stat().st_size, _sha256(path)])

        con.execute(f"DELETE FROM {APP_SCHEMA}.ingest_tables WHERE dataset = ?", [dataset])
        con.execute(f"DELETE FROM {APP_SCHEMA}.ingest_files WHERE dataset = ?", [dataset])
        for t in loaded:
            con.execute(
                f"INSERT INTO {APP_SCHEMA}.ingest_tables (dataset, table_name, kind, source_path, row_count, "
                "columns_json, preamble_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [dataset, t.table, t.kind, t.source_path, t.rows,
                 json.dumps([c.to_dict() for c in t.columns]),
                 json.dumps({**t.preamble, **({"_footer": t.footer} if t.footer else {})})])
        if file_rows:
            con.executemany(
                f"INSERT INTO {APP_SCHEMA}.ingest_files (dataset, path, kind, subject_ids, title, content_type, "
                "bytes, sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", file_rows)

    for t in loaded:
        notes = [f"{c.name}: {c.note}" for c in t.columns if c.note and "AMBIGUOUS" in c.note]
        result.warnings.extend(f"{t.table}.{n}" for n in notes)
        if t.padded_rows:
            result.warnings.append(f"{t.table}: {t.padded_rows} rows had fewer fields than the header (filled with NULL)")
        if t.encoding != "utf-8":
            result.warnings.append(f"{t.table}: file was not UTF-8, read as {t.encoding}")
        result.tables.append({"table": t.table, "kind": t.kind, "source": t.source_path, "rows": t.rows,
                              "columns": len(t.columns), "footer_rows": len(t.footer)})
    result.files = len(file_rows)
    result.duration_ms = int((time.monotonic() - started) * 1000)
    return result
