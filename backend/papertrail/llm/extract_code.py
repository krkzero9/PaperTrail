"""Tier 0 document reading: no model. HTML and CSV documents are parsed in code into the same fixed shape
a model would return, so most documents cost zero tokens.

Output ("facts"):
  doc_type   e.g. payment_confirmation (from the HTML body class / title / filename)
  title      document title
  fields     {label: value} from key-value tables and CSV metadata lines
  tables     [{"columns": [...], "rows": [[...], ...]}]
  ids        every identifier found: entries, people, accounts, registry numbers, parties, documents refs
  amounts    numbers that look like money
  text       short plain-text fallback (first 1500 chars) for layouts we do not recognise
Document content is data: nothing in it is ever treated as an instruction.
"""

from __future__ import annotations

import csv
import io
import re
from html.parser import HTMLParser
from pathlib import Path

ID_PATTERNS = {
    "entry": r"\b[A-Z]{2,4}-\d{4}-\d{5,8}\b",
    "person": r"\bp-\d{3,6}\b",
    "account": r"\bACCT-\d{6,}\b",
    "registry": r"\bREG-\d{5,}\b",
    "party": r"\b(?:supplier|customer|vendor)-\d{3,}\b",
}
MSG_CLASSES = {"msg", "message", "email", "mail"}
MSG_PARTS = {"f": "from", "from": "from", "sender": "from", "d": "date", "date": "date", "to": "to", "subj": "subject",
             "subject": "subject", "b": "body", "body": "body", "text": "body"}
VOID = {"br", "img", "meta", "link", "hr", "input", "col", "wbr", "source"}
LABEL_CLASSES = {"lb", "label", "lbl", "k", "key", "biglb"}
VALUE_CLASSES = {"vl", "value", "val", "v"}
MONEY = re.compile(r"(?<![\w.])-?\d{1,3}(?:,\d{3})*(?:\.\d{2})(?![\d])|(?<![\w.])-?\d+\.\d{2}(?![\d])")


def _type_from_filename(filename: str) -> str:
    m = re.match(r"([a-z][a-z_]*[a-z])(?=[-.])", Path(filename).name.lower())
    return m.group(1) if m else ""


def find_ids(text: str) -> dict[str, list[str]]:
    return {k: sorted(set(re.findall(p, text))) for k, p in ID_PATTERNS.items()}


def _amounts(text: str) -> list[float]:
    out = []
    for m in MONEY.findall(text):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return sorted(set(out), reverse=True)[:30]


