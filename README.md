# Freight invoice and rate-card auditor

An [iCode.net](https://icode.net) portfolio project for **logistics**.

**The goal:** check every line of every carrier's invoice against the rate card both sides agreed and against the delivery records, find every overcharge to the penny, explain each one in words finance can check, and show the customer, with numbers it agreed before the build, that the auditor finds what it should, disputes nothing that is right, approves no fee nobody agreed, and sends no person's name to a model.

**What it builds:** a reconciliation pipeline in Python with two small model steps, and the evidence around it. It lands each carrier's file once by the hash of its bytes, reads it by the contract version agreed when it landed, and quarantines every row the contract refuses. It reads one carrier's invoices, which arrive as text, with a model (played by recorded replies), and holds every line it returns to the same contract. It consumes the delivery events so that a crash never loses one. It matches every line to its consignment without counting any money twice, prices it by the carrier's own rate card (chargeable weight, tier, fuel surcharge by date, the card's own rounding rule, detention only for the minutes the events prove), and gives it a finding with every step of the price. It gates each load, builds the month's report for finance tied to control totals, drafts each dispute with a model from the findings with drivers' names and UK mobile numbers removed, and sends nothing until a named person approves the exact text. Then an evidence pack: a golden set of invoice lines with overcharges worked out by hand, the customer's six numbers measured from the evidence alone, and a handover note that says whether the customer can take it over.

**Why:** shippers and freight forwarders lose part of their freight spend to billing errors: deliveries billed a weight tier too high, fuel surcharges at an old rate or on the wrong price, detention for longer than the driver waited, fees nobody agreed, and charges billed twice. Nobody can check thousands of lines a month by hand against rate cards and delivery records, so most are paid as billed, and an AI put on top of the raw files answers as confidently when the data is wrong as when it is right. This project does the work that decides whether the numbers are right, before any AI step, and shows the evidence.

The customer is acme-logistics, an invented freight company with depots in the English Midlands, and its carriers are Acme Haulage, Acme Northern Freight and Acme Euro Transport. Every company, invoice, consignment, price, driver, phone number and event here is made up. The phone numbers are in the range Ofcom keeps for drama, so none can be real.

## The course that builds it

