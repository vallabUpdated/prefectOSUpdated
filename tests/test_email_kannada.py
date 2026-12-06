"""Kannada documents arriving by e-mail (email_validation + doc_templates.json).

Keyword and template tests need nothing installed. The PDF tests need poppler
(and, for the scan, Tesseract with Kannada data) and are skipped without them:
    sudo apt install poppler-utils tesseract-ocr tesseract-ocr-kan
"""
from email.message import EmailMessage
from pathlib import Path

import pytest

import doc_text
from email_ingest import (EmailIngestConfig, MailboxRoute, product_from_subject,
                          validate_message)
from email_validation import DocumentValidator, keyword_in

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = DocumentValidator.load(ROOT / "doc_templates.json")
BY_TYPE = {t.doc_type: t for t in TEMPLATES.templates}
KIT = ROOT / "demo_kit" / "loan_kit"
KN_DIR = KIT / "bundles_kannada" / "home_property_kannada"
EN_DIR = KIT / "bundles" / "home_loan_application_positive"
needs_poppler = pytest.mark.skipif(
    not (doc_text.status()["pdftotext"] and KN_DIR.exists()),
    reason="poppler-utils or the Kannada sample bundle is missing")

# What each kind of document typically says, in Kannada.
KANNADA_TEXT = {
    "application_form": "ಗೃಹ ಸಾಲದ ಅರ್ಜಿ\nಅರ್ಜಿದಾರರ ಹೆಸರು: ರಾಹುಲ್ ಶರ್ಮಾ\nಸಾಲದ ಮೊತ್ತ: ₹60,00,000\nಮರುಪಾವತಿ ಅವಧಿ: 240 ತಿಂಗಳು",
    "identity_proof": "ಭಾರತ ಸರ್ಕಾರ\nಭಾರತೀಯ ವಿಶಿಷ್ಟ ಗುರುತು ಪ್ರಾಧಿಕಾರ\nಆಧಾರ್ ಸಂಖ್ಯೆ: XXXX XXXX 2344",
    "income_proof": "ವೇತನ ಚೀಟಿ — ಏಪ್ರಿಲ್ 2026\nಒಟ್ಟು ವೇತನ: ₹1,20,000\nನಿವ್ವಳ ವೇತನ: ₹84,500",
    "property_document": "ಕ್ರಯ ಪತ್ರ\nಸ್ವತ್ತಿನ ಷೆಡ್ಯೂಲ್\nಖಾತಾ ಸಂಖ್ಯೆ: 118/302\nಚಕ್ಕುಬಂದಿ",
    "bank_statement": "ಉಳಿತಾಯ ಖಾತೆ ಸ್ಟೇಟ್‌ಮೆಂಟ್\nಖಾತೆ ಸಂಖ್ಯೆ: XXXX1234\nಆರಂಭಿಕ ಶಿಲ್ಕು: 15,230.50\nಅಂತಿಮ ಶಿಲ್ಕು: 24,230.50",
    "kyc_form": "KYC ನಮೂನೆ\nನಿಮ್ಮ ಗ್ರಾಹಕರನ್ನು ತಿಳಿಯಿರಿ\nಜನ್ಮ ದಿನಾಂಕ: 14-03-1988\nವಿಳಾಸ ಪುರಾವೆ: ಆಧಾರ್",
}


def test_english_keywords_match_exactly_as_before():
    low = "this is a loan application for a home".lower()
    assert keyword_in("loan application", low, doc_text.fold(low))
    assert not keyword_in("loan  application", low, doc_text.fold(low))   # no whitespace folding for English
    assert not keyword_in("credit report", low, doc_text.fold(low))


def test_alternatives_and_kannada_folding():
    text = "ಗೃಹ ಸಾಲದ\nಅರ್ಜಿ"                                   # the term is split across two lines
    low, folded = text.lower(), doc_text.fold(text)
    assert keyword_in("loan application | ಸಾಲದ ಅರ್ಜಿ", low, folded)
    assert keyword_in("statement | ಸ್ಟೇಟ್‌ಮೆಂಟ್", "", doc_text.fold("ಖಾತೆ ಸ್ಟೇಟ್ಮೆಂಟ್"))   # with / without ZWNJ
    assert not keyword_in("loan application | ಸಾಲದ ಅರ್ಜಿ", "ವೇತನ ಚೀಟಿ", doc_text.fold("ವೇತನ ಚೀಟಿ"))


