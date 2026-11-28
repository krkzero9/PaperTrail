"""CSV layout detection. Record CSVs may start with a metadata preamble ("Record,Staff directory",
"Source,...", "Further pages,no", then a blank line) before the real header. Nothing about the columns is
hard-coded: header line, delimiter and column names are read from the file."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from pathlib import Path

PREAMBLE_SCAN_LINES = 25
_DELIMITERS = [",", ";", "\t", "|"]


@dataclass
class CsvLayout:
    path: Path
    header_line: int          # 0-based physical line index of the header
    delimiter: str
    columns: list[str]
    preamble: dict[str, str] = field(default_factory=dict)
    encoding: str = "utf-8"   # utf-8 (BOM allowed), else cp1252 or latin-1


def detect_encoding(path: Path) -> str:
    """utf-8 if the whole file decodes as UTF-8, else cp1252 (Windows exports), else latin-1 (never fails)."""
    import codecs
    dec = codecs.getincrementaldecoder("utf-8")()
    try:
        with path.open("rb") as fh:
            while chunk := fh.read(4 * 1024 * 1024):
                dec.decode(chunk)
            dec.decode(b"", final=True)
        return "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        path.read_bytes().decode("cp1252")
        return "cp1252"
    except UnicodeDecodeError:
        return "latin-1"


def _read_head(path: Path, n: int, encoding: str = "utf-8") -> list[str]:
    lines: list[str] = []
    with path.open("r", encoding="utf-8-sig" if encoding == "utf-8" else encoding, newline="") as fh:
        for line in fh:
            lines.append(line.rstrip("\r\n"))
            if len(lines) >= n:
                break
    return lines


def split_line(line: str, delimiter: str) -> list[str]:
    rows = list(csv.reader(io.StringIO(line), delimiter=delimiter))
    return rows[0] if rows else []


def detect_delimiter(line: str) -> str:
    best, best_count = ",", 0
    for d in _DELIMITERS:
        count, in_quotes = 0, False
        for ch in line:
            if ch == '"':
                in_quotes = not in_quotes
            elif ch == d and not in_quotes:
                count += 1
        if count > best_count:
            best, best_count = d, count
    return best


def _non_empty_fields(line: str) -> int:
    return sum(1 for f in split_line(line, detect_delimiter(line)) if f.strip())


def detect_header_line(head: list[str]) -> int:
    """Header = first non-blank line after the first blank line, when every line before that blank looks
    like "key,value" (at most 2 non-empty fields). Otherwise the header is the first non-blank line."""
    first_blank = next((i for i, line in enumerate(head) if not line.strip()), None)
    first_content = next((i for i, line in enumerate(head) if line.strip()), 0)
    if first_blank is None or first_blank < first_content:
        return first_content
    if any(_non_empty_fields(head[j]) > 2 for j in range(first_content, first_blank)):
        return first_content
    return next((k for k in range(first_blank, len(head)) if head[k].strip()), len(head))


def unique_names(raw: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for i, name in enumerate(raw):
        name = (name or "").strip().replace("﻿", "") or f"column_{i + 1}"
        candidate, n = name, 2
        while candidate.lower() in seen or candidate.lower() == "_row":
            candidate = f"{name}_{n}"
            n += 1
        seen.add(candidate.lower())
        out.append(candidate)
    return out


def inspect_csv(path: Path) -> CsvLayout:
    encoding = detect_encoding(path)
    head = _read_head(path, PREAMBLE_SCAN_LINES + 1, encoding)
    header_idx = detect_header_line(head)
    header = head[header_idx] if header_idx < len(head) else ""
    delimiter = detect_delimiter(header)
    preamble: dict[str, str] = {}
    for line in head[:header_idx]:
        parts = split_line(line, detect_delimiter(line))
        if parts and parts[0].strip():
            key, value = parts[0].strip(), " ".join(p.strip() for p in parts[1:])
            preamble[key] = f"{preamble[key]} | {value}" if key in preamble else value
    return CsvLayout(path=path, header_line=header_idx, delimiter=delimiter,
                     columns=unique_names(split_line(header, delimiter)), preamble=preamble, encoding=encoding)
