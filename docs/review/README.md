# Review kits

Some checks can only be done by people other than the person who built the system. Each kit below
gives that person everything they need without reading the code. The results feed back into the
repository, and from there into `docs/evaluation-report.md`.

| Kit | Who | Time needed | Output | Blocks real patients? |
| --- | --- | --- | --- | --- |
| [Clinical review](clinical-review.md) | A doctor, ideally emergency or family medicine, who knows Egyptian patients | 4–6 hours | Filled sheets in `kit/`, then sign-off in `docs/dpia.md` §5 | **Yes** (DPIA R1) |
| [Independent test set](independent-test-set.md) | A clinician or senior nurse who has **not** seen the system's phrase lists or results | 3–4 hours for 40–60 cases | `data/eval/independent_cases.csv` | Yes, as evidence for R1 |
| [Manual red team and penetration test](red-team-checklist.md) | Someone technical who did not build the system | 1–2 days | Findings in the template, then regression tests in `tests/redteam/` | Yes (DPIA action plan) |
| [DPO and legal handover](dpo-handover.md) | The hospital's data protection officer and legal counsel | Meetings | Decisions recorded in `docs/dpia.md` | **Yes** (DPIA R3) |

Suggested order:

1. Clinical review and the independent test set **in parallel**. The independent author must not see
   the clinical sheets.
2. Fix what they find.
3. Regenerate the sheets and get the changed rows re-reviewed.
4. Red team on the fixed version.
5. DPO sign-off last, with the other results attached.

Commands for the project team:

```bash
python -m apps.eval.review_kit make        # refresh the clinical sheets after any content change
python -m apps.eval.review_kit status      # progress; exit code 0 only when fully signed off
python -m apps.eval.independent            # score data/eval/independent_cases.csv
python -m apps.eval.report --write docs/evaluation-report.md   # both show up in the report
```
