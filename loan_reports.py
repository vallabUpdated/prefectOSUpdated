"""
loan_reports.py — report naming, the Summary report, the report score and PDF output.

loan_processing.py runs the job and renders the Detailed HTML report. This
module adds everything around it:

  * report files named after the suite and date-stamped, e.g.
        Loan_Document_Processing_Report_Detailed_2026-12-06.html / .pdf
        Loan_Document_Processing_Report_Summary_2026-12-06.html  / .pdf
  * the Summary report — three sections only:
        1. Missing documents and next steps
        2. Risk flags and how to mitigate them
        3. Report score out of 100, from eligibility and risk
  * the score itself, computed in code from the sealed assessment (no model
    arithmetic) so the same JSON always produces the same number
  * PDF versions of both reports (reportlab — pure Python, no browser needed)
  * find_report(), used by the Flask and FastAPI routes to locate a report in
    a run folder, including runs written before the rename.

The sealed machine record stays where it was: eligibility_report.json (and
the .md beside it). Top-level imports are stdlib-only so the batch API can
import find_report() without pulling in the agent stack.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

VARIANTS = ("detailed", "summary")
MEDIA_TYPES = {"html": "text/html", "pdf": "application/pdf",
               "json": "application/json", "md": "text/markdown"}


def _lp():
    import loan_processing            # lazy: keeps this module import-light
    return loan_processing


# ─────────────────────────────────────────────────────────────────────────────
# Naming
# ─────────────────────────────────────────────────────────────────────────────

def date_stamp(report: dict) -> tuple[str, str]:
    """('06 Dec 2026' for the page, '2026-12-06' for the file name)."""
    try:
        dt = datetime.fromisoformat(report.get("generated_at") or "")
    except (ValueError, TypeError):
        dt = datetime.now()
    return dt.strftime("%d %b %Y"), dt.strftime("%Y-%m-%d")


def report_files(name: str, file_stamp: str) -> dict[str, dict[str, str]]:
    stem = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")
    return {v: {k: f"{stem}_{v.capitalize()}_{file_stamp}.{k}" for k in ("html", "pdf")}
            for v in VARIANTS}


def enrich(job, report: dict) -> None:
    """Add the report name, date, score and file names to the report dict
    *before* it is sealed to JSON, so every rendering derives from that file."""
    name = _lp().report_name(job)
    display, file_stamp = date_stamp(report)
    report["report_name"] = name
    report["report_date"] = display
    report["score"] = compute_score(report.get("assessment"), report)
    report["report_files"] = report_files(name, file_stamp)


def find_report(run_dir: str | Path, kind: str = "html",
                variant: str = "detailed") -> Path | None:
    """The report file for a run folder, or None if it has not been written.

    json / md are the sealed record (eligibility_report.*). html / pdf are the
    named, date-stamped reports; a run from before the rename only has
    eligibility_report.html, which is served as its Detailed HTML report.
    """
    root = Path(run_dir)
    if kind in ("json", "md"):
        path = root / f"eligibility_report.{kind}"
        return path if path.exists() else None
    matches = sorted(root.glob(f"*_Report_{variant.capitalize()}_*.{kind}"),
                     key=lambda p: p.stat().st_mtime)
    if matches:
        return matches[-1]
    legacy = root / "eligibility_report.html"
    if kind == "html" and variant == "detailed" and legacy.exists():
        return legacy
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Report score — out of 100, from eligibility and risk
# ─────────────────────────────────────────────────────────────────────────────
# Eligibility (60): the share of criteria the file evidences. A criterion that
#   is met earns full credit, one that is unverified a quarter, one that is
#   breached nothing.
# Risk (40): starts full; every risk flag, missing document and unreadable
#   document takes points off.
# The verdict then caps the total, so a file the assessment found NOT ELIGIBLE
#   can never present a comfortable-looking number.
# All of these are policy choices — tune them here.

ELIGIBILITY_MAX = 60
RISK_MAX = 40
UNVERIFIED_CREDIT = 0.25
RISK_FLAG_PENALTY = 6
MISSING_DOC_PENALTY = 4
UNREADABLE_DOC_PENALTY = 3
VERDICT_CAPS = {"NOT_ELIGIBLE": 49, "INCOMPLETE": 49, "NEEDS_REVIEW": 74}
# Used only when the assessment lists no criteria at all.
VERDICT_SHARE = {"ELIGIBLE": 1.0, "COMPLETE": 1.0, "REPORTED": 1.0,
                 "NEEDS_REVIEW": 0.5, "NOT_ELIGIBLE": 0.0, "INCOMPLETE": 0.0}
BANDS = [(80, "Strong", "low risk on the evidence in the file", "#1E6B4E"),
         (60, "Acceptable", "proceed with the conditions listed", "#185FA5"),
         (40, "Weak", "significant gaps to close before a decision", "#8A5A00"),
         (0,  "High risk", "not supportable on the current file", "#A33B2E")]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def compute_score(assessment: Any, report: dict) -> dict | None:
    """None when there is no structured assessment to score."""
    if not isinstance(assessment, dict):
        return None
    a = _lp().normalise_assessment(assessment)
    verdict = a["outcome"]

    checks = [c for c in a["checks"] if isinstance(c, dict)]
    met = sum(1 for c in checks if (c.get("status") or "").lower() == "met")
    not_met = sum(1 for c in checks if (c.get("status") or "").lower() == "not_met")
    unverified = len(checks) - met - not_met
    if checks:
        share = (met + UNVERIFIED_CREDIT * unverified) / len(checks)
        basis = (f"{met} of {_plural(len(checks), 'criterion').replace('criterions', 'criteria')} met"
                 f", {unverified} unverified, {not_met} not met")
    else:
        share = VERDICT_SHARE.get(verdict, 0.5)
        basis = (f"No individual criteria were returned; taken from the "
                 f"{verdict.replace('_', ' ') or 'missing'} verdict")
    eligibility = round(ELIGIBILITY_MAX * share)

    counts = [("risk flag", len(a["risk_flags"]), RISK_FLAG_PENALTY),
              ("missing document", len(a["missing_documents"]), MISSING_DOC_PENALTY),
              ("unreadable document", len(report.get("unreadable") or []),
               UNREADABLE_DOC_PENALTY)]
    deductions = [{"label": label, "count": n, "each": each, "points": n * each}
                  for label, n, each in counts]
    risk = max(0, RISK_MAX - sum(d["points"] for d in deductions))
    applied = [f"{_plural(d['count'], d['label'])} (-{d['each']} each)"
               for d in deductions if d["count"]]
    risk_basis = "; ".join(applied) if applied else "No risk flags or missing documents"

    total = eligibility + risk
    cap = None
    limit = VERDICT_CAPS.get(verdict)
    if limit is not None and total > limit:
        cap = {"limit": limit, "uncapped": total,
               "reason": f"The verdict is {verdict.replace('_', ' ')}, so the "
                         f"score cannot exceed {limit}."}
        total = limit

    band, band_note, colour = next((b, n, c) for floor, b, n, c in BANDS if total >= floor)
    return {
        "score": total, "out_of": 100, "band": band, "band_note": band_note,
        "colour": colour, "verdict": verdict,
        "eligibility": {"points": eligibility, "max": ELIGIBILITY_MAX, "met": met,
                        "not_met": not_met, "unverified": unverified,
                        "total": len(checks), "basis": basis},
        "risk": {"points": risk, "max": RISK_MAX, "deductions": deductions,
                 "basis": risk_basis},
        "cap": cap,
    }


def _score_rows(score: dict) -> list[tuple[str, str, str]]:
    """(component, points, basis) — shared by the HTML and PDF renderings."""
    rows = [("Eligibility", f"{score['eligibility']['points']} / {score['eligibility']['max']}",
             score["eligibility"]["basis"]),
            ("Risk", f"{score['risk']['points']} / {score['risk']['max']}",
             score["risk"]["basis"])]
    if score.get("cap"):
        rows.append(("Verdict cap", f"max {score['cap']['limit']}",
                     f"{score['cap']['reason']} Uncapped total was "
                     f"{score['cap']['uncapped']}."))
    rows.append(("Report score", f"{score['score']} / {score['out_of']}",
                 f"{score['band']} — {score['band_note']}"))
    return rows


# ─────────────────────────────────────────────────────────────────────────────
# Risk flags → mitigations
# ─────────────────────────────────────────────────────────────────────────────
# The Processing Agent is asked for a mitigation per risk flag
# (`risk_mitigations` in its Mode 2 contract). Where it did not return one —
# an older run, or a model that skipped the field — the standard guidance
# below is used and the report marks it as such.

_STANDARD_MITIGATIONS: list[tuple[str, str]] = [
    (r"tamper|alter|forg|fabricat|font|photoshop|fraud",
     "Verify the original document at the branch and confirm it with the issuer; "
     "refer the file to fraud control before any further processing."),
    (r"expir|lapsed|out[- ]of[- ]date|older than|stale|not valid|validity",
     "Collect a renewed, currently valid copy of the document before sanction."),
    (r"name|spelling|address|date of birth|\bdob\b|identifier|\bpan\b|aadhaar|mismatch|inconsisten",
     "Obtain a supporting document that settles the discrepancy (or a signed "
     "declaration where policy allows) and re-run KYC on the corrected details."),
    (r"credit score|cibil|bureau|delinquen|default|write-?off|settle|overdue|dpd",
     "Pull a fresh bureau report and obtain the applicant's written explanation "
     "with closure or no-dues letters; consider a co-applicant, guarantor or "
     "reduced exposure."),
    (r"foir|emi|obligation|debt|repay|afford",
     "Re-work the proposal — lower loan amount, longer tenure or an added "
     "co-applicant income — until the ratio is within policy, and verify all "
     "existing obligations against the bureau report."),
    (r"ltv|loan[- ]to[- ]value|valuation|margin|market value|ex-?showroom",
     "Obtain an independent second valuation and raise the applicant's own "
     "contribution so the loan-to-value is within policy."),
    (r"title|encumbrance|litigation|lien|mortgage deed|property|building plan|\bec\b",
     "Obtain a legal opinion from a panel advocate with an updated encumbrance "
     "certificate and title search; do not disburse until the title is clear."),
    (r"income|salary|payslip|form 16|\bitr\b|employment|employer|turnover",
     "Collect the latest three months' salary slips with Form 16 / ITR and "
     "reconcile them against the bank-statement credits; verify employment "
     "with the employer."),
    (r"cheque|bounce|return|dishonou?r|balance|reconcil|round-?trip|cash deposit",
     "Obtain the applicant's explanation and a further six months of statements; "
     "have the account conduct reviewed before relying on it."),
    (r"unreadable|illegible|scan|blur|truncat|missing page|incomplete",
     "Collect a complete, legible copy of the document and re-process the file."),
]
_GENERIC_MITIGATION = ("Refer to the credit reviewer: obtain documentary evidence that "
                       "resolves this flag, and record the resolution before a decision "
                       "is taken.")


def _norm(text: Any) -> str:
    return re.sub(r"\W+", " ", str(text or "")).strip().lower()


def risk_mitigations(a: dict) -> list[dict]:
    """[{risk, mitigation, source: 'assessment' | 'standard'}] — one per flag."""
    flags = [str(f) for f in (a.get("risk_flags") or [])]
    supplied = [m for m in (a.get("risk_mitigations") or []) if isinstance(m, dict)]
    by_text = {_norm(m.get("risk")): str(m.get("mitigation") or "").strip() for m in supplied}
    positional = len(supplied) == len(flags)

    out = []
    for i, flag in enumerate(flags):
        text = by_text.get(_norm(flag)) or (
            str(supplied[i].get("mitigation") or "").strip() if positional else "")
        if text:
            out.append({"risk": flag, "mitigation": text, "source": "assessment"})
            continue
        standard = next((m for pattern, m in _STANDARD_MITIGATIONS
                         if re.search(pattern, flag, re.I)), _GENERIC_MITIGATION)
        out.append({"risk": flag, "mitigation": standard, "source": "standard"})
    return out


# ─────────────────────────────────────────────────────────────────────────────
# What both renderings of a report need
# ─────────────────────────────────────────────────────────────────────────────

def _context(job, report: dict) -> dict:
    LP = _lp()
    a = LP.normalise_assessment(report.get("assessment"))
    decision = a["outcome"] or (job.decision or "NEEDS_REVIEW").upper()
    colour, stamp_text, stamp_sub = LP._STAMP.get(
        decision, ("#66707F", decision or "NO DECISION",
                   "No structured decision was returned"))
    _, verdict_word = LP.report_titles(job)
    return {
        "a": a, "decision": decision, "colour": colour,
        "stamp_text": stamp_text, "stamp_sub": stamp_sub,
        "verdict_word": verdict_word,
        "name": report.get("report_name") or LP.report_name(job),
        "date": report.get("report_date") or date_stamp(report)[0],
        "bank": report.get("bank_name") or "PrefectOS",
        "subject_label": "Customer" if job.domain == "account" else "Applicant",
        "product_label": "Processing type" if job.domain == "account" else "Loan product",
        "score": report.get("score") if "score" in report
                 else compute_score(report.get("assessment"), report),
        "sha": LP.report_sha(report),
        "structured": isinstance(report.get("assessment"), dict),
    }


def score_text(score: dict | None) -> str:
    return f"{score['score']} / 100 · {score['band']}" if score else "Not scored"


# ─────────────────────────────────────────────────────────────────────────────
# Summary report — HTML
# ─────────────────────────────────────────────────────────────────────────────

_SUMMARY_CSS = """
.sub{font-size:13px;margin-top:3px}
.steps{margin:4px 0 0 20px}.steps li{padding:3px 0}
.none{border:1px solid var(--rule);background:var(--faint);padding:9px 12px;font-size:13px}
.tag{display:inline-block;font-size:10px;letter-spacing:.06em;text-transform:uppercase;
  color:var(--muted);border:1px solid var(--rule);border-radius:3px;padding:0 5px;margin-left:6px}
