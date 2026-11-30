"""Reading documents written in Kannada (and other Indic scripts).

Why this exists
---------------
pdfplumber and pypdf — the PDF readers the pipeline uses — return one character
per glyph. That is exact for English, which is why loan_extractors builds on it.
Kannada is different: a syllable is drawn from shaped glyphs (conjuncts, vowel
signs) that do not map one-to-one to characters, and those readers drop or
scramble them. Measured on the 10-page specimen deeds in
demo_kit/loan_kit/bundles_kannada, share of Kannada words recovered intact:

    pdfplumber 21%   pypdf 21%   pypdfium2 34%   PyMuPDF 67%   poppler pdftotext 99%

So a Kannada PDF is re-read with poppler's `pdftotext`, which honours the PDF's
own text mapping. Scanned pages and photographs have no text at all and go
through Tesseract OCR with the Kannada model.

What the pipeline does with this (see loan_processing.extract_text)
-------------------------------------------------------------------
  PDF with a text layer, English        -> pdfplumber, exactly as before
  PDF with a text layer, Kannada/Indic  -> pdftotext; OCR if pdftotext is missing
  PDF with no text layer (a scan)       -> OCR
  .png .jpg .jpeg .tif .tiff .bmp       -> OCR (accepted only when OCR is installed)

A Kannada PDF is never passed on as garbled text: if neither tool is installed
the document fails with a message naming what to install.

Both tools are system programs, not Python packages, and the document never
leaves the machine:

    sudo apt install poppler-utils tesseract-ocr tesseract-ocr-kan

Settings (environment)
----------------------
  PREFECTOS_OCR_LANGS       Tesseract languages, default "kan+eng"
  PREFECTOS_OCR_DPI         rasterisation for OCR, default 300
  PREFECTOS_OCR_MAX_PAGES   pages OCR'd per PDF, default 40
  PREFECTOS_OCR_TIMEOUT     seconds per page, default 120

OCR is not exact. Text that came from OCR starts with a line saying so, so the
agent reading it — and anyone auditing the per-document record — knows to treat
individual characters with care.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}

_INDIC = re.compile(r"[ऀ-෿]")        # Devanagari … Malayalam, Sinhala
_KANNADA = re.compile(r"[ಀ-೿]")
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)

OCR_MARK = "[Text recovered by OCR ({langs}) from {what}; individual characters may be misread.]"


# ── language detection ───────────────────────────────────────────────────────

def indic_share(text: str) -> float:
    """Share of the letters in `text` that are in an Indic script (0.0 – 1.0)."""
    letters = len(_LETTER.findall(text)) + len(_INDIC.findall(text))
    return (len(_INDIC.findall(text)) / letters) if letters else 0.0


def is_indic(text: str) -> bool:
    """True when a document is, at least in part, written in an Indic script.

    Deliberately generous (20 characters and 5% of the letters): the cost of a
    false positive is one extra, correct, read; the cost of a false negative is
    a garbled document reaching the model.
    """
    sample = text[:200_000]
    return len(_INDIC.findall(sample)) >= 20 and indic_share(sample) >= 0.05


def script_name(text: str) -> str:
    """'Kannada' when the Indic text is mostly Kannada, else 'an Indic script'."""
    indic = len(_INDIC.findall(text))
    return "Kannada" if indic and len(_KANNADA.findall(text)) / indic >= 0.6 else "an Indic script"


def language_note(text: str) -> str:
    """Instruction appended to a document handed to an agent; '' for English."""
    if not is_indic(text):
        return ""
    ocr = " The text was recovered by OCR: where a word or figure is unclear, say so instead of guessing." \
        if text.lstrip().startswith("[Text recovered by OCR") else ""
    return (
        f"\n\nLANGUAGE NOTE: this document is written in {script_name(text)}, possibly mixed with "
        "English. Read it in the original language. Write your findings in English. Give names of "
        "people and places in English transliteration, followed by the original script in brackets. "
        "Copy amounts, dates, and document, account and identity numbers exactly as written — do "
        "not convert or round them. If the amount in words and the amount in figures disagree, "
        "report both." + ocr)


# ── tools ────────────────────────────────────────────────────────────────────

def _tool(name: str) -> str | None:
    return shutil.which(name)


@lru_cache(maxsize=1)
def _tesseract_langs() -> frozenset[str]:
    exe = _tool("tesseract")
    if not exe:
        return frozenset()
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=20)
    except Exception:                                                  # noqa: BLE001
        return frozenset()
    return frozenset(l.strip() for l in (out.stdout + out.stderr).splitlines()[1:] if l.strip())


def ocr_langs() -> tuple[str, list[str]]:
    """(languages to use, requested languages that are not installed)."""
    wanted = [l for l in os.environ.get("PREFECTOS_OCR_LANGS", "kan+eng").split("+") if l]
    have = _tesseract_langs()
    return "+".join(l for l in wanted if l in have), [l for l in wanted if l not in have]


def ocr_available() -> bool:
    """Tesseract is installed with at least one of the requested languages."""
    return bool(ocr_langs()[0])


def status() -> dict:
    """What is installed — for a health page or a support question."""
    langs, missing = ocr_langs()
    return {
        "pdftotext": bool(_tool("pdftotext")),
        "pdftoppm": bool(_tool("pdftoppm")),
        "tesseract": bool(_tool("tesseract")),
        "ocr_languages": langs,
        "ocr_languages_missing": missing,
        "kannada_text_pdfs": bool(_tool("pdftotext")) or (ocr_available() and bool(_tool("pdftoppm"))),
        "kannada_scans": ocr_available() and "kan" in langs.split("+"),
    }


INSTALL_HINT = "sudo apt install poppler-utils tesseract-ocr tesseract-ocr-kan"


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


# ── readers ──────────────────────────────────────────────────────────────────

def pdf_text_poppler(path: Path) -> tuple[str, str]:
    """Text layer of a PDF via poppler. Returns (text, error); one is empty."""
    exe = _tool("pdftotext")
    if not exe:
        return "", "pdftotext is not installed"
    try:
        out = subprocess.run([exe, "-layout", "-enc", "UTF-8", str(path), "-"],
                             capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return "", "pdftotext timed out"
    if out.returncode != 0:
        return "", f"pdftotext failed: {out.stderr.decode('utf-8', 'replace').strip()[:200]}"
    text = out.stdout.decode("utf-8", "replace").replace("\f", "\n\n").strip()
    return (text, "") if text else ("", "pdftotext found no text")


def _ocr_file(image: Path, langs: str) -> tuple[str, str]:
    try:
        out = subprocess.run([_tool("tesseract"), str(image), "stdout", "-l", langs],
                             capture_output=True, timeout=_int_env("PREFECTOS_OCR_TIMEOUT", 120))
    except subprocess.TimeoutExpired:
        return "", "OCR timed out"
    if out.returncode != 0:
        return "", f"OCR failed: {out.stderr.decode('utf-8', 'replace').strip()[:200]}"
    return out.stdout.decode("utf-8", "replace").strip(), ""


def _ocr_unavailable() -> str:
    if not _tool("tesseract"):
        return f"OCR is not installed ({INSTALL_HINT})"
    return ("no OCR language data for " + "+".join(ocr_langs()[1]) + f" ({INSTALL_HINT})")


def ocr_image(path: Path) -> tuple[str, str]:
    """OCR one image file. Returns (text, error); one is empty."""
    langs, _ = ocr_langs()
    if not langs:
        return "", _ocr_unavailable()
    text, err = _ocr_file(path, langs)
    if err:
        return "", err
    if not text:
        return "", "OCR found no text in this image"
    return OCR_MARK.format(langs=langs, what="an image") + "\n\n" + text, ""


def ocr_pdf(path: Path, max_pages: int | None = None) -> tuple[str, str]:
    """Rasterise a PDF and OCR each page. Returns (text, error); one is empty.

    `max_pages` reads fewer pages than PREFECTOS_OCR_MAX_PAGES — enough to
    recognise what a document is without paying to OCR all of it.
    """
    langs, _ = ocr_langs()
    if not langs:
        return "", _ocr_unavailable()
    ppm = _tool("pdftoppm")
    if not ppm:
        return "", f"pdftoppm is not installed ({INSTALL_HINT})"
    limit = _int_env("PREFECTOS_OCR_MAX_PAGES", 40)
    if max_pages:
        limit = min(limit, max_pages)
    dpi = _int_env("PREFECTOS_OCR_DPI", 300)
    with tempfile.TemporaryDirectory(prefix="prefectos_ocr_") as tmp:
        try:
            r = subprocess.run([ppm, "-r", str(dpi), "-gray", "-png", "-f", "1", "-l", str(limit + 1),
                                str(path), str(Path(tmp) / "p")], capture_output=True, timeout=600)
        except subprocess.TimeoutExpired:
            return "", "rasterising the PDF for OCR timed out"
        if r.returncode != 0:
            return "", f"pdftoppm failed: {r.stderr.decode('utf-8', 'replace').strip()[:200]}"
        images = sorted(Path(tmp).glob("p*.png"))
        more = len(images) > limit
        pages, errors = [], []
        for n, img in enumerate(images[:limit], 1):
            text, err = _ocr_file(img, langs)
            if err:
                errors.append(f"page {n}: {err}")
            pages.append(f"--- page {n} ---\n{text}")
    if not any(p.split("\n", 1)[1].strip() for p in pages):
        return "", "OCR found no text" + (f" ({errors[0]})" if errors else "")
    head = OCR_MARK.format(langs=langs, what="a scanned PDF")
    if errors:
        head += f"\n[OCR could not read: {'; '.join(errors)}]"
    if more:
        head += f"\n[Only the first {limit} pages were read; raise PREFECTOS_OCR_MAX_PAGES for more.]"
    return head + "\n\n" + "\n\n".join(pages), ""


def read_indic_pdf(path: Path, max_ocr_pages: int | None = None) -> tuple[str, str]:
    """A PDF whose text layer is in an Indic script: poppler first, OCR second.

    Never returns the garbled text the default reader produces — if neither
    tool is available the document fails, loudly, with what to install.
    """
    text, why = pdf_text_poppler(path)
    if text:
        return text, ""
    ocr, ocr_why = ocr_pdf(path, max_ocr_pages)
    if ocr:
        return ocr, ""
    return "", ("this PDF is in Kannada / an Indic script, which the built-in PDF reader garbles, and "
                f"no reader that handles it is available ({why}; {ocr_why}). Install: {INSTALL_HINT}")


# ── helpers for callers that hold bytes, not files (e-mail attachments) ──────

_IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*", b"BM")


def looks_like_image(payload: bytes) -> bool:
    """PNG, JPEG, TIFF or BMP by its first bytes — not by its file name."""
    return payload.startswith(_IMAGE_MAGIC)


def with_temp_file(payload: bytes, suffix: str, fn, *args):
    """Run fn(Path, *args) on `payload` written to a private temporary file."""
    with tempfile.TemporaryDirectory(prefix="prefectos_doc_") as tmp:
        f = Path(tmp) / ("attachment" + suffix)
        f.write_bytes(payload)
        return fn(f, *args)


def fold(text: str) -> str:
    """Form used to compare Kannada keywords with document text: lower-cased,
    whitespace collapsed, and the invisible joiners (ZWNJ / ZWJ) removed — the
    same word is written with and without them, and PDF text and OCR differ."""
    return re.sub(r"\s+", " ", text.replace("\u200c", "").replace("\u200d", "")).strip().lower()


def has_indic(text: str) -> bool:
    return bool(_INDIC.search(text))
