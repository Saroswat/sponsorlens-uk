# SponsorLens UK - eval report

Generated 2026-11-28 11:06 UTC from `evals/results/`. Sponsor cases: 50; SOC cases: 38.

## Sponsor-licence verdicts

| System | n | Verdict accuracy | Lenient accuracy | Match precision | Match recall | Brier | ECE | Cost | Run |
|---|---|---|---|---|---|---|---|---|---|
| Fuzzy-only baseline (regex extraction) | 50 | 66% | 72% | 84% | 64% | 0.149 | 0.069 | $0.00 | 2026-11-28 |
| Fuzzy-only baseline (employer name given) | 50 | 82% | 88% | 90% | 86% | 0.086 | 0.042 | $0.00 | 2026-11-28 |

**Lenient accuracy** also accepts a verdict listed in the case's `acceptable_verdicts` (e.g. `likely_match` where the label is `licensed_match` for a trading-name match). Calibration uses lenient correctness.

### By category (strict / lenient)

| Category | n | Fuzzy-only baseline (regex extraction) | Fuzzy-only baseline (employer name given) |
|---|---|---|---|
| brand_to_legal | 6 | 50% / 67% | 83% / 100% |
| exact_legal_name | 6 | 50% / 50% | 100% / 100% |
| no_sponsorship | 5 | 100% / 100% | 100% / 100% |
| not_on_register | 6 | 100% / 100% | 100% / 100% |
| recruiter | 5 | 100% / 100% | 100% / 100% |
| renamed_company | 5 | 0% / 0% | 0% / 0% |
| same_name_other_town | 6 | 83% / 83% | 83% / 83% |
| trading_name | 6 | 67% / 83% | 83% / 100% |
| uk_suffix_variant | 5 | 40% / 60% | 80% / 100% |

### Calibration: Fuzzy-only baseline (regex extraction)

| Confidence bin | n | Mean confidence | Accuracy |
|---|---|---|---|
| 0.4-0.6 | 5 | 0.53 | 60% |
| 0.6-0.8 | 24 | 0.63 | 50% |
| 0.8-1.0 | 21 | 1.00 | 100% |

Misses (14): c02 (exact_legal_name): expected `licensed_match`, got `employer_unknown`; c05 (exact_legal_name): expected `licensed_match`, got `likely_match`; c06 (exact_legal_name): expected `licensed_match`, got `employer_unknown`; c09 (trading_name): expected `licensed_match`, got `employer_unknown`; c15 (brand_to_legal): expected `likely_match`, got `not_found`; c17 (brand_to_legal): expected `licensed_match`, got `employer_unknown`; c19 (uk_suffix_variant): expected `licensed_match`, got `employer_unknown`; c23 (uk_suffix_variant): expected `licensed_match`, got `employer_unknown`; c28 (same_name_other_town): expected `licensed_match`, got `ambiguous`; c30 (renamed_company): expected `likely_match`, got `employer_unknown`; c31 (renamed_company): expected `likely_match`, got `not_found`; c32 (renamed_company): expected `likely_match`, got `not_found`; c33 (renamed_company): expected `likely_match`, got `not_found`; c34 (renamed_company): expected `likely_match`, got `not_found`

### Calibration: Fuzzy-only baseline (employer name given)

| Confidence bin | n | Mean confidence | Accuracy |
|---|---|---|---|
| 0.4-0.6 | 5 | 0.53 | 60% |
| 0.6-0.8 | 16 | 0.64 | 75% |
| 0.8-1.0 | 29 | 1.00 | 100% |

Misses (6): c28 (same_name_other_town): expected `licensed_match`, got `ambiguous`; c30 (renamed_company): expected `likely_match`, got `not_found`; c31 (renamed_company): expected `likely_match`, got `not_found`; c32 (renamed_company): expected `likely_match`, got `not_found`; c33 (renamed_company): expected `likely_match`, got `not_found`; c34 (renamed_company): expected `likely_match`, got `not_found`

## Role classification (SOC 2020)

| System | n | Top-1 | Top-3 | Vague titles top-1 / top-3 | CASCOT top-1 | CASCOT top-3 | Eligibility status accuracy | Cost |
|---|---|---|---|---|---|---|---|---|
| Fuzzy title match only | 38 | 61% | 76% | 29% / 65% | - (no labels yet) | - | 87% | $0.00 |
| Fuzzy + embeddings, no model | 38 | 87% | 95% | 71% / 88% | - (no labels yet) | - | 92% | $0.00 |

Top-1/Top-3 are against our hand labels (`expected_codes`, any listed alternative counts). CASCOT agreement uses `cascot_code`, filled in by hand from CascotWeb (never called by the app). Eligibility status accuracy compares the status for the predicted top code with the status for the expected code.

## Data

- Register date: 2026-11-27
- SOC coding index: Version 14: 27 August 2026
- Labels were written against the register of 2026-11-27; a later register can change the right answer.
