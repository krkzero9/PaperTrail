"""Extraction audit: find documents the code parser read badly, and fill them with tier 1 (config llm.extract_audit).

A layout the parser does not know fails silently: the document looks complete but a field is missing (e.g. the
"Accepted by ....: name" goods receipt). Two safeguards:

1. Coverage (free): how much of each document's visible text landed in fields/tables. Text that repeats across many
   documents (letterhead, issuer address; ids and numbers masked) is ignored. Below min_coverage -> model fill.
2. Spot check (tier 1, one document per type, the lowest-coverage one): the model extracts the same document and
   every value it finds is looked up in the code facts. Agreement below min_agreement -> every document of that
   type gets a model fill.

Model fill = tier 1 reads the document text, and only labels the code did NOT produce are added (code values win:
they are exact copies). Each filled document records which fields came from the model. Cached like all model calls.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database
from papertrail.llm.extract import SCHEMA, SYSTEM
from papertrail.llm.extract_code import _Html
from papertrail.llm.models import GeminiModel, JsonModel, ModelUnavailable

_MASK = re.compile(r"[A-Za-z]{2,}-?[\d-]{3,}|\d[\d,.]*")


def _mask(x: str) -> str:
    return _MASK.sub("#", x)


def _norm(x: str) -> str:
    return " ".join(re.sub(r"[^\w@.-]+", " ", (x or "").lower()).split())


def _ddl(db: Database) -> None:
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.extract_audit (
            dataset VARCHAR, document_id VARCHAR, doc_type VARCHAR, coverage DOUBLE, spot_agreement DOUBLE,
            missed_json VARCHAR, action VARCHAR, model_fields_json VARCHAR, audited_at TIMESTAMP DEFAULT current_timestamp,
            PRIMARY KEY (dataset, document_id))""")


def _docs(db: Database, dataset: str) -> list[dict]:
    from papertrail.llm.extract import _ddl as _facts_ddl
    _facts_ddl(db)                   # a fresh database has no documents read yet: no table, nothing to check
    with db.connect() as con:
        rows = con.execute(f"""SELECT d.document_id, d.filename, d.local_path, f.sha256, f.facts_json
                               FROM {APP_SCHEMA}.documents d JOIN {APP_SCHEMA}.doc_facts f
                                 ON f.dataset = d.dataset AND f.document_id = d.document_id
                               WHERE d.dataset = ? AND f.tier = 0 AND f.status = 'ok'""", [dataset]).fetchall()
    return [{"document_id": r[0], "filename": r[1], "path": r[2], "sha": r[3], "facts": json.loads(r[4])} for r in rows]


def coverages(docs: list[dict], boilerplate_share: float) -> dict[str, tuple[float, list[str]]]:
    """document_id -> (coverage without letterhead, pieces of real text the code missed)."""
    with_cov = [d for d in docs if isinstance(d["facts"].get("coverage"), dict)]
    # letterhead is shared ACROSS document types; a broken layout's labels repeat only WITHIN one type, so text
    # counts as letterhead only when it appears in >= 3 types (and >= boilerplate_share of all documents)
    df, types = Counter(), defaultdict(set)
    for d in with_cov:
        for m in {_mask(x) for x in d["facts"]["coverage"]["missed"]}:
            df[m] += 1
            types[m].add(d["facts"].get("doc_type", ""))
    boiler = {m for m, c in df.items() if len(types[m]) >= 3 and c >= boilerplate_share * len(with_cov)}
    out = {}
    for d in with_cov:
        c = d["facts"]["coverage"]
        b = sum(len(m) for m in c["missed"] if _mask(m) in boiler)
        real = [m for m in c["missed"] if _mask(m) not in boiler]
        out[d["document_id"]] = (round(c["got"] / max(1, c["total"] - b), 3), real)
    return out


def _text(path: str) -> str:
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    if not path.lower().endswith((".html", ".htm")):
        return raw
    p = _Html()
    p.feed(raw)
    return " | ".join(p.text)


AUDIT_SYSTEM = SYSTEM + (" This is a check of another parser: for every table give its column headers and at most "
                         "3 rows (never more). Give every labelled field, including ones in headers or address blocks.")


