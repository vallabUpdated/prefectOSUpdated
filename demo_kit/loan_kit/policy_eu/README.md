# EU lending rules for Loan Processing

This folder is the rule book the two EU products in Loan Processing use.

| Product in the workspace | Folder | EU-level rules summarised |
|---|---|---|
| Home Loan (EU) | `mortgage_credit/` | Mortgage Credit Directive 2014/17/EU, EBA/GL/2020/06, GDPR, AML due diligence |
| Consumer Loan (EU) | `consumer_credit/` | Consumer Credit Directive (EU) 2023/2225, EBA/GL/2020/06, GDPR, AML due diligence |

In each folder:

- `01_...md` to `08_...md` - the clauses, numbered so a report can cite "clause 3.2".
- `rules.json` - the numeric limits (DSTI by income, LTV by loan amount) that the pipeline applies in code,
  with no model call. Change a limit here and in the matching clause file.

How it is wired: `loan_processing.py` binds each EU product to its folder (`LOAN_TYPES`, key `policy_path`),
and that folder wins over the workspace-wide pack in Settings, so an EU file is never assessed against
another jurisdiction's manual. The criteria shown on the product card come from `DEFAULT_PROMPTS` in the
same file and can be edited in Settings > Processing prompts.

## Read this before showing it to a client

- The lender (Harbourline Bank DAC) is fictional and the policy is a SPECIMEN.
- The clauses summarise EU directives and guidelines in plain words. Directives are transposed into
  national law, and each Member State adds its own rules - for example national LTV, LTI or DSTI limits
  and interest-rate caps. Those national rules are not in this pack.
- The DSTI and LTV numbers are illustrative house limits. EU law does not set them.
- The code-side DSTI uses the instalment of the loan applied for against net pay on the latest payslip.
  Existing credit (clause 3.3) and the stressed-rate test (clause 3.4) are left to the assessment and the reviewer.
- Not legal advice. A real deployment needs the bank's own policy, reviewed by its compliance function.
