"""
eu_loan_extractors.py — code-first parsers for European Union loan documents.

Three layouts, all in EUR with western number format (1,234.56):

    eu_esis      European Standardised Information Sheet (mortgage credit,
                 Directive 2014/17/EU, Annex II)
    eu_secci     Standard European Consumer Credit Information (consumer
                 credit, Directive (EU) 2023/2225)
    eu_payslip   Employee payslip in EUR

They emit the same field names the rest of the pipeline already understands
(principal, emi, rate, months, property_value, net_pay, borrower, employee), so
grouping by applicant, the fact sheet and policy_rules.apply_rules work on EU
files without a second code path. The thresholds themselves (DSTI, LTV) are
NOT here: they live in the policy pack's rules.json and are applied by
policy_rules, which is where a credit officer can read and change them.

Registered from the bottom of loan_extractors.py. Removal: delete this file and
the "EU documents" block there.
"""
from __future__ import annotations

import re

TYPE_MARKERS = [
    ("eu_esis",    "EUROPEAN STANDARDISED INFORMATION SHEET"),
    ("eu_secci",   "STANDARD EUROPEAN CONSUMER CREDIT INFORMATION"),
    ("eu_payslip", "EMPLOYEE PAYSLIP (EUR)"),
]

STRESS_POINTS = 2.0      # the rate rise the information sheet illustrates


def _le():
    import loan_extractors as LE          # late: this module is imported by it
    return LE


def _money_fields(res, rows, pairs) -> None:
    LE = _le()
    for key, label in pairs:
        val = LE._labelled(rows, label)
        if val and LE._is_money(val):
            res.fields[key] = LE._num(val)


def _instalment(principal: float, annual_rate: float, months: int) -> float:
    r = annual_rate / 1200.0
    if r == 0:
        return principal / months
    return principal * r * (1 + r) ** months / ((1 + r) ** months - 1)


def _credit_sheet(res, rows, text, amount_label: str, total_label: str,
                  duration_re: str, rate_name: str) -> None:
    """Shared by the ESIS and the SECCI: the figures, then the arithmetic."""
    LE = _le()
    f = res.fields
    for key, label in (("loan_id", "Application reference"),
                       ("issued", "Date of issue"), ("lender", "Lender")):
        val = LE._labelled(rows, label)
        if val:
            f[key] = val
    _money_fields(res, rows, (
        ("principal", amount_label), ("emi", "Monthly instalment (EUR)"),
        ("total_payable", total_label), ("one_off_costs", "Costs to be paid once (EUR)"),
        ("property_value", "Value of the property (EUR)"),
        ("emi_stressed", "Instalment if the rate rises by 2.00 points (EUR)")))
    for key, pattern, cast in (
            ("rate", r"Borrowing rate\s+([\d.]+)%", float),
            ("months", duration_re, int),
            (rate_name, rate_name.upper() + r"\s+([\d.]+)%", float)):
        m = re.search(pattern, text)
        if m:
            f[key] = cast(m.group(1))
    m = re.search(r"Prepared for:\s*([^,\n]+?)(?:\s{2,}|$)", text, re.M)
    if m:
        f["borrower"] = m.group(1).strip()

    missing = [k for k in ("principal", "emi", "rate", "months") if k not in f]
    if missing:
        res.fail("credit_sheet_fields_not_found", missing=missing)
        return

    expected = _instalment(f["principal"], f["rate"], f["months"])
    ok = abs(expected - f["emi"]) <= LE.RATE_TOLERANCE
    res.add_check("instalment_matches_amortisation", ok, f["emi"], round(expected, 2),
                  f"P={f['principal']:,.2f} r={f['rate']}% n={f['months']}")
    if not ok:
        res.fail("instalment_mismatch", stated=f["emi"], recomputed=round(expected, 2))

    if "total_payable" in f:
        total = f["emi"] * f["months"] + f.get("one_off_costs", 0.0)
        ok = abs(total - f["total_payable"]) <= max(LE.TOLERANCE, 0.01 * f["months"])
        res.add_check("total_payable_is_instalments_plus_costs", ok,
                      f["total_payable"], round(total, 2))
        if not ok:
            res.fail("total_payable_mismatch", stated=f["total_payable"],
                     recomputed=round(total, 2))

    if "emi_stressed" in f:
        stressed = _instalment(f["principal"], f["rate"] + STRESS_POINTS, f["months"])
        ok = abs(stressed - f["emi_stressed"]) <= LE.RATE_TOLERANCE
        res.add_check("stressed_instalment_matches_amortisation", ok,
                      f["emi_stressed"], round(stressed, 2),
                      f"rate {f['rate']}% + {STRESS_POINTS:.2f} points")
        if not ok:
            res.fail("stressed_instalment_mismatch", stated=f["emi_stressed"],
                     recomputed=round(stressed, 2))