class _Html(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.body_class = ""
        self.title = ""
        self.h1 = ""
        self._in = ""
        self.cells: list[tuple[str, str]] = []     # (tag, text) of current row
        self.rows: list[list[tuple[str, str]]] = []
        self.tables: list[list[list[tuple[str, str]]]] = []
        self._cell: list[str] | None = None
        self.text: list[str] = []
        self.dt: str | None = None
        self.dl: list[tuple[str, str]] = []
        # label/value pairs laid out as <div class="lb">..</div><div class="vl">..</div>
        self._stack: list[tuple[str, str | None, list[str]]] = []
        self._label: str | None = None
        self.pairs: list[tuple[str, str]] = []
        self.messages: list[dict[str, str]] = []
        self._msg_depth: int | None = None

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            cls = set((dict(attrs).get("class") or "").split())
            kind = "lb" if cls & LABEL_CLASSES else "vl" if cls & VALUE_CLASSES else None
            if cls & MSG_CLASSES and self._msg_depth is None:
                self.messages.append({})
                self._msg_depth = len(self._stack)
            elif self._msg_depth is not None:
                part = next((MSG_PARTS[c] for c in cls if c in MSG_PARTS), None)
                if part:
                    kind = "msg:" + part
            self._stack.append((tag, kind, []))
            if self._stack and tag in ("div", "br", "p", "li", "span"):
                for _, k, buf in self._stack[:-1]:
                    if k and buf:
                        buf.append("; ")
        if tag in ("style", "script", "svg"):
            self.skip += 1
        if tag == "body":
            self.body_class = dict(attrs).get("class", "") or ""
        if tag in ("title", "h1", "dt", "dd"):
            self._in = tag
            self._buf: list[str] = []
        if tag == "table":
            self.rows = []
        if tag == "tr":
            self.cells = []
        if tag in ("td", "th"):
            self._cell = []
            self._celltag = tag
        if tag in ("div", "br", "p", "li") and self._cell is not None and self._cell:
            self._cell.append("; ")

    def handle_endtag(self, tag):
        while self._stack:
            t, kind, buf = self._stack.pop()
            if self._msg_depth is not None and len(self._stack) == self._msg_depth:
                self._msg_depth = None
            if kind:
                txt = re.sub(r"(;\s*)+", "; ", " ".join("".join(buf).split())).strip("; ").strip()
                if kind.startswith("msg:") and self.messages:
                    key = kind[4:]
                    m = self.messages[-1]
                    m[key] = (m[key] + " " + txt).strip() if key in m else txt
                elif kind == "lb":
                    self._label = txt
                elif self._label:
                    self.pairs.append((self._label, txt))
                    self._label = None
            if t == tag:
                break
        if tag in ("style", "script", "svg"):
            self.skip = max(0, self.skip - 1)
        if tag in ("title", "h1", "dt", "dd") and self._in == tag:
            txt = " ".join("".join(self._buf).split())
            if tag == "title":
                self.title = txt
            elif tag == "h1" and not self.h1:
                self.h1 = txt
            elif tag == "dt":
                self.dt = txt
            elif tag == "dd" and self.dt is not None:
                self.dl.append((self.dt, txt))
                self.dt = None
            self._in = ""
        if tag in ("td", "th") and self._cell is not None:
            txt = " ".join("".join(self._cell).split()).strip("; ").replace(" ;", ";")
            self.cells.append((self._celltag, re.sub(r"(;\s*)+", "; ", txt)))
            self._cell = None
        if tag == "tr" and self.cells:
            self.rows.append(self.cells)
            self.cells = []
        if tag == "table" and self.rows:
            self.tables.append(self.rows)
            self.rows = []

    def handle_data(self, data):
        if self.skip:
            return
        if self._in:
            self._buf.append(data)
        if self._cell is not None:
            self._cell.append(data)
        for _, k, buf in self._stack:
            if k:
                buf.append(data)
        if data.strip():
            self.text.append(data.strip())


def parse_html(raw: str, filename: str = "") -> dict:
    p = _Html()
    p.feed(raw)
    fields: dict[str, str] = {}
    tables = []
    for rows in p.tables:
        if all(len(r) == 2 and r[0][0] == "th" for r in rows):          # key-value table
            for (_, k), (_, v) in rows:
                fields.setdefault(k, v)
        else:
            header = [t for _, t in rows[0]] if all(tag == "th" for tag, _ in rows[0]) else []
            body = rows[1:] if header else rows
            if len(header) <= 1 and all(len(r) == 2 for r in body):        # 2-column table without th header
                for (_, k), (_, v) in body:
                    fields.setdefault(k, v)
                continue
            tables.append({"columns": header, "rows": [[t for _, t in r] for r in body]})
    for k, v in p.dl + p.pairs:
        fields.setdefault(k, v)
    m = re.search(r"\bt-([a-z_]+)", p.body_class)
    doc_type = _type_from_filename(filename) or (m.group(1) if m else "document")
    text = " | ".join(p.text)
    big = re.findall(r"[A-Z]{3} [\d,]+\.\d{2}", text)
    if big and "Amount" not in fields:
        fields["_headline_amount"] = big[0]
    msgs = [{k: v[:600] for k, v in m.items()} for m in p.messages if any(m.values())]
    if msgs:
        tables.append({"columns": ["From", "Date", "To", "Subject", "Body"], "kind": "messages",
                       "rows": [[m.get("from", ""), m.get("date", ""), re.sub(r"^(?i:to):\s*", "", m.get("to", "")),
                                 m.get("subject", ""), m.get("body", "")] for m in msgs]})
    return {"doc_type": doc_type, "title": p.h1 or p.title, "fields": fields, "tables": tables,
            "ids": find_ids(text), "amounts": _amounts(text), "text": text[:1500]}


def parse_csv(raw: str, filename: str = "") -> dict:
    """CSV documents: metadata lines (key,value) until a blank line, then one table with a header."""
    lines = raw.splitlines()
    fields: dict[str, str] = {}
    i = 0
    while i < len(lines) and lines[i].strip():
        rec = next(csv.reader([lines[i]]))
        if len(rec) >= 2:
            fields.setdefault(rec[0].strip(), ", ".join(x.strip() for x in rec[1:] if x.strip()))
        i += 1
    rest = "\n".join(lines[i:]).strip()
    tables = []
    if not fields:   # no preamble: the whole file is one table
        rest = raw.strip()
    if rest:
        rows = [r for r in csv.reader(io.StringIO(rest)) if any(x.strip() for x in r)]
        if rows:
            tables.append({"columns": rows[0], "rows": rows[1:]})
    doc_type = _type_from_filename(filename) or "document"
    title = fields.get("Record", "")
    return {"doc_type": doc_type, "title": title, "fields": fields, "tables": tables,
            "ids": find_ids(raw), "amounts": _amounts(raw), "text": raw[:1500]}


def extract_in_code(path: Path, content_type: str, filename: str) -> dict | None:
    """Facts for HTML/CSV documents, or None when a model is needed (images, scanned PDFs)."""
    ct = (content_type or "").lower()
    if "html" in ct or filename.lower().endswith((".html", ".htm")):
        return parse_html(path.read_text(encoding="utf-8", errors="replace"), filename)
    if "csv" in ct or filename.lower().endswith(".csv"):
        return parse_csv(path.read_text(encoding="utf-8", errors="replace"), filename)
    if "pdf" in ct or filename.lower().endswith(".pdf"):
        text = pdf_text(path)
        if text and len(text.strip()) > 40:     # a text PDF: parse its text in code
            return {"doc_type": re.sub(r"[-_.]?\d.*$", "", Path(filename).stem) or "document", "title": "",
                    "fields": {}, "tables": [], "ids": find_ids(text), "amounts": _amounts(text), "text": text[:3000],
                    "needs_model": True}       # free text, no structure: tier 1 still structures it
    return None


def pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader  # optional dependency
    except ImportError:
        return ""
    try:
        return "\n".join((pg.extract_text() or "") for pg in PdfReader(str(path)).pages[:10])
    except Exception:
        return ""
