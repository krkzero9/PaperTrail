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

# ID shapes, not one dataset's formats (labels only: no verdict depends on them; people are matched by the
# staff table and entries by the ledger)
ID_PATTERNS = {
    "entry": r"\b[A-Z]{1,6}[-/]\d{2,4}[-/]\d{3,10}\b",                       # journal / document numbers
    "person": r"\b[A-Za-z]{1,2}[-_]\d{3,7}\b(?![-/]\d)",                      # short prefix + number
    "account": r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b|\b[A-Z]{2,6}[-_]\d{6,}\b|\b\d{8,18}\b",  # IBAN, coded, bare
    "code": r"\b[A-Za-z]{2,12}[-_][A-Za-z]{0,6}\d{3,}\b(?![-/]\d)",            # registry, supplier, customer codes
}
MSG_CLASSES = {"msg", "message", "email", "mail"}
MSG_PARTS = {"f": "from", "from": "from", "sender": "from", "d": "date", "date": "date", "to": "to", "subj": "subject",
             "subject": "subject", "b": "body", "body": "body", "text": "body"}
VOID = {"br", "img", "meta", "link", "hr", "input", "col", "wbr", "source"}
LABEL_CLASSES = {"lb", "label", "lbl", "k", "key", "biglb"}
VALUE_CLASSES = {"vl", "value", "val", "v"}
CAPTION_CLASSES = {"biglb", "caption", "cap", "sublabel"}
BIG_CLASSES = {"big", "headline", "hero", "total-big"}
VALUE_TAGS = {"b", "strong", "em", "i", "span", "div", "dd", "td", "p", "a", "code"}


def _k(x: str) -> str:
    return " ".join(x.lower().split())


def clean_label(txt: str) -> str:
    """'Accepted by ....... :' -> 'Accepted by' (dot leaders, ellipses and trailing colons are layout)."""
    return re.sub(r"[\s:;]+$", "", re.sub(r"\s*[.\u2026\u00b7_]{2,}\s*", " ", txt)).strip()
# 1,234.56 / 1234.56 and the European 1.234,56 / 1234,56
MONEY = re.compile(r"(?<![\w.,])-?\d{1,3}(?:,\d{3})*\.\d{2}(?![\d])|(?<![\w.,])-?\d+\.\d{2}(?![\d])"
                   r"|(?<![\w.,])-?\d{1,3}(?:\.\d{3})*,\d{2}(?![\d])|(?<![\w.,])-?\d+,\d{2}(?![\d,])")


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
        self.heading = ""                       # last h2/h3/h4: the name of the table that follows
        self._label_open_depth = -1
        self._big: str | None = None
        self.table_headings: list[str] = []
        self._msg_depth: int | None = None

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            cls = set((dict(attrs).get("class") or "").split())
            kind = ("cap" if cls & CAPTION_CLASSES else "lb" if cls & LABEL_CLASSES else "vl" if cls & VALUE_CLASSES
                    else "big" if cls & BIG_CLASSES else None)
            # a label followed by an unclassed element (<span class="k">Label ....:</span><b>value</b>):
            # the next element carrying text is the value
            if kind is None and self._label is not None and tag in VALUE_TAGS and self._msg_depth is None:
                kind = "vl"
            if kind is None and self._label is not None and self._label_open_depth == len(self._stack) - 0 and tag not in VALUE_TAGS:
                self._label = None          # a structural element follows the label: it has no value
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
        if tag in ("title", "h1", "dt", "dd", "h2", "h3", "h4"):
            self._in = tag
            self._buf: list[str] = []
        if tag == "table":
            self.rows = []
            self._table_heading = self.heading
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
                elif kind == "big" and self._label:      # <lb>Amount</lb><big>USD 1.00</big>
                    self.pairs.append((self._label, txt))
                    self._label = None
                elif kind == "big":                      # <big>USD 1.00</big><caption>Amount</caption>
                    self._big = txt
                elif kind == "cap":                 # caption under a headline value: pairs with the value BEFORE it
                    if getattr(self, "_big", None):
                        self.pairs.append((clean_label(txt), self._big))
                    self._big = None
                elif kind == "lb":
                    self._label = clean_label(txt) or None
                    self._label_open_depth = len(self._stack)
                elif self._label and txt:
                    self.pairs.append((self._label, txt))
                    self._label = None
            if t == tag:
                break
        if tag in ("style", "script", "svg"):
            self.skip = max(0, self.skip - 1)
        if tag in ("h2", "h3", "h4") and self._in == tag:
            self.heading = " ".join("".join(self._buf).split())
            self._in = ""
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
            self.table_headings.append(getattr(self, "_table_heading", ""))
            self.heading = ""
            self.rows = []

    def handle_data(self, data):
        if self.skip:
            return
        # <span class="lb">Label</span> VALUE: text directly after a closed label (no element in between)
        if self._label is not None and data.strip() and self._label_open_depth == len(self._stack):
            v = data.strip().lstrip(":").strip()
            if v:
                self.pairs.append((self._label, v))
                self._label = None
        if self._in:
            self._buf.append(data)
        if self._cell is not None:
            self._cell.append(data)
        for _, k, buf in self._stack:
            if k:
                buf.append(data)
        if data.strip():
            self.text.append(data.strip())


