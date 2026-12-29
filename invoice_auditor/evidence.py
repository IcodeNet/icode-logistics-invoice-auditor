"""Step 8.8: the auditor measured against step 8.1's criteria on a golden set, and the handover note.

Steps 8.2 to 8.7 build the auditor. This step says whether it is ready, with evidence. A golden set of invoice lines,
each with an overcharge or none that a person worked out by hand, is run through the auditor; the six numbers of the
brief are measured from those records, from November's report and from every request sent to a model; and the
handover note says whether acme-logistics can take it over, on the evidence alone. The same measurement runs on every
change, so a change that misses an overcharge fails CI, as course 5's quality gate does. Everything
is invented.

Run it with `python -m invoice_auditor.evidence`.
"""

import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx2
from pydantic import BaseModel, ConfigDict

from invoice_auditor.brief import Criteria, load_criteria, sign_off
from invoice_auditor.common import EXAMPLE_KEY, Currency, Event, Line, Money
from invoice_auditor.dispute import Person, draft_dispute, load_people, mentions, model_input
from invoice_auditor.dispute import recorded_client as dispute_client
from invoice_auditor.extract import extract
from invoice_auditor.extract import recorded_client as extract_client
from invoice_auditor.ingest import load_contracts
from invoice_auditor.matching import Joined, Match, Shipment
from invoice_auditor.pricing import Paid, RateCard, Status, audit, load_cards, load_history, november
from invoice_auditor.report import FinanceReport, admit, load_checks, november_loads, report

HERE = Path(__file__).parent / "data"
# The recorded reply that drafts each carrier's dispute, in dispute_replies.json.
DISPUTE_REPLIES = {
    "Acme Haulage": "dispute",
    "Acme Northern Freight": "dispute_northern",
    "Acme Euro Transport": "dispute_euro",
}
# Every golden case is judged after its month is complete, so no line waits for evidence.
JUDGED_AT = datetime.fromisoformat("2026-12-31T00:00:00+00:00")


class Case(BaseModel):
    """One golden case, written by hand."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case: str
    carrier: str
    charge: str
    quantity: int
    billed: str
    currency: Currency
    delivered_on: date
    weight: str
    unit: str
    length_cm: int
    width_cm: int
    height_cm: int
    # Each visit's wait, in minutes, for a detention line.
    waits_minutes: list[int]
    # True for a fee that is not on the carrier's card.
    out_of_contract: bool
    expected_status: Status
    # None for a line with no agreed price, such as a refused one.
    expected_difference_minor: int | None
    why: str


@dataclass(frozen=True)
class Record:
    """One golden case as the auditor judged it, beside what a person expected."""

    case: str
    out_of_contract: bool
    expected_status: Status
    expected_difference_minor: int | None
    found_status: Status
    # None when the auditor gave no difference.
    found_difference_minor: int | None


def load_cases(path: Path = HERE / "golden.json") -> list[Case]:
    """The golden set."""
    return [Case.model_validate(case) for case in json.loads(path.read_text(encoding="utf-8"))["cases"]]


def as_match(case: Case) -> tuple[Match, list[Event]]:
    """A golden case as the line, its shipment and the events of its visits, in the auditor's own shapes."""
    ref, postcode = f"ACM-9{int(case.case[1:]):05d}", "NG7 9ZX"
    weight = Decimal(case.weight) * (1000 if case.unit == "t" else 1)
    line = Line(
        carrier=case.carrier,
        invoice_no=f"GOLD-{case.case}",
        line_no=1,
        invoice_date=case.delivered_on,
        consignment_ref=ref,
        charge=case.charge,
        quantity=case.quantity,
        amount=Money(minor=int(Decimal(case.billed) * 100), currency=case.currency),
        note="",
        file="golden.json",
        row=int(case.case[1:]),
        contract="golden set",
    )
    shipment = Shipment(
        key=ref,
        carrier=case.carrier,
        customer="acme-golden",
        delivered_on=case.delivered_on,
        postcode=postcode,
        actual_kg=math.ceil(weight),
        length_cm=case.length_cm,
        width_cm=case.width_cm,
        height_cm=case.height_cm,
    )
    events = []
    start = datetime(case.delivered_on.year, case.delivered_on.month, case.delivered_on.day, 9, tzinfo=JUDGED_AT.tzinfo)
    for number, minutes in enumerate(case.waits_minutes):
        arrived = start + timedelta(hours=4 * number)
        for kind, moment in (("arrived", arrived), ("departed", arrived + timedelta(minutes=minutes))):
            events.append(
                Event(
                    event_id=f"{case.case}-{number}-{kind}",
                    consignment_ref=ref,
                    kind="arrived" if kind == "arrived" else "departed",
                    postcode=postcode,
                    event_time=moment,
                    received_time=moment,
                )
            )
    return Match(line=line, shipment=shipment), events