@pytest.mark.parametrize("doc_type", sorted(KANNADA_TEXT))
def test_each_template_recognises_its_kannada_document(doc_type):
    ok, why = BY_TYPE[doc_type].matches(KANNADA_TEXT[doc_type], pages=1)
    assert ok, why


def test_kannada_documents_are_not_confused_with_each_other():
    assert not BY_TYPE["application_form"].matches(KANNADA_TEXT["income_proof"], 1)[0]
    assert not BY_TYPE["bank_statement"].matches(KANNADA_TEXT["property_document"], 1)[0]
    assert not BY_TYPE["property_document"].matches(KANNADA_TEXT["income_proof"], 1)[0]


def test_kannada_subject_names_the_product():
    known = set(TEMPLATES.document_sets) | {"mortgage"}
    assert product_from_subject("ಗೃಹ ಸಾಲ ದಾಖಲೆಗಳು — ರಾಹುಲ್ ಶರ್ಮಾ", known) == "home_loan"
    assert product_from_subject("ವಾಹನ ಸಾಲ ಅರ್ಜಿ", known) == "vehicle_loan"
    assert product_from_subject("ಖಾತೆ ಸ್ಟೇಟ್‌ಮೆಂಟ್", known) == "statement"


def test_kannada_pdf_without_a_reader_is_rejected_by_name(monkeypatch):
    import email_validation as ev
    monkeypatch.setattr(ev, "_extract_pdf_text_basic", lambda payload, engine="auto": (KANNADA_TEXT["property_document"] * 3, "pdfplumber"))
    monkeypatch.setattr(doc_text, "_tool", lambda name: None)
    doc_text._tesseract_langs.cache_clear()
    try:
        cls = TEMPLATES.classify("deed.pdf", b"%PDF-1.4 x")
    finally:
        doc_text._tesseract_langs.cache_clear()
    assert cls.doc_type is None and cls.detail == "kannada_reader_not_installed"


@needs_poppler
def test_kannada_deeds_classify_and_rental_agreement_does_not():
    got = {p.name[:2]: TEMPLATES.classify(p.name, p.read_bytes()) for p in sorted(KN_DIR.glob("*.pdf"))}
    assert got["01"].doc_type == "property_document" and got["01"].engine == "pdftotext"
    assert got["02"].doc_type == "property_document"
    assert got["03"].doc_type is None            # a tenancy is not a title document


@needs_poppler
def test_mixed_language_home_loan_pack_is_accepted():
    """English application, ID and income proof + a Kannada sale deed, Kannada subject."""
    pack = [EN_DIR / "01_loan_application_form.pdf", EN_DIR / "02_identity_proof_pan_aadhaar.pdf",
            EN_DIR / "03_income_proof_salary_form16.pdf", KN_DIR / "02_kraya_patra_sale_deed_kn.pdf"]
    msg = EmailMessage()
    msg["From"] = "Ops Team <ops@meridian.test>"
    msg["To"] = "docs@test"
    msg["Subject"] = "ಗೃಹ ಸಾಲ ದಾಖಲೆಗಳು"
    msg["Message-ID"] = "<kn1@test>"
    msg["Authentication-Results"] = "mx.test; spf=pass dkim=pass dmarc=pass"
    msg.set_content("ದಯವಿಟ್ಟು ಲಗತ್ತಿಸಿದ ದಾಖಲೆಗಳನ್ನು ಪರಿಶೀಲಿಸಿ.")
    for p in pack:
        msg.add_attachment(p.read_bytes(), maintype="application", subtype="pdf", filename=p.name)
    cfg = EmailIngestConfig(imap_host="imap.test", imap_user="docs@test",
                            templates_file=str(ROOT / "doc_templates.json"),
                            routes=[MailboxRoute(client_id="meridian_nbfc", senders=["ops@meridian.test"],
                                                 product="auto")])
    v = validate_message(msg, cfg, set(), TEMPLATES)
    assert v.ok, v.reason
    assert v.product == "home_loan"
    assert v.doc_types["02_kraya_patra_sale_deed_kn.pdf"] == "property_document"
