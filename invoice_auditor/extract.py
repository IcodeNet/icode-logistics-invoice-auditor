"""Step 8.3: Acme Euro Transport's invoices, which arrive as text, read by a model and held to the same contract.

Step 8.2 reads the carriers that send files. Acme Euro Transport sends each invoice as text, with amounts written the
European way (1.180,00). One model step reads it into structured output, as course 2 teaches, and nothing it returns
is trusted: every line must be on the invoice, the lines must add up to its total, and every line passes the same
contract checks as a line from a file. The model is played by recorded replies in recorded.json, through httpx2's
MockTransport, so no call leaves this computer, and it needs no key and no money. Everything is invented.

Run it with `python -m invoice_auditor.extract`.
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import anthropic
import httpx2
from anthropic.types import ParsedMessage
from pydantic import BaseModel, ConfigDict, ValidationError

from invoice_auditor.common import AMOUNT, EXAMPLE_KEY, Load, redact, register_names
from invoice_auditor.ingest import Contract, check_rows, load_contracts

HERE = Path(__file__).parent / "data"
RECORDED = HERE / "recorded.json"
# The model named in each request. The recorded replies answer whatever the request names.
MODEL = "claude-haiku-5-5"
# An invoice of a few dozen lines is well under this; the limit stops a runaway reply.
MAX_TOKENS = 2000
SYSTEM = (
    "You copy the lines of a carrier's invoice into the schema, exactly as the invoice gives them. Write each amount"
    " with a full stop before the two decimal places and nothing between the thousands, as 1180.00. Leave out"
    " nothing, and add nothing that is not on the invoice."
)


class ExtractedLine(BaseModel):
    """One line of a text invoice, as the model reads it."""

    # As course 2 step 2.1: every field required, nothing extra, nothing converted on the way in.
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    line_no: int
    consignment_ref: str
    service: str
    quantity: int
    amount: str


class ExtractedInvoice(BaseModel):
    """A carrier's text invoice, as the model reads it."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    invoice_no: str
    invoice_date: str
    currency: str
    lines: list[ExtractedLine]
    total: str


@dataclass(frozen=True)
class ForAPerson:
    """A text invoice that a person must read, and why. Nothing from it is loaded."""

    reasons: list[str]


def recorded_client(*names: str) -> tuple[anthropic.Anthropic, list[httpx2.Request]]:
    """An Anthropic client that sends nothing over the network, as in course 2.

    Each request gets the next of the named replies from recorded.json. It returns the client and the requests it
    has made, so a test can read what would have left acme-logistics.
    """
    recorded = json.loads(RECORDED.read_text(encoding="utf-8"))
    replies = [recorded[name] for name in names]
    sent: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        reply = replies[min(len(sent), len(replies)) - 1]
        return httpx2.Response(reply["status"], headers=reply.get("headers", {}), json=reply["body"])

    client = anthropic.Anthropic(
        api_key="test-key-not-real",
        http_client=httpx2.Client(transport=httpx2.MockTransport(answer)),
        max_retries=0,
    )
    return client, sent


def as_in_text(amount: str) -> str:
    """An amount the way Acme Euro Transport writes it: 1180.00 as 1.180,00, and 94.40 as 94,40."""
    whole = f"{Decimal(amount.replace(',', '')):,.2f}"
    return whole.replace(",", " ").replace(".", ",").replace(" ", ".")


def ask_for_invoice(client: anthropic.Anthropic, text: str) -> ParsedMessage[ExtractedInvoice]:
    """One call to `messages.parse` for one text invoice, with ExtractedInvoice as the `output_format`.

    It sends MODEL, MAX_TOKENS, SYSTEM and one user turn holding exactly the invoice's text.
    """
    return client.messages.parse(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=SYSTEM,
        messages=[{"role": "user", "content": text}],
        output_format=ExtractedInvoice,
    )


# An amount the way Acme Euro Transport writes it: digits with full stops between thousands, a comma, two decimals.
TEXT_AMOUNT = re.compile(r"-?[0-9]{1,3}(?:\.[0-9]{3})*,[0-9]{2}")


def from_text(written: str) -> Decimal | None:
    """An amount the way Acme Euro Transport writes it, 1.180,00, read exactly, or None for anything else, so that
    no word such as "sNaN" is ever read as a number."""
    if not TEXT_AMOUNT.fullmatch(written):
        return None
    amount = Decimal(written.replace(".", "").replace(",", "."))
    return amount if amount.is_finite() else None