h3{font-size:12.5px;margin:14px 0 4px}
.score{display:flex;gap:0;border:1px solid var(--rule);align-items:stretch}
.score-num{padding:14px 22px;border-right:1px solid var(--rule);text-align:center;
  min-width:170px;color:var(--score)}
.score-num b{font-size:46px;line-height:1;font-weight:800}
.score-num span{font-size:15px;color:var(--muted)}
.score-band{padding:14px 18px;flex:1}
.score-band b{font-size:16px;color:var(--score)}
.bar{height:10px;background:var(--faint);border:1px solid var(--rule);margin-top:10px}
.bar i{display:block;height:100%;background:var(--score)}
.grid tr.total td{font-weight:700;border-top:2px solid var(--ink);border-bottom:none}
"""


def render_summary_html(job, report: dict) -> str:
    LP = _lp()
    esc = LP._esc
    c = _context(job, report)
    a, score = c["a"], c["score"]

    # ── 1. missing documents and next steps ─────────────────────────────────
    missing = [str(m) for m in a["missing_documents"]]
    unreadable = report.get("unreadable") or []
    rows = "".join(f"<tr><td class='num'>{i}</td><td>{esc(m)}</td>"
                   f"<td class='small'>Not in the file — to be collected</td></tr>"
                   for i, m in enumerate(missing, 1))
    rows += "".join(f"<tr class='rep'><td class='num'>{i}</td>"
                    f"<td class='mono small'>{esc(u.get('document'))}</td>"
                    f"<td class='small'>Supplied but unreadable — resubmit a legible "
                    f"copy ({esc(u.get('error'))})</td></tr>"
                    for i, u in enumerate(unreadable, len(missing) + 1))
    missing_block = (
        f"<table class='grid'><thead><tr><th style='width:36px'>#</th><th>Document</th>"
        f"<th>Status</th></tr></thead><tbody>{rows}</tbody></table>" if rows else
        "<div class='none'>No missing documents were identified in this file.</div>")
    steps = "".join(f"<li>{esc(s)}</li>" for s in a["next_steps"])
    steps_block = (f"<ol class='steps'>{steps}</ol>" if steps else
                   "<div class='none'>No further steps were returned by the assessment.</div>")

    # ── 2. risk flags and mitigations ───────────────────────────────────────
    risks = risk_mitigations(a)
    risk_rows = "".join(
        f"<tr><td class='num'>{i}</td><td><span class='x'>{esc(r['risk'])}</span></td>"
        f"<td>{esc(r['mitigation'])}"
        + ("<span class='tag'>standard guidance</span>" if r["source"] == "standard" else "")
        + "</td></tr>"
        for i, r in enumerate(risks, 1))
    risk_block = (
        f"<table class='grid'><thead><tr><th style='width:36px'>#</th>"
        f"<th style='width:42%'>Risk flag</th><th>How to mitigate</th></tr></thead>"
        f"<tbody>{risk_rows}</tbody></table>" if risk_rows else
        "<div class='none'>No risk flags were raised on this file.</div>")
    if any(r["source"] == "standard" for r in risks):
        risk_block += ("<p class='small muted' style='margin-top:6px'>Mitigations marked "
                       "“standard guidance” come from the bank's standard playbook for "
                       "that kind of flag; the others were proposed by the assessment "
                       "for this file.</p>")

    # ── 3. score ────────────────────────────────────────────────────────────
    if score:
        body = "".join(
            f"<tr class='{'total' if comp == 'Report score' else ''}'><td>{esc(comp)}</td>"
            f"<td class='num'>{esc(pts)}</td><td class='small'>{esc(basis)}</td></tr>"
            for comp, pts, basis in _score_rows(score))
        score_block = (
            f"<div class='score'><div class='score-num'><b>{score['score']}</b>"
            f"<span> / 100</span></div>"
            f"<div class='score-band'><b>{esc(score['band'])}</b> — {esc(score['band_note'])}"
            f"<div class='bar'><i style='width:{score['score']}%'></i></div></div></div>"
            f"<table class='grid' style='margin-top:10px'><thead><tr><th>Component</th>"
            f"<th style='text-align:right'>Points</th><th>Basis</th></tr></thead>"
            f"<tbody>{body}</tbody></table>"
            f"<p class='small muted' style='margin-top:6px'>Computed in code from the "
            f"sealed assessment: eligibility is the share of criteria evidenced "
            f"(unverified criteria earn a quarter credit); risk starts at "
            f"{RISK_MAX} and loses {RISK_FLAG_PENALTY} per risk flag and "
            f"{MISSING_DOC_PENALTY} per missing and {UNREADABLE_DOC_PENALTY} per unreadable document.</p>")
    else:
        score_block = ("<div class='none'>Not scored — the assessment did not return a "
                       "structured decision. See the Detailed report.</div>")
    score_colour = score["colour"] if score else "#66707F"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(c['name'])} — Summary · {esc(job.loan_label)} · {esc(a['subject'])} · {esc(c['date'])}</title>
<style>
{LP.report_css(c['colour'])}
:root{{--score:{score_colour}}}
{_SUMMARY_CSS}
</style></head><body>
<header>
  <div>
    <div class="eyebrow">{esc(c['bank'])} · Governed document processing</div>
    <h1>{esc(c['name'])}</h1>
    <div class="sub"><b>Summary report</b> · {esc(job.loan_label)}
      · <span class="mono">{esc(a['subject'])}</span></div>
    <div class="small muted">{esc(c['date'])}
      · Generated {LP._fmt_dt(report.get('generated_at', ''))}
      · Job <span class="mono">{esc(job.job_id)}</span></div>
  </div>
  <div class="stamp">{esc(c['stamp_text'])}<small>{esc(c['stamp_sub'])}</small></div>
</header>

<div class="fields">
  <div class="f"><b>{esc(c['product_label'])}</b>{esc(job.loan_label)}</div>
  <div class="f"><b>{esc(c['subject_label'])}</b>{esc(a['subject'])}</div>
  <div class="f"><b>{esc(c['verdict_word'])}</b>{esc(c['decision'].replace('_', ' '))}</div>
  <div class="f" style="border-bottom:none"><b>Documents</b><span class="mono">{report['documents_processed']}</span> processed
    · <span class="mono">{report['documents_failed']}</span> unreadable</div>
  <div class="f" style="border-bottom:none"><b>Report date</b>{esc(c['date'])}</div>
  <div class="f" style="border-bottom:none"><b>Report score</b>{esc(score_text(score))}</div>
</div>

<h2>1 · Missing documents and next steps</h2>
<h3>Missing documents ({len(missing) + len(unreadable)})</h3>
{missing_block}
<h3>Next steps ({len(a['next_steps'])})</h3>
{steps_block}

<h2>2 · Risk flags and how to mitigate them ({len(risks)})</h2>
{risk_block}

<h2>3 · Report score</h2>
{score_block}

<footer>
  <b>{esc(c['bank'])}</b> — {esc(c['name'])} (Summary), {esc(c['date'])}. For internal
  credit review only. The criteria, evidence and per-document findings behind this
  summary are in the Detailed report.<br>
  Report SHA-256: <span class="mono">{c['sha']}</span>
</footer>
</body></html>"""


