"""Kannada / Indic document reading (doc_text.py + loan_processing.extract_text).

The detection and fallback tests need nothing installed. The two reader tests
need poppler / Tesseract with Kannada data and are skipped where those are
missing (sudo apt install poppler-utils tesseract-ocr tesseract-ocr-kan).
"""
from pathlib import Path

import pytest

import doc_text
import loan_processing as lp

KN = "ಈ ಕ್ರಯ ಪತ್ರವನ್ನು ದಿನಾಂಕ 20-08-2026 ರಂದು ಬೆಂಗಳೂರಿನಲ್ಲಿ ಬರೆದುಕೊಡಲಾಗಿದೆ. ಒಟ್ಟು ಕ್ರಯದ ಮೊತ್ತ ₹85,00,000."
EN = "Salary slip for April 2026. Net pay 84,500. Employee: Rahul Sharma."
SAMPLE = (Path(__file__).resolve().parent.parent / "demo_kit" / "loan_kit" / "bundles_kannada"
          / "home_property_kannada" / "02_kraya_patra_sale_deed_kn.pdf")


def test_detects_kannada_and_leaves_english_alone():
    assert doc_text.is_indic(KN) and doc_text.script_name(KN) == "Kannada"
    assert not doc_text.is_indic(EN)
    assert not doc_text.is_indic(EN * 50 + "ಕನ್ನಡ")          # a stray word is not a Kannada document
    assert doc_text.script_name("यह दस्तावेज़ हिंदी में लिखा गया है और इसमें राशि दी गई है") == "an Indic script"


def test_language_note_only_for_indic_documents():
    assert doc_text.language_note(EN) == ""
    note = doc_text.language_note(KN)
    assert "Kannada" in note and "English" in note and "exactly as written" in note
    assert "OCR" not in note
    assert "OCR" in doc_text.language_note("[Text recovered by OCR (kan+eng) from an image; x]\n\n" + KN)


def test_kannada_pdf_fails_loudly_when_no_reader_is_installed(monkeypatch):
    monkeypatch.setattr(doc_text, "_tool", lambda name: None)
    doc_text._tesseract_langs.cache_clear()
    try:
        text, err = doc_text.read_indic_pdf(Path("whatever.pdf"))
    finally:
        doc_text._tesseract_langs.cache_clear()
    assert text == "" and "Kannada" in err and "poppler-utils" in err


@pytest.mark.skipif(not SAMPLE.exists(), reason="Kannada sample bundle not present")
@pytest.mark.skipif(not doc_text.status()["pdftotext"], reason="poppler-utils not installed")
def test_kannada_text_pdf_is_read_intact():
    text, err = lp.extract_text(SAMPLE)
    flat = " ".join(text.replace("‌", "").split())
    assert err == ""
    for phrase in ("ಕ್ರಯ ಪತ್ರ", "ಮುದ್ರಾಂಕ ಶುಲ್ಕ", "ರಾಹುಲ್ ಶರ್ಮಾ", "85,00,000", "60,00,000", "20-08-2026"):
        assert phrase in flat, phrase


@pytest.mark.skipif(not doc_text.status()["kannada_scans"], reason="Tesseract Kannada data not installed")
def test_images_are_accepted_only_with_ocr():
    assert ".jpg" in lp.SUPPORTED and ".png" in lp.SUPPORTED