This is the capstone of [course 6, Data pipelines for AI](https://github.com/IcodeNet/icode-course-fde-data), in the forward deployed AI engineer track. Its [Module 8](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/80/README.md) builds the auditor step by step, from [step 8.1, the brief, the contracts and the success criteria](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/80/README.md), to [step 8.8, gated and handed over](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/87/README.md), and goes back over it in [step 8.9, the recap](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/89/README.md). Modules 1 to 7 of the course teach each part on its own first: landing and contracts, money and units, copies and joins, SQL and dbt, streams, lineage and quality, and reconciliation and personal data. The code here is the course's solution to each step, put into one Python package that a business can run. A step number in a comment, such as "step 7.3", is a step of course 6.

## What is in it

One module per step of Module 8, in [`invoice_auditor`](invoice_auditor), with its invented data in [`invoice_auditor/data`](invoice_auditor/data).

| Module | Course step | What it does |
|---|---|---|
| [`brief.py`](invoice_auditor/brief.py) | [8.1 The brief, the contracts and the success criteria](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/80/README.md) | Checks the agreed criteria in [`criteria.json`](invoice_auditor/data/criteria.json) (below), gives each a verdict of met, missed or not measured, and writes the line that says whether the auditor is ready to hand over. A number that was not measured is never met |
| [`ingest.py`](invoice_auditor/ingest.py) | [8.2 Three carriers and the event stream](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/81/README.md) | Lands each file once by its SHA-256 hash (a fingerprint of the file's bytes), picks the contract version in force when it landed from [`contracts.json`](invoice_auditor/data/contracts.json) and refuses a header that does not match it, quarantines every row that breaks a rule with the rule, and stores each delivery event before it commits the event's offset |
| [`extract.py`](invoice_auditor/extract.py) | [8.3 Invoices that arrive as text](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/82/README.md) | Reads Acme Euro Transport's text invoice with one structured-output call, checks every returned line against its own row of the text, the invoice number and date against the header and the currency against the column headings, adds the lines up against the total printed on the Total row, sends the whole invoice to a person when a line is not there, and holds every line to the same contract as a file |
| [`matching.py`](invoice_auditor/matching.py) | [8.4 Prices and matches](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/83/README.md) | Keeps the latest update of each consignment, by moment and with no ties, and joins every line to it in Polars (a library for tables in Python): the shipments counted per key first, unmatched lines kept, and the rows and pence checked after |
| [`pricing.py`](invoice_auditor/pricing.py) | [8.5 Every difference, to the penny](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/84/README.md) | Prices every line by its carrier's card in [`rate_cards.json`](invoice_auditor/data/rate_cards.json) and gives it a finding: agreed, overcharged, undercharged, waiting for evidence, unmatched, or refused for a line billed in another currency than its card's, with every step of its price. A fee not on the card is agreed at nothing, and a past payment in [`history.json`](invoice_auditor/data/history.json) is evidence, never approval |
| [`report.py`](invoice_auditor/report.py) | [8.6 Lineage, the quality gate and the report](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/85/README.md) | Runs the checks in [`checks.json`](invoice_auditor/data/checks.json) on every load, holds back one that fails a stop check, and builds finance's report per carrier, month and currency, each section tied to a control total read from the loads, every line in one of course 6's six groups (agreed, overcharged, undercharged, unmatched, waiting for evidence, refused) with its lineage, after checking every line is there once by its file and row; every quarantined row and warning is listed. Two loads with one file name are refused |
| [`dispute.py`](invoice_auditor/dispute.py) | [8.7 A dispute for a person to approve](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/86/README.md) | Sends a model only the overcharged lines and their evidence, with every name in [`people.json`](invoice_auditor/data/people.json) replaced by a keyed pseudonym and every UK mobile number removed (written with spaces, hyphens, brackets or a line break; not one written with full stops), by course 6 step 7.3's own redaction; checks the draft for names, numbers, every line and the total; and sends it only with a named approval of its exact text |
| [`evidence.py`](invoice_auditor/evidence.py) | [8.8 Gated, and handed over](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/87/README.md) | Runs the golden set in [`golden.json`](invoice_auditor/data/golden.json) through the auditor, measures the six numbers from the records, the report and every request sent to a model, drafts and scans a dispute for every carrier with an overcharge, writes the handover note, and exits with 1 when it is not ready |

[`common.py`](invoice_auditor/common.py) holds what the steps share: exact money, consignment references, UK months, and the shapes of an invoice line, a quarantined row and a delivery event.

**The customer's criteria.** The numbers in `criteria.json`, each with its owner and its reason in the customer's words:

| Number | Kind | Agreed | What it means |
|---|---|---|---|
| `overcharges_found` | share | at least 1 | Of the golden lines that hide an overcharge, the share the auditor disputes. 1 means every one |
| `found_to_the_penny` | share | at least 1 | Of those it disputes, the share whose amount is exactly right |
| `false_disputes` | share | at most 0.02 | Of the golden lines billed at the agreed price, the share it disputes all the same |
| `out_of_contract_approved` | gate | at most 0 | Lines with a fee that is not on the rate card that it approves |
| `unexplained_pence` | gate | at most 0 | Pence of the accepted lines' billed total that no line of the report explains, over and under added, never netted. Quarantined rows are listed beside the report, never priced |
| `personal_data_to_model` | gate | at most 0 | Mentions of people in the register, and numbers of ten digits or more (every UK phone number has ten or eleven), in anything sent to a model. The numbers are found without the redaction's own pattern; someone who is not in the register cannot be found by name |

A share is a fraction from 0 to 1; a gate is a count that must stay at zero.

## Run it

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/getting-started/installation/) (Python's package manager). Nothing calls a model, a broker or the internet: the carriers' files, the events and the models' replies are recorded files, so there is no account, no key and no charge.

```sh
git clone https://github.com/IcodeNet/icode-logistics-invoice-auditor.git
cd icode-logistics-invoice-auditor
uv sync --locked                                  # installs exactly what uv.lock pins

uv run python -m invoice_auditor.evidence         # the six numbers and the handover note
uv run python -m invoice_auditor.ingest           # November's files landed and read, and the events through a crash
uv run python -m invoice_auditor.extract          # the text invoice with each recorded reply
uv run python -m invoice_auditor.pricing          # every line that is not agreed, with its evidence
uv run python -m invoice_auditor.report           # the gate's records and finance's report
uv run python -m invoice_auditor.dispute          # the dispute to Acme Haulage, stopped, approved and sent
```

The dispute demo makes pseudonyms with the key in `AUDITOR_PSEUDONYM_KEY`, at least 32 bytes; without one it says so and uses the example key, which is for the demo and the tests only. A deployment keeps the key in its secret store and puts it in the environment, never in a file here: anyone with the key can test a name against a pseudonym.

## Test it

```sh
uv run ruff check .             # lint: checks the code for common mistakes
uv run ruff format --check .    # layout
uv run mypy invoice_auditor     # types, in strict mode
uv run pytest                   # the tests
```

The tests are the course's tests for each step of Module 8, with more in [`tests/test_changes.py`](tests/test_changes.py) for the changes below. Each course test catches a mistake the course plants on purpose, such as a new layout read under the old contract, an offset committed before its event is stored, a line the model invented, a join that counts a detention charge twice, a fuel surcharge worked out on what was billed, a fee approved because it was paid last month, a report built from a load that failed its gate, a draft that names a driver, or a golden answer copied from the code under test. [CI](.github/workflows/ci.yml) (continuous integration: the checks GitHub runs on every change) runs the four commands, then the evidence pack, which fails the run unless every criterion is met and every golden line is judged as a person judged it: a change that gets one golden line wrong fails CI.

## What it does not cover

It is the first version of the auditor, kept small on purpose, so these limits are named here rather than built:

- **No real model, broker or file store.** The models' replies are recorded; calling a real model is the subject of [course 2, Calling frontier models in production](https://github.com/IcodeNet/icode-course-fde-models), behind the same calls. Kafka is played by an in-memory fake, as [course 6's step 5.1](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/50/README.md) teaches, and the landing area and the event store live in memory for one run.
- **One month, in memory.** November 2026's lines run in Polars in one process. A customer with millions of lines a month moves the pricing into SQL or dbt models, as [course 6's step 4.3](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/44/README.md) builds it, with the same counts as tests.
- **Fifteen golden lines.** Enough to show the method, too few for a real sign-off: the golden set grows with every new kind of mistake finance finds, each with its answer worked out by hand.
- **No exchange rates in the report.** Each carrier's lines are priced and reported in its card's currency, so pounds and euros are never added; one total in pounds for the whole month needs the rates by invoice date of [course 6's step 2.2](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/22/README.md).
- **No retention schedule or erasure.** [Course 6's step 7.4](https://github.com/IcodeNet/icode-course-fde-data/blob/main/course/exercises/76/README.md) keeps and deletes by a written schedule; the auditor's files and notes need the same before it holds real data.
- **The register of people is a file.** A deployment keeps it with the data protection lead, and every approval and every sent dispute in an audit log. A person who is not in the register is not redacted and not counted, and a phone number other than a UK mobile, or a mobile number written with full stops (07700.900123), is counted by the check but not removed by the redaction. The check counts any ten digits or more, so a date followed by a time ("2026-11-20 09:15") counts as a possible number: it can give a false "Not ready", never a missed phone number.
- **Anyone can approve.** An approval is any non-empty name with the draft's hash; there is no list of who may approve a dispute. A deployment checks the approver against its own staff directory.
- **Not run in the customer's environment.** Containers, scheduled runs, the key in a secret store and data kept in the UK are the subject of [course 7, Ship it in the customer's environment](https://github.com/IcodeNet/icode-course-fde-ship).

## Use it for your own freight spend

1. Agree your own criteria in the shape of [`criteria.json`](invoice_auditor/data/criteria.json), each with the person who answers for it, before you build anything.
2. Write a contract for each carrier's layout in [`contracts.json`](invoice_auditor/data/contracts.json), version by version, and a rate card for each in [`rate_cards.json`](invoice_auditor/data/rate_cards.json), agreed with the carrier.
3. Replace the recorded replies with a real model, and the fake consumer with your broker's client, behind the same calls.
4. Keep the pseudonym key in your secret store and the register of people with your data protection lead.
5. Write your own golden set with your finance team, each answer worked out by hand, and run the evidence pack before anyone relies on a dispute.

Carriers' notes can name drivers and recipients. Agree with your data protection officer what the auditor may keep, where the model runs and what it is sent. Never put real invoices or people's data in this repository.

## Changes since the course

The code is the course's solution for each step, with these changes, tested in [`tests/test_changes.py`](tests/test_changes.py):

- **One package.** The course gives each step its earlier steps' code as files beside it; here each module is in `invoice_auditor` once, imported as `invoice_auditor.<module>`, and its data is in `invoice_auditor/data`, found from the module's own path rather than the current folder. The project is not built or installed as a package (`package = false` in `pyproject.toml`), so the commands above run from the repository's root, where `uv run` finds `invoice_auditor`.
- **The pseudonym key from the environment.** `key_from_environment` reads `AUDITOR_PSEUDONYM_KEY` and refuses a key that is missing or shorter than 32 bytes, so a deployment never makes pseudonyms with the example key. The dispute demo uses it when it is set.
- **The evidence pack is a gate.** `python -m invoice_auditor.evidence` exits with 1 when the handover note is not "Ready to hand over", so CI fails a change that misses any criterion.

## Where it fits

It is the sixth of iCode's logistics portfolio projects, the ones listed on [icode.net](https://icode.net), and the result of course 6 of the forward deployed AI engineer track. It is built from the earlier courses' parts:

- [Course 1, Production Python for AI engineers](https://github.com/IcodeNet/icode-course-fde-python): typed Pydantic models, safe errors and tests. Its capstone is [icode-hotel-ops-log](https://github.com/IcodeNet/icode-hotel-ops-log).
- [Course 2, Calling frontier models in production](https://github.com/IcodeNet/icode-course-fde-models): structured output and recorded replies. Its capstone is [icode-hotel-guest-assistant](https://github.com/IcodeNet/icode-hotel-guest-assistant).
- [Course 4, Retrieval in the enterprise](https://github.com/IcodeNet/icode-course-fde-retrieval): content hashes and freshness per source, for documents. Its capstone is [icode-council-policy-search](https://github.com/IcodeNet/icode-council-policy-search).
- [Course 5, Eval gates and production monitoring](https://github.com/IcodeNet/icode-course-fde-evals): criteria agreed first, a golden set and a gate on every change, which the evidence pack applies here.

Next, [course 7, Ship it in the customer's environment](https://github.com/IcodeNet/icode-course-fde-ship), runs a service like this one where the customer runs things, as [icode-law-intake-assistant](https://github.com/IcodeNet/icode-law-intake-assistant) does.

## Licence

Free to use and learn from, not to copy or resell: see [LICENSE](LICENSE). The code uses third-party libraries under their own licences.

## About iCode.net

iCode.net Limited is an AI agency that builds and tests AI systems for businesses, from small firms to councils, law firms and hotels. Registered in England, company number 06249773. To have the iCode.net team build an auditor like this for your freight spend, write to byron@icode.net.