def parse_esis(res, rows, text) -> None:
    _credit_sheet(res, rows, text, "Amount of the loan (EUR)",
                  "Total amount to be repaid (EUR)",
                  r"Duration of the loan\s+(\d+)\s+months", "aprc")


def parse_secci(res, rows, text) -> None:
    _credit_sheet(res, rows, text, "Total amount of credit (EUR)",
                  "Total amount payable (EUR)",
                  r"Duration of the credit agreement\s+(\d+)\s+months", "apr")


def parse_payslip(res, rows, text) -> None:
    """The first payslip in the file (the generator puts the latest first)."""
    LE = _le()
    f = res.fields
    for key, label in (("employee", "Employee name"), ("employer", "Employer name"),
                       ("period", "Pay period")):
        val = LE._labelled(rows, label)
        if val:
            f[key] = val
    _money_fields(res, rows, (
        ("gross", "Gross pay (EUR)"), ("tax", "Income tax (EUR)"),
        ("social", "Social insurance (EUR)"), ("pension", "Pension contribution (EUR)"),
        ("deductions", "Total deductions (EUR)"), ("net_pay", "NET PAY (EUR)")))

    if "gross" not in f or "net_pay" not in f:
        res.fail("payslip_fields_not_found",
                 missing=[k for k in ("gross", "net_pay") if k not in f])
        return

    parts = sum(f.get(k, 0.0) for k in ("tax", "social", "pension"))
    if "deductions" in f:
        ok = abs(parts - f["deductions"]) <= LE.TOLERANCE
        res.add_check("deductions_sum", ok, f["deductions"], round(parts, 2))
        if not ok:
            res.fail("deductions_mismatch", stated=f["deductions"], recomputed=round(parts, 2))
    expected = f["gross"] - f.get("deductions", parts)
    ok = abs(expected - f["net_pay"]) <= LE.TOLERANCE
    res.add_check("net_equals_gross_minus_deductions", ok, f["net_pay"], round(expected, 2))
    if not ok:
        res.fail("net_pay_mismatch", stated=f["net_pay"], recomputed=round(expected, 2))


PARSERS = {"eu_esis": parse_esis, "eu_secci": parse_secci, "eu_payslip": parse_payslip}


def is_eu_file(results) -> bool:
    return any(r.doc_type.startswith("eu_") for r in results)


def checks_for_one_applicant(results) -> list[dict]:
    """Cross-document criteria for an EU file, computed in code.

    DSTI and LTV are deliberately absent: they are policy thresholds and come
    from the policy pack (policy_rules.apply_rules), cited to its clause.
    """
    by_type = {}
    for r in results:
        by_type.setdefault(r.doc_type, r)
    sheet = by_type.get("eu_esis") or by_type.get("eu_secci")
    slip = by_type.get("eu_payslip")
    sheet_name = "ESIS" if "eu_esis" in by_type else "SECCI"
    out: list[dict] = []

    def verdict(criterion: str, status: str, evidence: str) -> None:
        out.append({"criterion": criterion, "status": status,
                    "evidence": evidence, "source": "deterministic"})

    if sheet is None:
        verdict("Pre-contractual information sheet (ESIS / SECCI) is in the file",
                "unverified", "no ESIS or SECCI was recognised among the documents")
    else:
        verdict("Pre-contractual information sheet (ESIS / SECCI) is in the file", "met",
                f"{sheet_name} {sheet.document}, issued {sheet.fields.get('issued', 'date not read')}")
        arithmetic = [c for c in sheet.checks]
        failed = [c for c in arithmetic if not c["ok"]]
        if not arithmetic:
            verdict(f"{sheet_name} figures are arithmetically consistent", "unverified",
                    "amount, rate, term or instalment could not be read")
        else:
            verdict(f"{sheet_name} figures are arithmetically consistent",
                    "not_met" if failed else "met",
                    "; ".join(f"{c['check']}: stated {c['stated']:,.2f} vs recomputed "
                              f"{c['recomputed']:,.2f}" for c in (failed or arithmetic)[:3]))

    if slip is None:
        verdict("Payslip arithmetic is internally consistent", "unverified",
                "no payslip was recognised among the documents")
    else:
        verdict("Payslip arithmetic is internally consistent",
                "met" if slip.status == "clean" else "not_met",
                f"gross {slip.fields.get('gross', 0):,.2f}, deductions "
                f"{slip.fields.get('deductions', 0):,.2f}, net {slip.fields.get('net_pay', 0):,.2f}")

    names = {r.doc_type: (r.fields.get("borrower") or r.fields.get("employee")) for r in results}
    names = {k: v for k, v in names.items() if v}
    if len(names) >= 2:
        verdict("Borrower name consistent across documents",
                "met" if len(set(names.values())) == 1 else "not_met",
                "; ".join(f"{k}: {v}" for k, v in names.items()))
    else:
        verdict("Borrower name consistent across documents", "unverified",
                "fewer than two parsed documents name the borrower")
    return out