# <div>Registration number <b>REG-1</b></div>: a label followed by a bold value inside one element
INLINE_PAIR = re.compile(r">\s*([A-Z][A-Za-z][A-Za-z /&().'-]{1,40}?)\s*:?\s*<(?:b|strong)>\s*([^<>]{1,80}?)\s*</(?:b|strong)>")
# a text node "Party ID customer-000659": a short label followed by one identifier
LABEL_ID_NODE = re.compile(r"^([A-Z][A-Za-z]+(?: [A-Za-z]+){0,3}):?\s+([A-Za-z]{1,10}[-_/][A-Za-z0-9][\w/-]{2,}"
                           r"|\d{4,}|\d{4}-\d{2}-\d{2}|\d{1,2} [A-Z][a-z]{2,8} \d{4})$")
JUNK_NODE = re.compile(r"^[\W_]*$")      # dot leaders, colons, bullets: layout, not content


def coverage(text_nodes: list[str], facts: dict) -> dict:
    """How much of the visible text (by characters) ended up in title, fields or tables; the pieces that did not
    are kept (capped) so the extraction audit can drop letterhead repeated across documents. Free, no model."""
    parts = [facts.get("title") or "", facts.get("doc_title") or ""]
    for k, v in facts.get("fields", {}).items():
        parts += [k, v]
    for t in facts.get("tables", []):
        parts += [t.get("heading") or ""] + list(t.get("columns") or [])
        parts += [c for r in t.get("rows", []) for c in r]
    blob = " ".join(" ".join(parts).split()).lower()
    total, got, missed, seen = 0, 0, [], set()
    for n in text_nodes:
        n = " ".join(n.split())
        if not n or JUNK_NODE.match(n) or n in seen:      # watermarks / repeated headers count once
            continue
        seen.add(n)
        total += len(n)
        if n.lower().rstrip(":").strip() in blob:
            got += len(n)
        elif len(missed) < 60:
            missed.append(n[:120])
    return {"total": total, "got": got, "missed": missed}


def parse_html(raw: str, filename: str = "") -> dict:
    p = _Html()
    p.feed(raw)
    fields: dict[str, str] = {}
    tables = []
    for rows, heading in zip(p.tables, p.table_headings):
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
            tables.append({"columns": header, "rows": [[t for _, t in r] for r in body], **({"heading": heading} if heading else {})})
    for k, v in p.dl + p.pairs:
        fields.setdefault(k, v)
    for k, v in INLINE_PAIR.findall(re.sub(r"(?is)<(style|script|svg)\b.*?</\1>", "", raw)):
        k = clean_label(" ".join(k.split()))
        if k and len(k.split()) <= 5:
            fields.setdefault(k, " ".join(v.split()))
    # "Purchase order PO-1" in a header is the document's own number: kept (duplicate/alteration checks use it)
    for n in p.text:
        for part in " ".join(n.split()).split(" · "):
            m = LABEL_ID_NODE.match(part.strip())
            if m:
                fields.setdefault(m.group(1), m.group(2))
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
    out = {"doc_type": doc_type, "title": p.h1 or p.title, "fields": fields, "tables": tables,
           "ids": find_ids(text), "amounts": _amounts(text), "text": text[:1500], "doc_title": p.title}
    out["coverage"] = coverage(p.text, out)
    return out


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