# ─────────────────────────────────────────────────────────────────────────────
# PDF — both reports, built with reportlab from the same sealed data
# ─────────────────────────────────────────────────────────────────────────────

_FONT_CANDIDATES = [
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
     "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("/System/Library/Fonts/Supplemental/Arial.ttf",
     "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
]
_fonts: tuple[str, str, bool] | None = None


def _pdf_fonts() -> tuple[str, str, bool]:
    """(regular, bold, unicode?). The built-in PDF fonts have no rupee sign, so
    a TrueType font is used when one is installed (REPORT_PDF_FONT /
    REPORT_PDF_FONT_BOLD override the search); otherwise Helvetica, with ₹
    written as 'Rs.'."""
    global _fonts
    if _fonts:
        return _fonts
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    env = os.getenv("REPORT_PDF_FONT")
    candidates = ([(env, os.getenv("REPORT_PDF_FONT_BOLD") or env)] if env else []) \
        + _FONT_CANDIDATES
    for regular, bold in candidates:
        if not (regular and Path(regular).exists()):
            continue
        try:
            pdfmetrics.registerFont(TTFont("ReportSans", regular))
            pdfmetrics.registerFont(TTFont(
                "ReportSans-Bold", bold if Path(bold).exists() else regular))
            pdfmetrics.registerFontFamily(
                "ReportSans", normal="ReportSans", bold="ReportSans-Bold",
                italic="ReportSans", boldItalic="ReportSans-Bold")
            _fonts = ("ReportSans", "ReportSans-Bold", True)
            return _fonts
        except Exception as exc:                                  # noqa: BLE001
            log.warning("PDF font %s not usable: %s", regular, exc)
    log.warning("No TrueType font found for PDF reports — using Helvetica "
                "(the rupee sign prints as 'Rs.'). Set REPORT_PDF_FONT to a .ttf.")
    _fonts = ("Helvetica", "Helvetica-Bold", False)
    return _fonts


