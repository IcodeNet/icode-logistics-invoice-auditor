"""Step 8.3: Acme Euro Transport's invoices, which arrive as text, read by a model and held to the same contract.

Step 8.2 reads the carriers that send files. Acme Euro Transport sends each invoice as text, with amounts written the
European way (1.180,00). One model step reads it into structured output, as course 2 teaches, and nothing it returns
is trusted: every line must be on the invoice, the lines must add up to its total, and every line passes the same
contract checks as a line from a file. The model is played by recorded replies in recorded.json, through httpx2's
MockTransport, so no call leaves this computer, and it needs no key and no money. Everything is invented.

Run it with `python -m invoice_auditor.extract`.
"""

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import anthropic
import httpx2
from anthropic.types import ParsedMessage
from pydantic import BaseModel, ConfigDict, ValidationError

from invoice_auditor.common import AMOUNT, Load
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


def grounding_problems(invoice: ExtractedInvoice, text: str) -> list[str]:
    """What the model returned that the invoice's text does not show, one line per problem, in this order:

    - the invoice number is not in the text: "the invoice number <invoice_no> is not on the invoice"
    - for each line whose amount is an amount (AMOUNT), in order: no line of the text holds both its consignment
      reference and its amount as the text writes it (`as_in_text`): "line <line_no>: <consignment_ref> <service>
      <amount> is not on the invoice". A line whose amount is not an amount is left to the contract, which
      quarantines it.
    - when every line's amount and the total are amounts, and the lines' amounts, added exactly, are not the total:
      "the lines add up to <sum>, and the invoice's total is <total>", both written with two decimal places.

    An empty list means every line can be found on the invoice and the lines add up.
    """
    problems: list[str] = []
    rows = text.splitlines()
    if invoice.invoice_no not in text:
        problems.append(f"the invoice number {invoice.invoice_no} is not on the invoice")
    for line in invoice.lines:
        if not AMOUNT.fullmatch(line.amount):
            continue
        written = as_in_text(line.amount)
        if not any(line.consignment_ref in row and written in row.split() for row in rows):
            problems.append(
                f"line {line.line_no}: {line.consignment_ref} {line.service} {line.amount} is not on the invoice"
            )
    amounts = [line.amount for line in invoice.lines]
    if all(AMOUNT.fullmatch(amount) for amount in [*amounts, invoice.total]):
        added = sum((Decimal(amount.replace(",", "")) for amount in amounts), Decimal(0))
        total = Decimal(invoice.total.replace(",", ""))
        if added != total:
            problems.append(f"the lines add up to {added:.2f}, and the invoice's total is {total:.2f}")
    return problems


def extract(client: anthropic.Anthropic, text: str, file: str, contract: Contract) -> Load | ForAPerson:
    """The lines of one text invoice, held to the carrier's contract, or why a person must read it. In this order:

    - a reply that does not fit ExtractedInvoice (`messages.parse` raises Pydantic's ValidationError): "the reply is
      not an invoice"
    - `stop_reason` other than "end_turn": "the reply stopped early: <stop_reason>"
    - no `parsed_output`: "the reply holds no invoice"
    - `grounding_problems`, when there are any: every one of them, and nothing is loaded
    - otherwise, each line as a row in the auditor's field names (invoice_no, invoice_date, line_no and quantity as
      text, consignment_ref, charge from the service by the contract's newest version's `charges`, or the service in
      lower case, amount, the invoice's currency, and an empty note), held to the same contract as a file with
      `check_rows`: file `file`, the contract's carrier, and "<source> v<version>". What the contract refuses is
      quarantined there, exactly as a row of a file would be.
    """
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
        for line in invoice.lines
    ]
    return check_rows(rows, file, contract.carrier, f"{contract.source} v{version.version}")


# Each recorded reply, and what it shows.
REPLIES = ["extracted", "european_amounts", "invented_line", "cut_off", "not_an_invoice"]


if __name__ == "__main__":
    contract = load_contracts().of("acme-euro-invoices")
    text = (HERE / "ET-5512.txt").read_text(encoding="utf-8")
    client, _ = recorded_client(*REPLIES)
    for name in REPLIES:
        result = extract(client, text, "ET-5512.txt", contract)
        if isinstance(result, ForAPerson):
            print(f"{name}: for a person: {'; '.join(result.reasons)}")
        else:
            print(f"{name}: {len(result.lines)} lines loaded, {len(result.quarantined)} quarantined")
