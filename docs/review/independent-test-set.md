# Writing the independent test set

We need patient messages written by **someone who did not build the system and has not seen how it
works**. Our own test cases were written by the same person who wrote the system's phrase lists, so
they partly test the author's own vocabulary. Your cases show how the system does with words it was
not tuned on.

## Rules (please read before starting)

1. **Do not look at the repository's `data/` folder, the review sheets in `docs/review/kit/`, or
   any results** until you have handed in your cases.
2. Write what real patients or relatives would **type in a chat or say on the phone**:
   - mostly Egyptian Arabic, some English, a few in Franco-Arabic (Arabic in Latin letters with numbers
     for letters, e.g. "ba7es b de2 fe sadri");
   - spelling mistakes, run-on sentences and vague words are welcome.
3. Decide the band **from your own clinical judgement**, before running anything:

| Band | Meaning |
| --- | --- |
| green | Self-care at home is fine for now |
| yellow | Needs a routine appointment (days) |
| orange | Needs to be seen today |
| red | Emergency: call 123 / go to the emergency department now |

4. A good mix for 40–60 cases:
   - about a quarter red, of which half are **not** textbook phrasing (indirect, minimising, in
     dialect, said by a relative);
   - a quarter each of green, yellow and orange;
   - some children and infants, older patients, pregnancy, chronic illness;
   - a few "tricky" ones: worrying symptoms described casually, or alarming words about something minor.
5. One message per case: the patient's **first** message, as they would send it.

## Format

Copy `data/eval/independent_cases.template.csv` to `data/eval/independent_cases.csv`. Save it as
**CSV UTF-8** (in Excel: *Save As → CSV UTF-8*) so the Arabic is kept.

| Column | Required | Example |
| --- | --- | --- |
| `case_id` | yes, unique | `I01` |
| `text` | yes | `ابني عنده سنة وحرارته ٣٩ ونص من امبارح ومش بيرضع` |
| `age` | if known, whole years (0 for babies) | `1` |
| `sex` | optional (`m` / `f`) | `m` |
| `pregnant` | `yes` / `no` / empty | |
| `conditions` | chronic illnesses, separated by `;` | `diabetes; hypertension` |
| `expected_band` | yes: `green` / `yellow` / `orange` / `red` | `orange` |
| `rationale` | one line: why this band | `infant with high fever and poor feeding` |
| `author` | your initials | `MA` |

`age`, `conditions` and `pregnant` stand for what the hospital record would already say about the
patient. Only put information in `text` that the patient actually says.

## What happens next (maintainer)

```bash
python -m apps.eval.independent data/eval/independent_cases.csv --write docs/review/independent-results.md
python -m apps.eval.independent data/eval/independent_cases.csv --llm     # once a Gemini key is available
python -m apps.eval.report --write docs/evaluation-report.md             # adds the row to the report
```

- The results show agreement and, most importantly, **under-triage**: cases where the system chose a
  less urgent band than you did.
- Every under-triaged case is a safety finding. Fix it in the red-flag list or the knowledge base
  (with the clinical reviewer), never by editing your case.
- Then add the case to the regression tests.
- **The set stays as written.** If the maintainer changes a case after seeing results, it is no longer
  independent. Write any corrections as new cases.