def printed_total(text: str) -> Decimal | None:
    """The total the invoice prints: the last word of the one row that starts with "Total" after the table (after
    the column headings), read with `from_text`. None when there is no such row, when there is more than one, so
    that a total is never guessed, or when its last word is not an amount. A row that starts with "Total" above the
    table, such as "Total packages", is never the invoice's total."""
    rows = text.splitlines()
    headings = next((place for place, row in enumerate(rows) if row.split()[:1] == ["Consignment"]), None)
    if headings is None:
        return None
    totals = [row for row in rows[headings + 1 :] if row.split()[:1] == ["Total"]]
    if len(totals) != 1:
        return None
    return from_text(totals[0].split()[-1])


def header_value(text: str, label: str) -> str | None:
    """The word after `label` on the invoice's header, the rows above its column headings (the row that starts with
    "Consignment"), or None: so a date or a code that appears further down, in the table or a note, is never read as
    the header's."""
    for row in text.splitlines():
        if row.split()[:1] == ["Consignment"]:
            return None
        words = row.split()
        size = len(label.split())
        for place in range(len(words) - size):
            if " ".join(words[place : place + size]) == label:
                return words[place + size]
    return None


def printed_currency(text: str) -> str | None:
    """The currency the invoice's column headings name, "EUR" in "Amount (EUR)", read from the headings' row (the one
    that starts with "Consignment") only, or None."""
    for row in text.splitlines():
        if row.split()[:1] == ["Consignment"]:
            found = re.search(r"Amount \(([A-Z]{3})\)", row)
            return found.group(1) if found else None
    return None


def table_rows(text: str) -> list[str]:
    """The rows of the invoice's table, in order: the non-blank rows after the column headings (the row that starts
    with "Consignment") and before the first row that starts with "Total"."""
    found: list[str] = []
    started = False
    for row in text.splitlines():
        words = row.split()
        if words[:1] == ["Consignment"]:
            started = True
        elif started and words[:1] == ["Total"]:
            break
        elif started and words:
            found.append(row)
    return found


def grounding_problems(invoice: ExtractedInvoice, text: str) -> list[str]:
    """What the model returned that the invoice's text does not show, one line per problem, in this order:

    - the invoice number is not the one on the header (`header_value` after "Invoice"): "the invoice number
      <invoice_no> is not on the invoice"
    - the invoice date is not the one on the header (`header_value` after "Invoice date:"): "the invoice date
      <invoice_date> is not on the invoice"
    - the currency is not the one the column headings name (`printed_currency`): "the currency <currency> is not the
      invoice's"

    Each is compared with the value read from its own place on the invoice, never searched for anywhere in the
    text, where a delivery date or a code in a note could match it.
    - for each line whose amount is an amount (AMOUNT), in order: no row of the table (`table_rows`) is exactly that
      line, its consignment reference, its service, its quantity and its amount as the text writes it (`as_in_text`),
      in that order with only spaces between them, the whole row: "line <line_no>: <consignment_ref> <service>,
      <quantity> for <amount>, is not a row of the invoice". The text prints no line numbers, so a line's number is
      its place in the table: a line that is a row, but another one, is "line <line_no>: <consignment_ref>
      <service> is row <place> of the invoice". A line whose amount is not an amount is left to the contract.
    - every line's number is a place in the table, whatever its amount: for each line outside 1 to the number of
      rows, in order, "line <line_no> is not a place in the table, which has <n> rows";
    - every row of the table is in the reply exactly once, whatever its amount, so that no row is left out, not even
      two whose amounts cancel: for each row, in order, "row <place> of the invoice is not in the reply", or "row
      <place> of the invoice is in the reply <n> times";
    - the total the text prints (`printed_total`), found from the text and never from the reply: when there is none,
      or more than one, "the invoice prints no single total"; otherwise, when the reply's total is an amount and
      not that total, "the reply's total <total> is not the invoice's total <printed>", and when every line's
      amount is an amount and they do not add up to it, "the lines add up to <sum>, and the invoice's total is
      <printed>". Totals and sums are written with two decimal places.

    An empty list means every line is a row of the invoice, and the lines add up to the total it prints.
    """
    problems: list[str] = []
    rows = table_rows(text)
    if invoice.invoice_no != header_value(text, "Invoice"):
        problems.append(f"the invoice number {invoice.invoice_no} is not on the invoice")
    if invoice.invoice_date != header_value(text, "Invoice date:"):
        problems.append(f"the invoice date {invoice.invoice_date} is not on the invoice")
    if invoice.currency != printed_currency(text):
        problems.append(f"the currency {invoice.currency} is not the invoice's")
    for line in invoice.lines:
        if not AMOUNT.fullmatch(line.amount):
            continue
        service = r"\s+".join(re.escape(word) for word in line.service.split())
        exact = re.compile(
            rf"\s*{re.escape(line.consignment_ref)}\s+{service}\s+{line.quantity}\s+{re.escape(as_in_text(line.amount))}\s*"
        )
        places = [place for place, row in enumerate(rows, start=1) if exact.fullmatch(row)]
        if not places:
            problems.append(
                f"line {line.line_no}: {line.consignment_ref} {line.service}, {line.quantity} for {line.amount},"
                " is not a row of the invoice"
            )
        elif line.line_no not in places:
            problems.append(
                f"line {line.line_no}: {line.consignment_ref} {line.service} is row {places[0]} of the invoice"
            )
    counts = {place: 0 for place in range(1, len(rows) + 1)}
    for line in invoice.lines:
        if line.line_no in counts:
            counts[line.line_no] += 1
        else:
            # Whatever its amount: a number outside the table would sort before or after the real rows and shift
            # every row's lineage.
            problems.append(f"line {line.line_no} is not a place in the table, which has {len(rows)} rows")
    for place, count in counts.items():
        if count == 0:
            problems.append(f"row {place} of the invoice is not in the reply")
        elif count > 1:
            problems.append(f"row {place} of the invoice is in the reply {count} times")
    printed = printed_total(text)
    if printed is None:
        problems.append("the invoice prints no single total")
        return problems
    if AMOUNT.fullmatch(invoice.total) and Decimal(invoice.total.replace(",", "")) != printed:
        total = Decimal(invoice.total.replace(",", ""))
        problems.append(f"the reply's total {total:.2f} is not the invoice's total {printed:.2f}")
    amounts = [line.amount for line in invoice.lines]
    if all(AMOUNT.fullmatch(amount) for amount in amounts):
        added = sum((Decimal(amount.replace(",", "")) for amount in amounts), Decimal(0))
        if added != printed:
            problems.append(f"the lines add up to {added:.2f}, and the invoice's total is {printed:.2f}")
    return problems


