# Part of the PrefectOS core package — email intake validation layer.
"""Three-stage validation for emailed documents.

Stage 1 — sender validity: RFC-style address syntax + SPF/DKIM/DMARC
verdicts parsed from Authentication-Results (anti-spoofing: the
allowlist alone trusts the From: header, which anyone can forge).

Stage 2 — content vs predefined templates: PDF structural check, text
extraction (pdfplumber → pypdf → dependency-free literal scan), and
classification against doc_templates.json.

Stage 3 — valid document set: per product, the classified attachments
must form the complete required pack; incomplete packs are rejected
with the exact missing list.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path

# ── Stage 1: sender validity ───────────────────────────────────────────
import doc_text

_EMAIL_SYNTAX = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.\-]{1,64}"
    r"@[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)+$"
)
_AUTH_RE = re.compile(r"\b(spf|dkim|dmarc)\s*=\s*([a-z0-9]+)", re.I)


def is_valid_address_syntax(addr: str) -> bool:
    addr = (addr or "").strip()
    return bool(addr) and len(addr) <= 254 and bool(_EMAIL_SYNTAX.match(addr)) \
        and ".." not in addr


def parse_authentication_results(msg: EmailMessage) -> dict[str, str]:
    """Collect spf/dkim/dmarc verdicts from Authentication-Results headers
    (stamped by the receiving server — Gmail/Workspace always adds them)."""
    verdicts: dict[str, str] = {}
    for header in msg.get_all("Authentication-Results", []) or []:
        for mech, result in _AUTH_RE.findall(str(header)):
            verdicts.setdefault(mech.lower(), result.lower())
    return verdicts


def validate_sender_authenticity(msg: EmailMessage, addr: str,
                                 require_auth: bool = True) -> tuple[bool, str]:
    if not is_valid_address_syntax(addr):
        return False, "invalid_address_syntax"
    if not require_auth:
        return True, "ok"
    v = parse_authentication_results(msg)
    if not v:
        return False, "no_authentication_results"
    if v.get("dmarc") == "pass" or v.get("dkim") == "pass" or v.get("spf") == "pass":
        return True, "ok"
    return False, "sender_auth_failed:" + ",".join(
        f"{k}={val}" for k, val in sorted(v.items()))


# ── PDF text extraction ────────────────────────────────────────────────
_PDF_MAGIC = b"%PDF-"
_LITERAL_TEXT = re.compile(rb"\(((?:[^()\\]|\\.)*)\)\s*(?:Tj|'|\")")


def looks_like_pdf(payload: bytes) -> bool:
    return payload[:1024].lstrip().startswith(_PDF_MAGIC)


# Pages OCR'd to recognise what an attachment is. Classification needs the
# title and the first clauses, not the whole deed; the pipeline reads the rest.
CLASSIFY_OCR_PAGES = 3


def extract_pdf_text(payload: bytes, engine: str = "auto") -> tuple[str, str]:
    """Returns (text, engine_used). Empty text = nothing could be read.

    English PDFs are read exactly as before. Two cases are handed to doc_text:
      - Kannada / Indic text, which the readers below scramble
            -> "pdftotext", or "ocr" if poppler is missing,
               or ("", "indic_reader_missing") if neither is installed —
               never the scrambled text;
      - no text layer at all (a scan) -> "ocr" when OCR is installed.
    """
    text, used = _extract_pdf_text_basic(payload, engine)
    if engine != "auto":
        return text, used                     # an explicitly requested engine is honoured as-is
    if not text.strip():
        ocr, _why = doc_text.with_temp_file(payload, ".pdf", doc_text.ocr_pdf, CLASSIFY_OCR_PAGES)
        return (ocr, "ocr") if ocr else (text, used)
    if doc_text.is_indic(text):
        better, _why = doc_text.with_temp_file(
            payload, ".pdf", doc_text.read_indic_pdf, CLASSIFY_OCR_PAGES)
        if not better:
            return "", "indic_reader_missing"
        return better, ("ocr" if better.startswith("[Text recovered by OCR") else "pdftotext")
    return text, used


def _extract_pdf_text_basic(payload: bytes, engine: str = "auto") -> tuple[str, str]:
    if engine in ("auto", "pdfplumber"):
        try:
            import io, pdfplumber                       # noqa: E401
            with pdfplumber.open(io.BytesIO(payload)) as pdf:
                text = "\n".join((p.extract_text() or "") for p in pdf.pages)
            return text, "pdfplumber"
        except Exception:
            if engine == "pdfplumber":
                return "", "pdfplumber_failed"
    if engine in ("auto", "pypdf"):
        try:
            import io
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(payload))
            text = "\n".join((p.extract_text() or "") for p in reader.pages)
            return text, "pypdf"
        except Exception:
            if engine == "pypdf":
                return "", "pypdf_failed"
    chunks = [m.group(1).decode("latin-1", "replace")
              for m in _LITERAL_TEXT.finditer(payload)]
    return " ".join(chunks), "literal_scan"


def count_pdf_pages(payload: bytes) -> int:
    return max(1, payload.count(b"/Type /Page") + payload.count(b"/Type/Page")
               - payload.count(b"/Type /Pages") - payload.count(b"/Type/Pages"))


# ── Stage 2: template classification ───────────────────────────────────
def keyword_in(keyword: str, low: str, folded: str) -> bool:
    """Is `keyword` in the document?

    A keyword may list alternatives separated by "|" — the same term in English
    and Kannada, e.g. "loan application | ಸಾಲದ ಅರ್ಜಿ" — and any one of them counts.
    That is what lets a required keyword hold for a document in either language.

    English terms are matched as they always were (case-insensitive substring).
    Kannada terms are matched on doc_text.fold(): joiners removed and whitespace
    collapsed, so a line break or a ZWNJ inside the word does not hide it.
    """
    if "|" not in keyword and not doc_text.has_indic(keyword):
        return keyword.lower() in low                       # unchanged legacy behaviour
    for alt in keyword.split("|"):
        alt = alt.strip()
        if not alt:
            continue
        if doc_text.has_indic(alt):
            if doc_text.fold(alt) in folded:
                return True
        elif alt.lower() in low:
            return True
    return False


@dataclass
class DocTemplate:
    doc_type: str
    label: str
    required_keywords: list[str] = field(default_factory=list)  # ALL must appear
    any_keywords: list[str] = field(default_factory=list)       # ≥ min_any appear
    min_any: int = 1
    min_pages: int = 1
    max_pages: int = 200

    def hits(self, text: str) -> int:
        """How many of any_keywords appear in `text`."""
        low, folded = text.lower(), doc_text.fold(text)
        return sum(1 for k in self.any_keywords if keyword_in(k, low, folded))

    def matches(self, text: str, pages: int) -> tuple[bool, str]:
        low, folded = text.lower(), doc_text.fold(text)
        missing = [k for k in self.required_keywords if not keyword_in(k, low, folded)]
        if missing:
            # name each by its first alternative, so reasons read as they always have
            return False, "missing_keywords:" + ",".join(
                k.split("|")[0].strip() for k in missing[:5])
        if self.any_keywords:
            hits = sum(1 for k in self.any_keywords if keyword_in(k, low, folded))
            if hits < self.min_any:
                return False, f"insufficient_markers:{hits}/{self.min_any}"
        if not (self.min_pages <= pages <= self.max_pages):
            return False, f"page_count_out_of_range:{pages}"
        return True, "ok"


@dataclass
class ClassifiedDoc:
    filename: str
    doc_type: str | None          # None => no template matched
    detail: str
    engine: str


class DocumentValidator:
    """Loads doc_templates.json: templates + per-product required sets."""

    def __init__(self, templates: list[DocTemplate],
                 document_sets: dict[str, list[str]]):
        self.templates = templates
        self.document_sets = document_sets

    @classmethod
    def load(cls, path: str | Path) -> "DocumentValidator":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))   # Kannada keywords: never the OS default
        templates = [DocTemplate(**t) for t in raw.get("templates", [])]
        return cls(templates, raw.get("document_sets", {}))

    def classify(self, filename: str, payload: bytes,
                 engine: str = "auto") -> ClassifiedDoc:
        if not looks_like_pdf(payload):
            # A photograph or scan sent as an image. Reaches here only if the
            # connector's allowed_extensions lets images in (default: PDF only).
            suffix = Path(filename).suffix.lower()
            if not (suffix in doc_text.IMAGE_SUFFIXES and doc_text.looks_like_image(payload)):
                return ClassifiedDoc(filename, None, "not_a_pdf", "none")
            text, why = doc_text.with_temp_file(payload, suffix, doc_text.ocr_image)
            if not text:
                return ClassifiedDoc(filename, None, "image_not_readable:" + why[:80], "ocr")
            used, pages = "ocr", 1
        else:
            text, used = extract_pdf_text(payload, engine)
            if used == "indic_reader_missing":
                return ClassifiedDoc(filename, None, "kannada_reader_not_installed", used)
            if not text.strip():
                return ClassifiedDoc(filename, None, "no_extractable_text", used)
            pages = count_pdf_pages(payload)
        reasons = []
        best, best_score = None, None
        for t in self.templates:
            ok, why = t.matches(text, pages)
            if not ok:
                reasons.append(f"{t.doc_type}({why})")
                continue
            # Several templates can match one document — a KYC form names the
            # Aadhaar/PAN it records, so it also satisfies identity_proof.
            # Prefer the most specific fit: a template whose required
            # keywords were all present beats one with none, then the one
            # with the most markers hit; file order breaks remaining ties.
            score = (len(t.required_keywords), t.hits(text))
            if best is None or score > best_score:
                best, best_score = t, score
        if best is not None:
            return ClassifiedDoc(filename, best.doc_type, "matched", used)
        return ClassifiedDoc(filename, None,
                             "template_mismatch:" + ";".join(reasons[:4]), used)

    def check_set(self, product: str,
                  docs: list) -> tuple[bool, list[str]]:
        """(complete?, missing doc_types). Unknown product => no set rule."""
        required = self.document_sets.get(product)
        if not required:
            return True, []
        present = {d.doc_type for d in docs if d.doc_type}
        missing = [r for r in required if r not in present]
        return not missing, missing
