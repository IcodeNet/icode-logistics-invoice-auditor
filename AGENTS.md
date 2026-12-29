# AGENTS.md

acme-logistics' freight invoice and rate-card auditor (Python, Pydantic, Polars, the Anthropic SDK on recorded
replies), carried on from the capstone of course 6, [icode-course-fde-data](https://github.com/IcodeNet/icode-course-fde-data).
Read README.md for what it does.

## Commands

```bash
uv sync --locked                                     # install exactly what uv.lock pins
uv run ruff check . && uv run ruff format --check .  # lint and layout
uv run mypy invoice_auditor                          # types, strict
uv run pytest                                        # tests
uv run python -m invoice_auditor.evidence            # the evidence pack and the handover note; exits 1 if not ready
```

## Rules

- One module per step of the course's Module 8, each as its step built it, with the parts the steps share in
  `common.py`. README.md's "Changes since the course" lists every way the code differs from the course's solution,
  each with a test in `tests/test_changes.py`. A fix that also applies to the course goes to the course too, so the
  two stay in step.
- Money is whole pence or cents with its currency; pounds and euros are never added together. Every number keeps its
  lineage: file, row, contract version and rate card.
- A fee that is not on the rate card is never agreed, whatever was paid before. A golden case's expected answer is
  written by a person, never produced by the code under test.
- A model's reply is data from outside: a text invoice's lines are found on the text and held to the same contract as
  a file, and a dispute draft names nobody and is sent only with a person's approval of its exact text.
- Personal data stays out of every model call: names become keyed pseudonyms and phone numbers are removed. The key
  comes from `AUDITOR_PSEUDONYM_KEY`, never from a file.
- Invented data only. acme-logistics, its carriers, customers, drivers and every invoice here are made up. No real
  company's or person's data anywhere.
- Tests and CI never call a model, a broker or the internet. Pin dependencies to the versions course 6 pins, and add
  none it does not use. Commit `uv.lock`.
- Name a limit in README.md's "What it does not cover" rather than adding machinery for it.
- Every change updates the README where it changes what a reader sees.
- British English, present tense, plain words; explain any technical term, id or number.
- Keep it small and readable. Licence: free to use, not to copy or resell (see LICENSE).