def write_pdf(job, report: dict, variant: str, path: Path) -> bool:
    """Write one PDF report. Never raises: a PDF problem must not fail a job
    whose HTML and JSON reports are already on disk."""
    try:
        import reportlab                                          # noqa: F401
    except ImportError:
        log.warning("reportlab is not installed — %s not written "
                    "(pip install reportlab)", Path(path).name)
        return False
    try:
        _build_pdf(job, report, variant, Path(path))
        return True
    except Exception as exc:                                      # noqa: BLE001
        log.warning("could not write %s: %s: %s", path, type(exc).__name__, exc)
        return False


def _build_pdf(job, report: dict, variant: str, path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)

    LP = _lp()
    c = _context(job, report)
    a, score = c["a"], c["score"]
    regular, bold, unicode_ok = _pdf_fonts()
    variant_label = "Summary" if variant == "summary" else "Detailed"

    INK, RULE = colors.HexColor("#1B2431"), colors.HexColor("#D5DDE9")
    FAINT, MUTED = colors.HexColor("#F3F6FA"), colors.HexColor("#66707F")
    GREEN, RED, AMBER = "#1E6B4E", "#A33B2E", "#8A5A00"
    MARGIN = 16 * mm
    W = A4[0] - 2 * MARGIN

    def T(value: Any) -> str:
        """Plain text → safe paragraph markup in a font that can print it."""
        s = str("" if value is None else value)
        if not unicode_ok:
            s = (s.replace("₹", "Rs. ").replace("✓", "").replace("✗", "")
                 .encode("cp1252", "replace").decode("cp1252"))
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def style(name, **kw):
        base = dict(fontName=regular, fontSize=9.5, leading=13, textColor=INK)
        base.update(kw)
        return ParagraphStyle(name, **base)

    st_body = style("body")
    st_small = style("small", fontSize=8.5, leading=11.5)
    st_muted = style("muted", fontSize=8.5, leading=11.5, textColor=MUTED)
    st_eyebrow = style("eyebrow", fontSize=7.5, leading=10, textColor=MUTED)
    st_h1 = style("h1", fontName=bold, fontSize=17, leading=21)
    st_h2 = style("h2", fontName=bold, fontSize=8, leading=11, textColor=MUTED,
                  spaceBefore=14, spaceAfter=5)
    st_h3 = style("h3", fontName=bold, fontSize=9.5, spaceBefore=7, spaceAfter=3)
    st_th = style("th", fontName=bold, fontSize=7.5, leading=10, textColor=MUTED)
    st_cell = style("cell", fontSize=9, leading=12)
    st_cell_s = style("cells", fontSize=8, leading=10.5)
    st_num = style("num", fontSize=9, leading=12, alignment=TA_RIGHT)
    st_label = style("label", fontName=bold, fontSize=7, leading=9.5, textColor=MUTED)

    def P(text, st=st_body):
        return Paragraph(T(text), st)

    def M(markup, st=st_cell):                     # caller supplies safe markup
        return Paragraph(markup, st)

    def h2(text):
        return Paragraph(T(text).upper(), st_h2)

    def coloured(text, hexcolour, st=st_cell):
        return M(f'<font color="{hexcolour}"><b>{T(text)}</b></font>', st)

    def status_cell(status):
        s = (status or "").lower()
        return coloured({"met": "met", "not_met": "not met"}.get(s, "unverified"),
                        {"met": GREEN, "not_met": RED}.get(s, AMBER))

    def grid(headers, rows, widths, total_last=False):
        data = [[Paragraph(T(h).upper(), st_th) for h in headers]]
        for row in rows:
            data.append([cell if not isinstance(cell, str) else P(cell, st_cell)
                         for cell in row])
        table = Table(data, colWidths=[W * w for w in widths], repeatRows=1)
        cmds = [("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, 0), 1.2, INK),
                ("LINEBELOW", (0, 1), (-1, -1), 0.5, RULE),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        if total_last:
            cmds += [("LINEABOVE", (0, -1), (-1, -1), 1.2, INK),
                     ("LINEBELOW", (0, -1), (-1, -1), 0, colors.white)]
        table.setStyle(TableStyle(cmds))
        return table

    def fields(pairs, cols=3):
        cells = [[Paragraph(T(label).upper(), st_label), P(value, st_cell)]
                 for label, value in pairs]
        while len(cells) % cols:
            cells.append("")
        data = [cells[i:i + cols] for i in range(0, len(cells), cols)]
        table = Table(data, colWidths=[W / cols] * cols)
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        return table

    def note(text):
        table = Table([[P(text, st_cell)]], colWidths=[W])
        table.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, RULE),
                                   ("BACKGROUND", (0, 0), (-1, -1), FAINT),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                   ("TOPPADDING", (0, 0), (-1, -1), 6),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
        return table

    def bullets(items, numbered=False):
        return [M(f"{i}. {T(x)}" if numbered else f"•&nbsp;&nbsp;{T(x)}",
                  style("li", leftIndent=14, firstLineIndent=-10, spaceAfter=2))
                for i, x in enumerate(items, 1)]

    def list_section(title, items):
        return ([h2(f"{title} ({len(items)})")] + bullets(items)) if items else []

    def score_block():
        if not score:
            return [note("Not scored — the assessment did not return a structured "
                         "decision. See the Detailed report.")]
        col = colors.HexColor(score["colour"])
        filled = max(W * 0.66 * score["score"] / 100, 0.1)
        bar = Table([["", ""]], colWidths=[filled, max(W * 0.66 - filled, 0.1)],
                    rowHeights=[7])
        bar.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, 0), col),
                                 ("BACKGROUND", (1, 0), (1, 0), FAINT),
                                 ("BOX", (0, 0), (-1, -1), 0.5, RULE)]))
        number = M(f'<font color="{score["colour"]}"><b>{score["score"]}</b></font>'
                   f'<font size="11" color="#66707F"> / 100</font>',
                   style("big", fontName=bold, fontSize=34, leading=38,
                         alignment=TA_CENTER))
        band = M(f'<font color="{score["colour"]}"><b>{T(score["band"])}</b></font>'
                 f' — {T(score["band_note"])}', style("band", fontSize=11, leading=15))
        head = Table([[number, [band, Spacer(1, 6), bar]]],
                     colWidths=[W * 0.28, W * 0.72])
        head.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, RULE),
                                  ("LINEAFTER", (0, 0), (0, 0), 0.5, RULE),
                                  ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                  ("LEFTPADDING", (1, 0), (1, 0), 12),
                                  ("TOPPADDING", (0, 0), (-1, -1), 10),
                                  ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
        rows = [[P(comp, style("b", fontName=bold, fontSize=9) if comp == "Report score"
                   else st_cell),
                 P(pts, style("nb", fontName=bold, fontSize=9, alignment=TA_RIGHT)
                   if comp == "Report score" else st_num),
                 P(basis, st_cell_s)] for comp, pts, basis in _score_rows(score)]
        return [head, Spacer(1, 7),
                grid(["Component", "Points", "Basis"], rows, [0.22, 0.14, 0.64],
                     total_last=True),
                Spacer(1, 5),
                P(f"Computed in code from the sealed assessment: eligibility is the "
                  f"share of criteria evidenced (unverified criteria earn a quarter "
                  f"credit); risk starts at {RISK_MAX} and loses {RISK_FLAG_PENALTY} "
                  f"per risk flag, {MISSING_DOC_PENALTY} per missing and {UNREADABLE_DOC_PENALTY} per unreadable "
                  f"document.", st_muted)]

    # ── header ──────────────────────────────────────────────────────────────
    stamp_colour = colors.HexColor(c["colour"])
    stamp = Table(
        [[M(f'<font color="{c["colour"]}"><b>{T(c["stamp_text"])}</b></font>',
            style("stamp", fontName=bold, fontSize=11, leading=14, alignment=TA_CENTER))],
         [M(f'<font color="{c["colour"]}">{T(c["stamp_sub"])}</font>',
            style("stampsub", fontSize=7.5, leading=9.5, alignment=TA_CENTER))]],
        colWidths=[52 * mm])
    stamp.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 2, stamp_colour),
                               ("TOPPADDING", (0, 0), (-1, 0), 6),
                               ("BOTTOMPADDING", (0, 0), (-1, 0), 1),
                               ("TOPPADDING", (0, 1), (-1, 1), 0),
                               ("BOTTOMPADDING", (0, 1), (-1, 1), 6)]))
    title = [
        P(f"{c['bank']} · Governed document processing".upper(), st_eyebrow),
        P(c["name"], st_h1),
        M(f"<b>{variant_label} report</b> · {T(job.loan_label)} · {T(a['subject'])}",
          style("sub", fontSize=10.5, leading=14)),
        P(f"{c['date']} · Generated {LP._fmt_dt(report.get('generated_at', ''))} "
          f"· Job {job.job_id}", st_muted),
    ]
    header = Table([[title, stamp]], colWidths=[W - 56 * mm, 56 * mm])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("LEFTPADDING", (0, 0), (0, 0), 0),
                                ("RIGHTPADDING", (-1, 0), (-1, 0), 0),
                                ("LINEBELOW", (0, 0), (-1, -1), 1.5, INK),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
    story: list = [header, Spacer(1, 10)]

    documents = (f"{report['documents_processed']} processed · "
                 f"{report['documents_failed']} unreadable")

    if variant == "summary":
        story.append(fields([
            (c["product_label"], job.loan_label), (c["subject_label"], a["subject"]),
            (c["verdict_word"], c["decision"].replace("_", " ")),
            ("Documents", documents), ("Report date", c["date"]),
            ("Report score", score_text(score))]))

        # 1 · missing documents and next steps
        missing = [str(m) for m in a["missing_documents"]]
        unreadable = report.get("unreadable") or []
        story.append(h2("1 · Missing documents and next steps"))
        story.append(P(f"Missing documents ({len(missing) + len(unreadable)})", st_h3))
        rows = [[P(str(i), st_num), P(m, st_cell),
                 P("Not in the file — to be collected", st_cell_s)]
                for i, m in enumerate(missing, 1)]
        rows += [[P(str(i), st_num), P(u.get("document"), st_cell),
                  P(f"Supplied but unreadable — resubmit a legible copy "
                    f"({u.get('error')})", st_cell_s)]
                 for i, u in enumerate(unreadable, len(missing) + 1)]
        story.append(grid(["#", "Document", "Status"], rows, [0.06, 0.56, 0.38]) if rows
                     else note("No missing documents were identified in this file."))
        story.append(P(f"Next steps ({len(a['next_steps'])})", st_h3))
        story += (bullets(a["next_steps"], numbered=True) if a["next_steps"]
                  else [note("No further steps were returned by the assessment.")])

        # 2 · risk flags and mitigations
        risks = risk_mitigations(a)
        story.append(h2(f"2 · Risk flags and how to mitigate them ({len(risks)})"))
        if risks:
            rows = [[P(str(i), st_num), coloured(r["risk"], RED),
                     M(T(r["mitigation"]) + (' <font size="7" color="#66707F">'
                       '[STANDARD GUIDANCE]</font>' if r["source"] == "standard" else ""))]
                    for i, r in enumerate(risks, 1)]
            story.append(grid(["#", "Risk flag", "How to mitigate"], rows,
                              [0.06, 0.40, 0.54]))
            if any(r["source"] == "standard" for r in risks):
                story += [Spacer(1, 4), P(
                    "Mitigations marked [STANDARD GUIDANCE] come from the bank's "
                    "standard playbook for that kind of flag; the others were "
                    "proposed by the assessment for this file.", st_muted)]
        else:
            story.append(note("No risk flags were raised on this file."))

        # 3 · score
        block = score_block()
        story += [KeepTogether([h2("3 · Report score"), block[0]])] + block[1:]
        closing = ("The criteria, evidence and per-document findings behind this "
                   "summary are in the Detailed report.")

    else:
        story.append(h2("Applicant file"))
        story.append(fields([
            (c["product_label"], job.loan_label), ("Applicant", a["subject"]),
            ("Confidence", a["confidence"] or "—"), ("Documents", documents),
            ("Report date", c["date"]), ("Report score", score_text(score))]))
        story += [Spacer(1, 0), fields([("Input path", job.input_path)], cols=1)]

        story.append(h2(c["verdict_word"]))
        checks = [k for k in a["checks"] if isinstance(k, dict)]
        story.append(fields([
            (c["verdict_word"], c["decision"].replace("_", " ")),
            ("Checks met", f"{sum(1 for k in checks if k.get('status') == 'met')}"
                           f"/{len(a['checks'])}"),
            ("Missing documents", str(len(a["missing_documents"]))),
            ("Risk flags", str(len(a["risk_flags"])))], cols=4))
        story += [Spacer(1, 5), note(a["rationale"] or report.get("assessment_text")
                                     or "No rationale was returned.")]

        findings = [f for f in a["findings"] if isinstance(f, dict)]
        if findings:
            story.append(h2(f"Findings ({len(findings)})"))
            story.append(grid(["Item", "Value", "Basis"],
                              [[P(f.get("label"), st_cell), P(f.get("value"), st_cell),
                                P(f.get("basis") or "—", st_cell_s)] for f in findings],
                              [0.26, 0.34, 0.40]))
        if checks:
            heading = "Checks" if job.domain == "account" else "Eligibility criteria"
            story.append(h2(f"{heading} ({len(a['checks'])})"))
            story.append(grid(
                ["Criterion", "Status", "Evidence"],
                [[P(k.get("criterion") or k.get("check"), st_cell),
                  status_cell(k.get("status")), P(k.get("evidence") or "—", st_cell_s)]
                 for k in checks], [0.34, 0.14, 0.52]))

        story += list_section("Missing documents", a["missing_documents"])
        story += list_section("Risk flags", a["risk_flags"])
        story += list_section("Next steps", a["next_steps"])

        story.append(h2(f"Documents processed ({len(job.docs)})"))
        rows = []
        for d in job.docs:
            if d.status == "failed":
                rows.append([P(d.name, st_cell_s), coloured("unreadable", RED, st_cell_s),
                             P("—", st_cell_s), P(d.error, st_cell_s)])
                continue
            an = d.analysis if isinstance(d.analysis, dict) else {}
            facts = "<br/>".join(T(f) for f in (an.get("key_facts") or [])[:4]) or "—"
            concerns = an.get("concerns") or []
            if concerns:
                facts += (f'<br/><font color="{RED}"><b>Concern: '
                          f'{T("; ".join(str(x) for x in concerns[:2]))}</b></font>')
            rows.append([P(d.name, st_cell_s), P(an.get("document_type") or "—", st_cell_s),
                         P(an.get("relevance") or "—", st_cell_s), M(facts, st_cell_s)])
        story.append(grid(["Document", "Type", "Relevance", "Key facts"], rows,
                          [0.27, 0.18, 0.11, 0.44]))

        plan = report.get("plan") or {}
        if plan:
            story.append(h2("Processing plan · Planning Agent"))
            if plan.get("applicant_file_summary"):
                story.append(P(plan.get("applicant_file_summary"), st_small))
            story += list_section("Watch-for signals", plan.get("watch_for") or [])
            story += list_section("Expected but absent", plan.get("missing_expected") or [])

        coded = ((job.policy_record or {}).get("code_side") or {}).get("checks") or []
        if coded:
            decided = sum(1 for k in coded if k["status"] in ("met", "not_met"))
            story.append(h2(f"Policy thresholds applied in code ({decided} of "
                            f"{len(coded)} decided)"))
            story.append(P("Bands selected from the policy and compared against the "
                           "parsed figures by the pipeline — no model arithmetic. The "
                           "agent was given these as settled.", st_muted))
            story.append(grid(
                ["Criterion", "Status", "Basis", "Clause"],
                [[P(k["criterion"], st_cell_s), status_cell(k["status"]),
                  P(k["evidence"], st_cell_s),
                  P(f"{k['policy_source']} {k['clause']}", st_cell_s)] for k in coded],
                [0.26, 0.13, 0.37, 0.24]))
        if job.policy_citations:
            rec = job.policy_record or {}
            story.append(h2(f"Credit policy retrieved ({len(job.policy_citations)} clauses)"))
            story.append(P(
                f"Retrieved from the bank's policy pack and supplied to the Processing "
                f"Agent for this assessment — {rec.get('chunks_in_pack', 0):,} clauses "
                f"in the pack, {rec.get('retrieve_ms', 0):.0f} ms, query "
                f"{(rec.get('query_sha256') or '')[:12]}.", st_muted))
            story.append(grid(
                ["Source", "Clause", "Opening", "Score"],
                [[P(k["source"], st_cell_s), P(k["span"], st_cell_s),
                  P(f"{k['preview']}…", st_cell_s), P(f"{k['score']:.2f}", st_num)]
                 for k in job.policy_citations], [0.22, 0.16, 0.52, 0.10]))

        agents = report.get("agents") or []
        story.append(h2(f"Agents ({len(agents)} of {LP.MAX_AGENTS_PER_JOB})"))
        story.append(grid(
            ["Agent", "Role", "Role card", "Model", "Calls"],
            [[P(ag["agent_id"], st_cell_s), P(ag["label"], st_cell_s),
              P(ag["card"], st_cell_s), P(ag["model"], st_cell_s),
              P(str(ag["calls"]), st_num)] for ag in agents],
            [0.22, 0.20, 0.28, 0.20, 0.10]))
        closing = ("Generated deterministically from the sealed eligibility_report.json "
                   "in the run folder — regenerate it at any time from that file.")

    story += [Spacer(1, 16),
              M(f"<b>{T(c['bank'])}</b> — {T(c['name'])} ({variant_label}), "
                f"{T(c['date'])}. For internal credit review only. {T(closing)}", st_muted),
              M(f'Report SHA-256: <font face="Courier" size="7.5">{c["sha"]}</font>',
                st_muted)]

    footer_text = T(f"{c['name']} — {variant_label} · {c['date']}")

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(regular, 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(MARGIN, 9 * mm, footer_text.replace("&amp;", "&"))
        canvas.drawRightString(A4[0] - MARGIN, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    SimpleDocTemplate(
        str(path), pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
        topMargin=14 * mm, bottomMargin=16 * mm,
        title=f"{c['name']} — {variant_label} · {c['date']}",
        author=c["bank"], subject=f"{job.loan_label} · {a['subject']}",
    ).build(story, onFirstPage=on_page, onLaterPages=on_page)