def _model_fields(model: JsonModel, d: dict, max_chars: int) -> dict[str, str]:
    r = model.generate_json(tier=1, step="extract_audit", system=AUDIT_SYSTEM, schema=SCHEMA, case=d["document_id"],
                            prompt=f"Document file name: {d['filename']}\nDocument text:\n<<<\n{_text(d['path'])[:max_chars]}\n>>>")
    out = {f["label"]: str(f["value"]) for f in r.data.get("fields", []) if f.get("label") and f.get("value") not in (None, "")}
    for t in r.data.get("tables", []):           # tables: compared by their column headers
        cols = [c for c in t.get("columns", []) if c]
        if cols:
            out.setdefault("_table:" + " / ".join(cols[:6]), " ; ".join(" ".join(x) for x in t.get("rows", [])[:2]))
    return out


def conflicts(code_facts: dict, model_fields: dict[str, str]) -> list[dict]:
    """Same label in both, different value: the code may have paired a label with the wrong value. Reported, never
    overwritten (code values are exact copies; the model may be the one that is wrong)."""
    code = {_norm(k): v for k, v in code_facts.get("fields", {}).items()}
    out = []
    for k, v in model_fields.items():
        cv = code.get(_norm(k))
        if k.startswith("_table:") or cv is None:
            continue
        a, b = _norm(cv), _norm(v)
        if a and b and a not in b and b not in a:
            out.append({"label": k, "code": cv[:80], "model": v[:80]})
    return out


def missed_tables(code_facts: dict, model_fields: dict[str, str]) -> list[str]:
    """Model tables most of whose column headers the code captured nowhere."""
    blob = _code_blob(code_facts)
    out = []
    for k in model_fields:
        if k.startswith("_table:"):
            cols = [_norm(c) for c in k[7:].split(" / ") if _norm(c)]
            if cols and sum(c in blob for c in cols) < len(cols) / 2:
                out.append(k[7:])
    return out


def _code_blob(code_facts: dict) -> str:
    parts = [code_facts.get("title") or ""]
    for k, v in code_facts.get("fields", {}).items():
        parts += [k, v]
    for t in code_facts.get("tables", []):
        parts += list(t.get("columns") or []) + [c for r in t.get("rows", []) for c in r]
    return _norm(" ".join(parts))


def code_missed(code_facts: dict, model_fields: dict[str, str], real_missed: list[str]) -> dict[str, str]:
    """Model fields whose value the code did not capture AND that sit in the document's real (non-letterhead)
    uncaptured text. Values found nowhere in that text are letterhead or paraphrase: ignored."""
    blob = _code_blob(code_facts)
    real = _norm(" | ".join(real_missed))
    # labels the code saw next to an EMPTY cell: the cell is empty, a model value there is pairing unrelated text
    empty = {_norm(k) for k, v in code_facts.get("fields", {}).items() if not _norm(v)}
    out = {}
    for k, v in model_fields.items():
        nv = _norm(v)
        if k.startswith("_table:") or len(nv) < 2 or nv in blob or _norm(k) in empty or _norm(k) == nv:
            continue
        if nv in real:
            out[k] = v
    return out


def agreement(code_facts: dict, model_fields: dict[str, str], real_missed: list[str]) -> tuple[float, list[str]]:
    """Share of the model's (non-letterhead) values and tables the code also captured correctly; the problems.
    Problems = values the code missed, labels with a conflicting value, whole tables the code missed."""
    blob = _code_blob(code_facts)
    missed = list(code_missed(code_facts, model_fields, real_missed))
    bad = [c["label"] for c in conflicts(code_facts, model_fields)]
    tabs = missed_tables(code_facts, model_fields)
    counted = [k for k, v in model_fields.items() if not k.startswith("_table:") and len(_norm(v)) >= 2
               and (_norm(v) in blob or k in missed)] + [k for k in model_fields if k.startswith("_table:")]
    problems = sorted(set(missed) | set(bad)) + ["table: " + t for t in tabs]
    if not counted:
        return 1.0, []
    return round(max(0.0, 1 - len(problems) / len(counted)), 3), problems


def _fill(db: Database, dataset: str, d: dict, model_fields: dict[str, str], model_name: str,
          real_missed: list[str]) -> list[str]:
    f = d["facts"]
    have = {_norm(k) for k in f.get("fields", {})}
    added = []
    for k, v in code_missed(f, model_fields, real_missed).items():
        if _norm(k) in have:
            continue
        f.setdefault("fields", {})[k] = v
        added.append(k)
    if added:
        f["model_filled"] = {"model": model_name, "fields": added}
        with db.write() as con:
            con.execute(f"UPDATE {APP_SCHEMA}.doc_facts SET facts_json = ? WHERE dataset = ? AND document_id = ? AND sha256 = ?",
                        [json.dumps(f), dataset, d["document_id"], d["sha"]])
    return added


