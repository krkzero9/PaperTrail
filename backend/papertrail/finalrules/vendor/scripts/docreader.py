"""Wording-independent document and record reader for rules.py.

All client wording lives in scripts/field_aliases.json (labels, table columns, record headers, values, phrases, formats,
document kinds). Code asks for an internal field name; this module finds it under any alias, with any separator
("Label | value", "Label: value", "Label,value", tab, or the value on the next line), case-insensitive.
A self-check records which required fields were never found, and the labels that were seen instead.
"""
import csv
import io
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

CFG = json.loads((Path(__file__).with_name("field_aliases.json")).read_text(encoding="utf-8"))
FMT = CFG["formats"]
PID = FMT["person_id"]
ACCT = re.compile(rf"\b({FMT['account']})\b")
NAME = re.compile(rf"\b({FMT['person_name']})\b")
ADDR = re.compile(rf"\b({FMT['address']})")
DATE = FMT["date"]
CUR = FMT["currency"]
NONE = {x.lower() for x in FMT["none"]}
SEP = r"[ \t]*(?:\||:|,|\t)[ \t]*"


def _aliases(section, key):
    return [key] + [a for a in CFG[section].get(key, []) if a.lower() != key.lower()]


def is_none(v):
    return not v or v.strip().lower() in NONE


def fld(t, key):
    """Value of a labelled field, under any alias and separator. Empty string if absent."""
    for a in _aliases("labels", key):
        lab = re.escape(a).replace(r"\ ", r"\s+")
        m = re.search(rf"(?im)^[ \t]*{lab}{SEP}(?!\s*$)([^\n|]+?)[ \t]*(?:\|.*)?$", t) or \
            re.search(rf"(?im)^[ \t]*{lab}[ \t]*\n[ \t]*([^\n|]+?)[ \t]*$", t)
        if m and m.group(1).strip():
            return m.group(1).strip().strip('"')
    return ""


def has_label(t, key):
    return any(re.search(rf"(?im)^[ \t]*{re.escape(a)}\b", t) for a in _aliases("labels", key))


def section(t, start_key, end_key=None):
    """Text between a section heading (any alias) and the next heading (any alias)."""
    s = next((m for a in _aliases("labels", start_key) for m in [re.search(rf"(?im)^[ \t]*{re.escape(a)}\b.*$", t)] if m), None)
    if not s:
        return ""
    rest = t[s.end():]
    if end_key:
        e = next((m for a in _aliases("labels", end_key) for m in [re.search(rf"(?im)^[ \t]*{re.escape(a)}\b", rest)] if m), None)
        if e:
            rest = rest[:e.start()]
    return rest


def cells(line):
    """Split a table row on | , or tab (whichever the row uses)."""
    for sep in ("|", "\t"):
        if sep in line:
            parts = [c.strip() for c in line.split(sep)]
            if ": " in parts[0]:  # "Label: first cell | next cell" layouts
                parts = [x.strip() for x in parts[0].split(": ", 1)] + parts[1:]
            return parts
    return [c.strip() for c in next(csv.reader([line]))] if "," in line else [line.strip()]


def _col_key(cell, wanted):
    c = cell.strip().lower()
    for key in list(wanted) + [k for k in CFG["columns"] if k not in wanted]:
        if c in [a.lower() for a in _aliases("columns", key)]:
            return key
    return None


def table_rows(t, wanted):
    """Rows (dicts keyed by internal column names) of the first table whose header covers all `wanted` columns."""
    lines = t.splitlines()
    for i, line in enumerate(lines):
        hdr = cells(line)
        keys, used = [], set()
        for c in hdr:  # first column wins when two headers share an alias
            k = _col_key(c, wanted)
            keys.append(None if k in used else k)
            used.add(k)
        if all(k in keys for k in wanted):
            out = []
            for row in lines[i + 1:]:
                if not row.strip():
                    break
                vals = cells(row)
                if len(vals) < len(wanted):
                    break
                r = {k: v for k, v in zip(keys, vals) if k}
                if not all(is_none(v) for v in r.values()):
                    out.append(r)
            return out
    return []


def val(key, v):
    """True if v is one of the wordings of the internal value `key`."""
    return (v or "").strip().lower() in [a.lower() for a in _aliases("values", key)]


def phrase(key, text):
    """The first wording of phrase `key` found in text (case-insensitive), or ''."""
    for a in _aliases("phrases", key):
        if re.search(re.escape(a), text or "", re.I):
            return a
    return ""


def pid_name(s):
    m = re.search(rf"^(.+?)\s*\(({PID})\)", s or "")
    return (m.group(1).strip(), m.group(2)) if m else ((s or "").strip(), "")


def kind_of(filename, text):
    base = filename.lower()
    for k, spec in CFG["doc_kinds"].items():
        if any(base.startswith(p) for p in spec["prefixes"]):
            return k
    head = text[:400].lower()
    for k, spec in CFG["doc_kinds"].items():
        if any(tt in head for tt in spec["titles"]):
            return k
    return base.split("-")[0]


def record_table(path):
    """A records CSV (preamble lines skipped) with headers renamed to internal names."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    start = next((i for i, l in enumerate(lines) if not l.strip()), -1) + 1
    rows = list(csv.DictReader(io.StringIO("\n".join(lines[start:]))))
    ren = {}
    for col in (rows[0].keys() if rows else []):
        for key in CFG["record_columns"]:
            if col.strip().lower() in [a.lower() for a in _aliases("record_columns", key)]:
                ren[col] = key
                break
    return [{ren.get(k, k): v for k, v in r.items()} for r in rows]


# ---------- self-check ----------
_seen = defaultdict(Counter)   # kind -> field -> docs where found
_ndocs = Counter()
_labels = defaultdict(Counter)  # kind -> labels seen (for adapting aliases)


def observe(kind, t):
    req = CFG["required_fields"].get(kind)
    if not req:
        return
    _ndocs[kind] += 1
    for f in req:
        if fld(t, f):
            _seen[kind][f] += 1
    for m in re.finditer(r"(?m)^[ \t]*([A-Z][A-Za-z /()'.-]{2,45}?)[ \t]*(?:\||:|,|\t|\n)", t):
        _labels[kind][m.group(1).strip()] += 1


def self_check():
    problems = []
    for kind, n in _ndocs.items():
        for f in CFG["required_fields"][kind]:
            if _seen[kind][f] == 0:
                seen = ", ".join(l for l, _ in _labels[kind].most_common(25))
                problems.append(f"{kind}: field '{f}' found in 0 of {n} documents. Labels seen: {seen}")
    return problems
