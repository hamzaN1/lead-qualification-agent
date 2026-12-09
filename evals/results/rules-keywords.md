# Eval: `rules:keywords`

30 labelled enquiries.

| Metric | Value |
|---|---|
| Tier accuracy | 90% |
| **Hot leads missed** | 1 of 11 |
| Leads wrongly marked hot | 0 |
| Wrong fit decision (disqualified vs not) | 2 |
| Avg extraction time | 0 ms |
| Tokens (in / out) | 0 / 0 |
| Est. cost per 1,000 leads | n/a |

## Extraction accuracy by field

| Field | Accuracy |
|---|---|
| emirate | 80% |
| property_type | 80% |
| ownership | 80% |
| monthly_bill_aed | 93% |
| roof_area_sqm | 93% |
| timeline | 87% |
| decision_role | 90% |
| is_relevant | 97% |

## Tier confusion (rows: expected, columns: got)

| | hot | warm | cold | disqualified |
|---|---|---|---|---|
| **hot** | 10 |  | 1 |  |
| **warm** |  | 7 |  |  |
| **cold** |  |  | 5 |  |
| **disqualified** |  |  | 2 | 5 |

## Hot leads missed

- lead-10: scored 42 (cold), expected 105; misread emirate, ownership, monthly_bill_aed, roof_area_sqm, timeline, decision_role