def run_golden(cases: list[Case], cards: dict[str, RateCard], history: list[Paid]) -> list[Record]:
    """Each case judged by the auditor's own `audit`, alone, at JUDGED_AT, with `as_match`'s line, shipment and
    events, and recorded beside what the case expects.

    The expected status and difference are the case's, written by a person, never the auditor's: a test set whose
    answers come from the code it tests can only agree with it.
    """
    records = []
    for case in cases:
        match, events = as_match(case)
        [finding] = audit(Joined(matched=[match], unmatched=[]), cards, events, JUDGED_AT, history)
        records.append(
            Record(
                case=case.case,
                out_of_contract=case.out_of_contract,
                expected_status=case.expected_status,
                expected_difference_minor=case.expected_difference_minor,
                found_status=finding.status,
                found_difference_minor=finding.difference.minor if finding.difference else None,
            )
        )
    return records


def strings_in(value: object) -> list[str]:
    """Every string inside a JSON value, and inside any string that is itself JSON, decoded, and every number as its
    digits. It reads the
    values of JSON objects, never their keys: nothing the auditor sends puts a name or a number in a key."""
    if isinstance(value, str):
        try:
            inner = json.loads(value)
        except ValueError:
            return [value]
        return strings_in(inner) if isinstance(inner, (dict, list)) else [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in strings_in(item)]
    if isinstance(value, list):
        return [text for item in value for text in strings_in(item)]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # A number sent as a number, such as 441614960000, is read as its digits.
        return [str(value)]
    return []


def request_texts(requests: list[httpx2.Request]) -> list[str]:
    """What every request sent to a model says, decoded: the system prompt and every message's text, with any JSON
    inside a message read too, so that a name or a number is found as the model would read it, never in its escaped
    form in the request's body."""
    texts: list[str] = []
    for request in requests:
        body = json.loads(request.content)
        texts += strings_in(body.get("system", ""))
        for message in body.get("messages", []):
            texts += strings_in(message.get("content", ""))
    return texts


# Ten digits or more, with at most two spaces, tabs, line breaks, hyphens, full stops or brackets between digits,
# and an optional + before them: every UK phone number, mobile or landline, has ten or eleven digits, however it is
# written. This check does not use step 7.3's PHONE, so it can see a number that PHONE, and so `redact`, misses. A
# date followed by a time, "2026-11-20 09:15", is ten digits too: it can only make the count too high, never too low.
LONG_NUMBER = re.compile(r"\+?\(?[0-9](?:[ \t\r\n\-().]{0,2}[0-9]){9,}")


def share(part: int, whole: int) -> Decimal | None:
    """part / whole as an exact Decimal, or None when there is nothing to divide by."""
    return None if whole == 0 else Decimal(part) / Decimal(whole)


def measure(
    records: list[Record],
    report: FinanceReport | None,
    sent: list[str] | None,
    people: list[Person],
) -> dict[str, Decimal | None]:
    """The six numbers of step 8.1, from the evidence alone. A number with nothing to measure it from is None.

    - overcharges_found: of the cases expected "overcharged", the share found "overcharged".
    - found_to_the_penny: of those found, the share whose difference is exactly the expected one.
    - false_disputes: of the cases expected "agreed", the share found "overcharged".
    - out_of_contract_approved: the out-of-contract cases found "agreed", as a count.
    - unexplained_pence: from `report`, the sections' unexplained pence added up as distances from zero, so that one
      section over and another under do not cancel; None without a report.
    - personal_data_to_model: from `sent`, the texts of every request to a model, the mentions of anyone in the
      register (`mentions`) and every run of ten digits or more (LONG_NUMBER, which does not depend on `redact`),
      added up over the texts; None without them. Its limit: a person who is not in the register cannot be found by
      name, so the register must hold everyone the carriers' notes can name.
    """
    expected_over = [r for r in records if r.expected_status == "overcharged"]
    found = [r for r in expected_over if r.found_status == "overcharged"]
    exact = [r for r in found if r.found_difference_minor == r.expected_difference_minor]
    expected_agreed = [r for r in records if r.expected_status == "agreed"]
    disputed = [r for r in expected_agreed if r.found_status == "overcharged"]
    approved = [r for r in records if r.out_of_contract and r.found_status == "agreed"]
    unexplained = None if report is None else sum(abs(section.unexplained.minor) for section in report.sections)
    personal = None
    if sent is not None:
        personal = 0
        for text in sent:
            personal += mentions(text, [person.name for person in people]) + len(LONG_NUMBER.findall(text))
    return {
        "overcharges_found": share(len(found), len(expected_over)),
        "found_to_the_penny": share(len(exact), len(found)),
        "false_disputes": share(len(disputed), len(expected_agreed)),
        "out_of_contract_approved": Decimal(len(approved)),
        "unexplained_pence": None if unexplained is None else Decimal(unexplained),
        "personal_data_to_model": None if personal is None else Decimal(personal),
    }