def run_audit(settings: Settings, db: Database, dataset: str, model: JsonModel | None = None,
              use_model: bool = True) -> dict:
    """use_model=False: free coverage check only; low-coverage documents are flagged for the auditor, not read."""
    require_dataset(dataset)
    cfg = settings.llm.extract_audit
    _ddl(db)
    docs = _docs(db, dataset)
    cov = coverages(docs, cfg.boilerplate_share)
    by_type: dict[str, list[dict]] = {}
    for d in docs:
        by_type.setdefault(d["facts"].get("doc_type", "document"), []).append(d)
    m = model or GeminiModel(settings, db, dataset)
    spot: dict[str, tuple[float, list[str], str]] = {}
    model_cache: dict[str, dict[str, str]] = {}
    errors: list[str] = []

    def read(d: dict) -> dict[str, str] | None:
        if d["document_id"] not in model_cache:
            try:
                model_cache[d["document_id"]] = _model_fields(m, d, settings.llm.max_doc_chars)
            except ModelUnavailable as e:
                errors.append(str(e))
                return None
        return model_cache[d["document_id"]]

    if not use_model:      # rules-only re-run: keep the last model spot checks instead of forgetting them
        with db.connect() as con:
            for t, a, doc in con.execute(f"""SELECT doc_type, any_value(spot_agreement), '' FROM {APP_SCHEMA}.extract_audit
                                            WHERE dataset = ? AND spot_agreement IS NOT NULL GROUP BY 1""", [dataset]).fetchall():
                spot[t] = (a, [], doc)
    if cfg.spot_check and use_model:
        for t, ds in by_type.items():
            sample = min(ds, key=lambda d: cov.get(d["document_id"], (1.0, []))[0])
            mf = read(sample)
            if mf is not None:
                a, missed = agreement(sample["facts"], mf, cov.get(sample["document_id"], (1.0, []))[1])
                spot[t] = (a, missed, sample["document_id"])
    rows, filled = [], {}
    kept = {}
    for d in docs:
        t = d["facts"].get("doc_type", "document")
        c, real = cov.get(d["document_id"], (1.0, []))
        weak_type = t in spot and spot[t][0] < cfg.min_agreement
        # one layout per type: a clean spot check on the type's LOWEST-coverage document clears the type; low coverage
        # only triggers a read where no spot check exists (spot check off, or the model failed on that type)
        action = "fill" if weak_type or (c < cfg.min_coverage and t not in spot) else "ok"
        added: list[str] = []
        prior = (d["facts"].get("model_filled") or {}).get("fields", [])
        if not use_model and action == "fill":
            action = "fill" if prior else "flagged_rules_only"
            added = list(prior)
            if prior:
                kept[d["document_id"]] = added
        if action == "fill" and use_model:
            mf = model_cache.get(d["document_id"]) if d["document_id"] in model_cache else read(d)
            if mf is None:
                action = "fill_skipped_no_model"
            else:
                added = _fill(db, dataset, d, mf, "tier1", real)
                filled[d["document_id"]] = added
        rows.append([dataset, d["document_id"], t, c, spot[t][0] if t in spot else None, json.dumps(real[:10]),
                     action, json.dumps(added)])
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.extract_audit WHERE dataset = ?", [dataset])
        if rows:
            con.executemany(f"INSERT INTO {APP_SCHEMA}.extract_audit VALUES (?, ?, ?, ?, ?, ?, ?, ?, current_timestamp)", rows)
    return {"documents": len(docs), "types": len(by_type),
            "spot_checks": {t: {"agreement": a, "problems": ms[:6], "document_id": doc} for t, (a, ms, doc) in spot.items()},
            "conflicts": {} if not use_model else {t: conflicts(next(d for d in by_type[t] if d["document_id"] == doc)["facts"], model_cache[doc])
                          for t, (_, _, doc) in spot.items() if doc in model_cache
                          and conflicts(next(d for d in by_type[t] if d["document_id"] == doc)["facts"], model_cache[doc])},
            "low_coverage": sorted((d, c) for d, (c, _) in cov.items() if c < cfg.min_coverage),
            "filled": {k: v for k, v in (filled or kept).items() if v}, "model_reads": len(model_cache),
            "errors": sorted(set(errors))[:3]}