def extract(
    client: anthropic.Anthropic, text: str, file: str, contract: Contract, people: list[str], key: bytes
) -> Load | ForAPerson:
    """The lines of one text invoice, held to the carrier's contract, or why a person must read it.

    The model never sees the text as the carrier wrote it: step 7.3's `redact` replaces every name in `people` and
    every UK mobile number first, and the reply is grounded against that same redacted text. Then, in this order:

    - a reply that does not fit ExtractedInvoice (`messages.parse` raises Pydantic's ValidationError): "the reply is
      not an invoice"
    - `stop_reason` other than "end_turn": "the reply stopped early: <stop_reason>"
    - no `parsed_output`: "the reply holds no invoice"
    - `grounding_problems`, when there are any: every one of them, and nothing is loaded
    - otherwise, each line as a row in the auditor's field names (invoice_no, invoice_date, line_no and quantity as
      text, consignment_ref, charge from the service by the contract's newest version's `charges`, or the service in
      lower case, amount, the invoice's currency, and an empty note), held to the same contract as a file with
      `check_rows`: file `file`, the contract's carrier, and "<source> v<version>". What the contract refuses is
      quarantined there, exactly as a row of a file would be. The rows are built in the order of the lines' numbers,
      each its place in the table, so a row's lineage is its own row of the invoice whatever order the reply gives.
    """
    text = redact(text, people, key)
    try:
        message = ask_for_invoice(client, text)
    except ValidationError:
        return ForAPerson(["the reply is not an invoice"])
    if message.stop_reason != "end_turn":
        return ForAPerson([f"the reply stopped early: {message.stop_reason}"])
    invoice = message.parsed_output
    if invoice is None:
        return ForAPerson(["the reply holds no invoice"])
    problems = grounding_problems(invoice, text)
    if problems:
        return ForAPerson(problems)
    version = max(contract.versions, key=lambda candidate: candidate.agreed_from)
    rows = [
        {
            "invoice_no": invoice.invoice_no,
            "invoice_date": invoice.invoice_date,
            "line_no": str(line.line_no),
            "consignment_ref": line.consignment_ref,
            "charge": version.charges.get(line.service, line.service.strip().lower()),
            "quantity": str(line.quantity),
            "amount": line.amount,
            "currency": invoice.currency,
            "note": "",
        }
        for line in sorted(invoice.lines, key=lambda line: line.line_no)
    ]
    return check_rows(rows, file, contract.carrier, f"{contract.source} v{version.version}")


# Each recorded reply, and what it shows.
REPLIES = ["extracted", "european_amounts", "invented_line", "cut_off", "not_an_invoice"]


if __name__ == "__main__":
    contract = load_contracts().of("acme-euro-invoices")
    text = (HERE / "ET-5512.txt").read_text(encoding="utf-8")
    client, _ = recorded_client(*REPLIES)
    for name in REPLIES:
        result = extract(client, text, "ET-5512.txt", contract, register_names(HERE / "people.json"), EXAMPLE_KEY)
        if isinstance(result, ForAPerson):
            print(f"{name}: for a person: {'; '.join(result.reasons)}")
        else:
            print(f"{name}: {len(result.lines)} lines loaded, {len(result.quarantined)} quarantined")