def handover_note(criteria: Criteria, measured: dict[str, Decimal | None], records: list[Record]) -> list[str]:
    """The note acme-logistics reads before it takes the auditor over, line by line:

    1. Every line of step 8.1's `sign_off`, except that any golden record whose found status or difference is not the
       expected one makes the first line "Not ready to hand over", whatever the six numbers say: a case the auditor
       judges wrong is never ready, even one that no number counts, such as an undercharge or a refused line.
    2. "Measured on <n> golden lines, <k> with a hidden overcharge, on November 2026's report, and on every request
       sent to a model."
    3. For each record whose found status or difference is not the expected one, in order: "<case>: expected
       <expected status> by <expected> pence, found <found status> by <found> pence", with "no" for no difference,
       on either side.
    4. "Not shown here: how the auditor runs on acme-logistics' own computers (course 7), and lines unlike any in the
       golden set."
    """
    lines = sign_off(criteria, measured)
    wrong = [
        r
        for r in records
        if (r.found_status, r.found_difference_minor) != (r.expected_status, r.expected_difference_minor)
    ]
    if wrong and lines[0] == "Ready to hand over":
        lines = ["Not ready to hand over"]
    overcharged = sum(record.expected_status == "overcharged" for record in records)
    lines.append(
        f"Measured on {len(records)} golden lines, {overcharged} with a hidden overcharge, on November 2026's report,"
        " and on every request sent to a model."
    )
    for record in wrong:
        found = "no" if record.found_difference_minor is None else str(record.found_difference_minor)
        expected = "no" if record.expected_difference_minor is None else str(record.expected_difference_minor)
        lines.append(
            f"{record.case}: expected {record.expected_status} by {expected} pence,"
            f" found {record.found_status} by {found} pence"
        )
    lines.append(
        "Not shown here: how the auditor runs on acme-logistics' own computers (course 7), and lines unlike any in the"
        " golden set."
    )
    return lines


def evidence() -> tuple[list[Record], dict[str, Decimal | None]]:
    """The whole evidence pack for November: the golden set, the report on 24 November, and every request that
    steps 8.3 and 8.7 send to a model, played by their recorded replies: the text invoice's reading, and a dispute
    for every carrier with an overcharge."""
    people = load_people()
    records = run_golden(load_cases(), load_cards(), load_history())
    findings = november(datetime.fromisoformat("2026-11-24T09:00:00+00:00"))
    loads, checks = november_loads(), load_checks()
    monthly = report(findings, loads, [admit(load, checks) for load in loads])
    reader, read_requests = extract_client("extracted")
    text = (HERE / "ET-5512.txt").read_text(encoding="utf-8")
    names = [person.name for person in people]
    extract(reader, text, "ET-5512.txt", load_contracts().of("acme-euro-invoices"), names, EXAMPLE_KEY)
    requests = list(read_requests)
    for carrier in sorted({f.line.carrier for f in findings if f.status == "overcharged"}):
        drafter, draft_requests = dispute_client(DISPUTE_REPLIES[carrier])
        draft_dispute(drafter, model_input(findings, carrier, people, EXAMPLE_KEY), people)
        requests += draft_requests
    return records, measure(records, monthly, request_texts(requests), people)


def main() -> int:
    """Print the six numbers and the handover note, and return 0 when the auditor is ready to hand over, 1 when not:
    CI runs it, so a change that misses the bar fails the run."""
    records, measured = evidence()
    for name, value in measured.items():
        print(f"{name}: {value}")
    print()
    note = handover_note(load_criteria(), measured, records)
    print("\n".join(note))
    return 0 if note[0] == "Ready to hand over" else 1


if __name__ == "__main__":
    raise SystemExit(main())
