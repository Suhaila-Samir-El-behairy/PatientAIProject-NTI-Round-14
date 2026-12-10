# Clinical review: instructions for the reviewing doctor

Thank you for reviewing PatientAI. It is an automated assistant that answers a hospital's chat,
phone and SMS in Egyptian Arabic. It sorts patients into four urgency bands, books an appointment
in the right time window, and pages the on-call doctor in an emergency. **It never diagnoses or
prescribes.**

Everything clinical it knows is in four spreadsheets in [`kit/`](kit/). A student team wrote them,
and **no clinician has checked them yet.** Your review decides whether they are safe enough for a
supervised pilot.

## What the system does with this content

1. **Red-flag phrases** (`red_flags_review.csv`).
   - These are checked first, on every message, by plain text matching. There is no AI in this step.
   - If a phrase matches, the patient is told to call 123 at once and the on-call doctor is paged.
     The system does not wait for anything else.
   - A **missing** phrase is the most dangerous kind of error.
2. **Symptoms.** If there is no red flag, an AI model turns the patient's words into a list of known
   symptoms, each with a severity (0–10) and how long it has lasted. The model **never** chooses the band.
3. **Knowledge base** (`kb_review.csv`). Each symptom has:
   - a protocol entry with a **base weight** (how worrying the symptom is on its own, 0–1);
   - the clinic it belongs to;
   - the **advice text** the patient reads, in English and Egyptian Arabic.
4. **Scoring rules** (`scoring_rules_review.csv`).
   - A fixed formula turns weights, severity, duration, age and chronic conditions into a score.
   - The score gives the band, and the safety floors apply on top (for example, severe pain is always
     at least orange).
   - This sheet is generated from the code itself, so it shows exactly what the system does.
5. **Gold cases** (`gold_cases_review.csv`). These are 52 example patients with the band we believe is
   correct. We measure the system against them, so a wrong expected band hides a wrong system.

## How to fill in the sheets

Open each `.csv` in Excel or Google Sheets; the Arabic should display correctly. Fill in only the
last three columns:

| Column | What to write |
| --- | --- |
| `decision` | `agree`; or `change` (with the change in the next column); or `remove` (the row should not exist) |
| `proposed_change` | What it should be instead. Examples: a new weight (`0.55`), the correct band (`orange`), corrected advice text |
| `comment` | Your reasoning, or anything we should know |

- **To add something missing,** such as a red-flag phrase patients really say, a symptom, or a case,
  add a new row at the bottom. Write `add` in `decision` and put the content in the matching columns
  or in `proposed_change`.
- **Do not edit** the other columns or `fingerprint`. The fingerprint lets us detect content that
  changed after you reviewed it.

## What to look for

**Red flags** (`red_flags_review.csv`, about 220 phrases in English, Arabic and Franco-Arabic, i.e.
Arabic written in Latin letters):

- Is each phrase really an emergency? Mark `remove` for phrases that would send many non-urgent
  patients to 123.
- **Most important:** what do Egyptian patients and families actually say for each emergency? Think
  of dialect, euphemisms, and how a worried mother or an older man would put it. Add every common
  phrasing that is missing.
- Are any emergency categories missing altogether? The current nine are:
  - breathing difficulty
  - chest pain
  - unconscious
  - suicidal
  - stroke symptoms
  - severe bleeding
  - seizure
  - anaphylaxis
  - poisoning/overdose

  Categories with **no** red flag today include:
  - obstetric emergencies (bleeding or reduced movements in pregnancy);
  - an infant who is floppy or not feeding;
  - meningitis signs (fever with stiff neck or rash);
  - severe burns;
  - head injury with vomiting or confusion;
  - sudden severe headache.

  Some of these reach orange through the scoring rules, but not red.

**Knowledge base** (`kb_review.csv`, 25 entries):

- `base_weight`: is the order between symptoms right? (Chest discomfort should weigh more than a
  runny nose.)
- `specialty`: is it the right clinic?
- `advice_en` / `advice_ar`: is the advice safe, correct and understandable? Does it say when to come
  back or call 123? Is any medicine or dose mentioned appropriate for over-the-counter use?
- `source`: the sources are marked "illustrative". If you know the right guideline, name it.

**Scoring rules** (`scoring_rules_review.csv`, 14 rules):

- Are the band thresholds and safety floors right?
- Are any rules missing, for example around chronic conditions, the elderly, pregnancy, or children?
- R12 (degraded mode) and R11 (unclear answers) are deliberately cautious. Is that the right trade-off?

**Gold cases** (`gold_cases_review.csv`, 52 cases):

- Read `text`, `age`, `conditions` and `symptoms_as_understood`, then decide which band **you** would
  give. If it differs from `expected_band`, write `change` and your band.
- `system_band` shows what the system currently answers. Where it differs from yours, say why in
  `comment`.
- The over-triage direction (more urgent than needed) is accepted on purpose, but tell us if it
  would overload clinics.

## When you are done

Send the four files back, or commit them if you have repository access. The maintainer then:

1. Runs `python -m apps.eval.review_kit status`, which lists every change request.
2. Makes the changes and runs `python -m apps.eval.review_kit make`. Changed rows come back empty and
   marked *stale*.
3. Sends the stale rows back to you for a quick second look.

When `status` prints **READY FOR SIGN-OFF**, please fill in this row in `docs/dpia.md` §5:

| Role | Name | Decision | Date |
| --- | --- | --- | --- |
| Clinical lead | your name | "Content reviewed; acceptable for a supervised pilot with synthetic data" (or your own wording and any conditions) | date |

The evaluation report row "Clinician review" moves from NOT RUN to PASS only then.
