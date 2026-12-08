# LLM-as-a-judge report (gemini-3.8-flash)

## 1. Can the judge be trusted? Control cases

20 labels altered on purpose, where the right verdict is known in advance (a total off by 1.00 is wrong; 'Ltd' for 'Limited' or the same day in another format is correct).

**180 of 180 verdicts right (100.0%).**

## 2. The system's extractions: judge versus rules

52 of 53 labelled invoices were found by the system and judged.

| | Rules (run_eval.py) | LLM judge |
|---|---|---|
| Field accuracy | 96.2% | 96.2% |
| Line items all right | 95.2% | 95.2% |

- Agreement on fields (right or not): **100.0%**, Cohen's kappa 1.00
- Agreement on line items: **100.0%** of 42 invoices

### Disagreements

None: the judge and the rules agree on every field and every invoice's line items.

Judge tokens: 75,514 input, 11,362 output, 33,427 thinking.
