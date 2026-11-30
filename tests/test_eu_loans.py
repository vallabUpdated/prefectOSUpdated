"""EU loan products: rule prompts, the policy pack applied in code, and the mock files."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo_kit" / "loan_kit"))

import eu_loan_docs                      # noqa: E402
import loan_extractors as LE             # noqa: E402
import loan_policy                       # noqa: E402
import loan_processing as lp             # noqa: E402
import policy_rules as PR                # noqa: E402


@pytest.fixture(scope="module")
def packs(tmp_path_factory):
    out = tmp_path_factory.mktemp("bundles_eu")
    eu_loan_docs.build(out)
    return out


def run(packs, name):
    results = [LE.extract_document(p) for p in sorted((packs / name).glob("*.pdf"))]
    sheet = LE.fact_sheet(results)
    kind = "eu_home" if "home" in name else "eu_consumer"
    coded = loan_policy.apply_in_code(lp.type_policy_path(kind), sheet)
    return results, sheet, {c["criterion"].split("] ")[-1]: c for c in coded.checks}


def test_eu_products_are_registered_with_their_own_rule_book():
    ids = [t["id"] for t in lp.LOAN_TYPES]
    assert ids[:4] == ["home", "vehicle", "mortgage", "personal"]       # existing order untouched
    assert ids[4:] == ["eu_home", "eu_consumer"]
    assert "2014/17/EU" in lp.prompt_for("eu_home")
    assert "2023/2225" in lp.prompt_for("eu_consumer")
    assert lp.type_policy_path("eu_home").endswith("mortgage_credit")
    assert lp.type_policy_path("eu_consumer").endswith("consumer_credit")
    assert lp.type_policy_path("home") == ""                            # Indian products unchanged


def test_rule_books_are_well_formed():
    for folder, keys in (("mortgage_credit", {"foir", "ltv"}), ("consumer_credit", {"foir"})):
        rules = json.loads((ROOT / lp.EU_POLICY_ROOT / folder / "rules.json").read_text(encoding="utf-8"))
        assert {k for k in rules if not k.startswith("_")} == keys
        assert rules["_currency"] == "EUR"
        for key in keys:
            clause_file = (ROOT / lp.EU_POLICY_ROOT / folder / rules[key]["source"]).read_text(encoding="utf-8")
            for band in rules[key]["bands"]:
                assert band["text"] in clause_file                      # quoted clause exists verbatim


def test_home_positive_is_settled_in_code(packs):
    results, sheet, pol = run(packs, "eu_home_loan_positive")
    assert len(sheet["applicants_detected"]) == 1
    assert len(sheet["applicants_detected"][0]["documents"]) == 8
    assert pol["DSTI within the policy ceiling"]["status"] == "met"
    assert "EUR 1,454.85 / net EUR 4,650.00 = 31.29% vs 40%" in pol["DSTI within the policy ceiling"]["evidence"]
    assert pol["Loan to value within the policy ceiling"]["status"] == "met"
    assert "80.00% against a 90% ceiling" in pol["Loan to value within the policy ceiling"]["evidence"]
    assert all(c["status"] == "met" for c in sheet["criteria_computed_in_code"])
    assert not any("FOIR" in c["criterion"] for c in sheet["criteria_computed_in_code"])


def test_home_negative_fails_dsti_ltv_and_payslip(packs):
    results, sheet, pol = run(packs, "eu_home_loan_negative")
    assert pol["DSTI within the policy ceiling"]["status"] == "not_met"
    assert pol["DSTI within the policy ceiling"]["clause"] == "3.2"
    assert pol["Loan to value within the policy ceiling"]["status"] == "not_met"
    assert "95.00% against a 80% ceiling" in pol["Loan to value within the policy ceiling"]["evidence"]
    slip = next(r for r in results if r.doc_type == "eu_payslip")
    assert [e["reason"] for e in slip.exceptions] == ["net_pay_mismatch"]
    bad = [c["criterion"] for c in sheet["criteria_computed_in_code"] if c["status"] == "not_met"]
    assert bad == ["Payslip arithmetic is internally consistent"]


def test_consumer_packs(packs):
    _, sheet, pol = run(packs, "eu_consumer_loan_positive")
    assert pol["DSTI within the policy ceiling"]["status"] == "met"
    assert "Loan to value within the policy ceiling" not in pol         # unsecured: no LTV rule
    _, sheet, pol = run(packs, "eu_consumer_loan_negative")
    assert pol["DSTI within the policy ceiling"]["status"] == "not_met"
    assert "32.75% vs 30%" in pol["DSTI within the policy ceiling"]["evidence"]


def test_only_the_intended_documents_are_parsed_and_all_are_specimen(packs):
    for pack in packs.iterdir():
        types = {p.name: LE.extract_document(p).doc_type for p in pack.glob("*.pdf")}
        parsed = sorted(t for t in types.values() if t != "unknown")
        assert parsed in (["eu_esis", "eu_payslip"], ["eu_payslip", "eu_secci"]), (pack.name, types)
        for p in pack.glob("*.pdf"):
            text, _ = lp.extract_text(p)
            assert "SPECIMEN" in text
            assert "₹" not in text and "Rs" not in text.split()
        assert "Expected decision" in (pack / "README.txt").read_text(encoding="utf-8")


def test_indian_wording_is_unchanged_without_currency_setting():
    rules = {"foir": {"source": "p.md", "clause": "4.2", "bands": [
        {"min": 0, "max": 1e12, "ceiling_pct": 50, "condition": "", "text": "(a) FOIR 50%", "clause": "4.2"}]}}
    check = PR.apply_rules(rules, {"name": "", "net_pay": 157351.95, "emi": 40000.0})[0]
    assert check["criterion"] == "FOIR within the policy ceiling"
    assert "EMI 40,000.00 / net 1,57,351.95" in check["evidence"]


def test_existing_indian_pack_still_uses_its_own_checks():
    results = [LE.extract_document(p) for p in
               sorted((ROOT / "demo_kit/loan_kit/bundles/home_loan_positive").glob("*.pdf"))]
    names = [c["criterion"] for c in LE.cross_document_checks(results)]
    assert names[0] == "FOIR (EMI to net income) at or below 50%" and len(names) == 7
