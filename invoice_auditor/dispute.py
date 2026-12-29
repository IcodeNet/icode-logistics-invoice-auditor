"""Step 8.7: a dispute email drafted by a model from the findings, with personal data kept out, sent only after a
person approves it.

Step 8.6 gives finance a report it can act on. Acting on it means writing to each carrier: these lines, these amounts,
and why. A model drafts the email from the findings, so each one reads well and explains its evidence. The notes on
some lines name the driver who waited and give a mobile number; the model needs neither, so each name becomes a keyed
pseudonym and each number is removed before anything is sent to it, as step 7.3 keeps personal data out of the model.
The draft is checked, and it goes to the carrier only after a named person approves exactly that text. The model is
played by recorded replies. Everything is invented.

Run it with `python -m invoice_auditor.dispute`.
"""

import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anthropic
import httpx2
from pydantic import BaseModel, ConfigDict

from invoice_auditor.common import Money
from invoice_auditor.pricing import Finding

HERE = Path(__file__).parent / "data"
RECORDED = HERE / "dispute_replies.json"
MODEL = "claude-haiku-5-5"
MAX_TOKENS = 1500
SYSTEM = (
    "You write a short, polite dispute email from acme-logistics' accounts payable team to a carrier. Name every line"
    " you are given by its invoice and line number, with what was billed, what was agreed and the difference, and say"
    " why in a few words from its evidence. Ask for a credit note for the total. Name no person."
)
# Step 7.3's PHONE, PHONE_PLACEHOLDER, pseudonym and redact, byte for byte (a repository test checks it): every UK
# mobile number, with +44, (0), spaces, hyphens or brackets.
PHONE = re.compile(
    r"(?<![0-9+])(?:\+44[ \t-]*(?:\(0\)[ \t-]*)?7|\(07|07)[0-9]{3}\)?[ \t-]*[0-9]{3}[ \t-]*[0-9]{3}(?![0-9])"
)
PHONE_PLACEHOLDER = "[phone]"
# The key for pseudonyms in this step's examples and tests. In production the key comes from the customer's secret
# store (course 7) and never from a file, because anyone with the key can test a name against a pseudonym.
EXAMPLE_KEY = b"example-key-for-tests-only"
# Where a deployment keeps its pseudonym key: in the environment, put there from the secret store, never in a file here.
KEY_VARIABLE = "AUDITOR_PSEUDONYM_KEY"


class Person(BaseModel):
    """Someone the carriers' notes can name: a driver or a recipient."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    role: str


@dataclass(frozen=True)
class Draft:
    """A dispute email as the model drafted it, and what is wrong with it."""

    carrier: str
    text: str
    problems: list[str]

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Approval:
    """A person's approval of one draft, by the hash of its exact text."""

    by: str
    sha256: str


@dataclass(frozen=True)
class Sent:
    """An email that went to a carrier, and who approved it."""

    carrier: str
    text: str
    approved_by: str


def load_people(path: Path = HERE / "people.json") -> list[Person]:
    """The register of people the notes can name."""
    return [Person.model_validate(person) for person in json.loads(path.read_text(encoding="utf-8"))["people"]]


def pseudonym(name: str, key: bytes) -> str:
    """The pseudonym of the person called `name`: "person-" and the first 12 hexadecimal characters of the
    HMAC-SHA256 of the name under `key`. The name is compared without its case and with its spaces normalised, so
    "Aisha  Patel" and "AISHA PATEL" are one person. A name of only spaces raises ValueError: "no name to make a
    pseudonym of"."""
    normalised = " ".join(name.split()).casefold()
    if not normalised:
        raise ValueError("no name to make a pseudonym of")
    return "person-" + hmac.new(key, normalised.encode("utf-8"), hashlib.sha256).hexdigest()[:12]


def redact(text: str, people: list[str], key: bytes) -> str:
    """`text` with every UK mobile number (as `PHONE` matches it) replaced by "[phone]", and every mention of each
    of `people` (their full name, or any one word of it, as a whole word, in any case and with any spaces between
    the words) replaced by "[<their pseudonym>]". Empty names in `people` are skipped.

    Every full name is matched before any single word, so "Tom Smith signed" is Tom Smith even when Tom Reed comes
    first in `people`; a word on its own that two people share ("Tom") goes to the first of them. The text is read
    once, from left to right, phone numbers and names together, so a placeholder already written is never changed
    again.
    """
    named = [(person.split(), f"[{pseudonym(person, key)}]") for person in people if person.split()]
    patterns = [(PHONE.pattern, PHONE_PLACEHOLDER)]
    for words, placeholder in named:
        full = r"\s+".join(re.escape(word) for word in words)
        patterns.append((rf"\b{full}\b", placeholder))
    patterns += [(rf"\b{re.escape(word)}\b", placeholder) for words, placeholder in named for word in words]
    either = re.compile("|".join(f"({pattern})" for pattern, _ in patterns), re.IGNORECASE)
    return either.sub(lambda match: patterns[(match.lastindex or 1) - 1][1], text)


def mentions(text: str, people: list[str]) -> int:
    """How many times `text` mentions anyone in `people`: a full name, or any one word of it, as a whole word and in
    any case, as `redact` finds them, each mention counted once."""
    full = [r"\s+".join(re.escape(word) for word in person.split()) for person in people if person.split()]
    words = [re.escape(word) for person in people for word in person.split()]
    if not full:
        return 0
    found = re.findall(rf"\b(?:{'|'.join(full + words)})\b", text, flags=re.IGNORECASE)
    return len(found)


def key_from_environment() -> bytes:
    """The pseudonym key from AUDITOR_PSEUDONYM_KEY. A key that is missing, or shorter than 32 bytes, raises
    RuntimeError, so that a deployment never makes pseudonyms with a guessable key."""
    value = os.environ.get(KEY_VARIABLE, "")
    if not value:
        raise RuntimeError(f"{KEY_VARIABLE} is not set: put the pseudonym key there from the secret store")
    key = value.encode("utf-8")
    if len(key) < 32:
        raise RuntimeError(f"{KEY_VARIABLE} is shorter than 32 bytes, which is too easy to guess")
    return key


def recorded_client(*names: str) -> tuple[anthropic.Anthropic, list[httpx2.Request]]:
    """An Anthropic client that sends nothing over the network, as in step 8.3."""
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


def model_input(findings: list[Finding], carrier: str, people: list[Person], key: bytes) -> dict[str, Any]:
    """What the model is sent to draft one carrier's dispute: only what it needs, with no person in it.

    {"carrier": <carrier>, "lines": [...], "total": <the differences added up>}, where each line is one overcharged
    finding of that carrier, in the order of `findings`: "invoice_no", "line_no", "consignment_ref", "charge",
    "billed", "agreed", "difference" (each written as Money prints it, such as "£30.00"), "evidence" (the finding's
    list), and "note", the line's note; the invoice number, the charge, every step of the evidence and the note each
    after `redact` with the names of everyone in `people`, because a carrier's text can name a person, or give a UK
    mobile number, in any field it writes. Nothing else: no file, row
    or customer. A carrier with nothing overcharged raises ValueError: "<carrier> has nothing to dispute". The
    lines are all in one currency, the card's.
    """
    lines = [f for f in findings if f.line.carrier == carrier and f.status == "overcharged"]
    if not lines:
        raise ValueError(f"{carrier} has nothing to dispute")
    total = Money(minor=sum(f.difference.minor for f in lines if f.difference), currency=lines[0].billed.currency)
    names = [person.name for person in people]
    return {
        "carrier": carrier,
        "lines": [
            {
                "invoice_no": redact(f.line.invoice_no, names, key),
                "line_no": f.line.line_no,
                "consignment_ref": f.line.consignment_ref,
                "charge": redact(f.line.charge, names, key),
                "billed": str(f.billed),
                "agreed": str(f.agreed),
                "difference": str(f.difference),
                "evidence": [redact(step, names, key) for step in f.evidence],
                "note": redact(f.line.note, names, key),
            }
            for f in lines
        ],
        "total": str(total),
    }


def draft_problems(text: str, sent: dict[str, Any], people: list[Person]) -> list[str]:
    """What stops a draft from being approved, one line per problem, in this order:

    - any mention of a person in the register, as `mentions` finds them: "the draft names a person in the register",
      once, and never the name itself, because this message is shown and logged;
    - a UK mobile number (PHONE): "the draft holds a UK mobile number";
    - for each line of `sent`, in order, no line of the text holding both "<invoice_no> line <line_no>" and its
      difference, each as whole words, so that "INV-8102 line 1" is not found in "INV-8102 line 10": "the draft
      does not give <invoice_no> line <line_no> with its difference, <difference>";
    - the total is not in the text, as a whole word, so "£30.00" is not found in "£130.00": "the draft does not ask
      for the total, <total>".
    """
    problems: list[str] = []
    if mentions(text, [person.name for person in people]):
        problems.append("the draft names a person in the register")
    if PHONE.search(text):
        problems.append("the draft holds a UK mobile number")
    rows = text.splitlines()
    for line in sent["lines"]:
        label = f"{line['invoice_no']} line {line['line_no']}"
        # Whole words only: "INV-8102 line 1" is not in "INV-8102 line 10".
        found_label = re.compile(rf"(?<![\w-]){re.escape(label)}(?!\w)")
        found_difference = re.compile(rf"(?<![\w.,]){re.escape(line['difference'])}(?![\w])")
        if not any(found_label.search(row) and found_difference.search(row) for row in rows):
            problems.append(f"the draft does not give {label} with its difference, {line['difference']}")
    if not re.search(rf"(?<![\w.,]){re.escape(sent['total'])}(?!\w)", text):
        problems.append(f"the draft does not ask for the total, {sent['total']}")
    return problems


def draft_dispute(client: anthropic.Anthropic, sent: dict[str, Any], people: list[Person]) -> Draft:
    """One call to the model with `sent` as JSON, and the draft it returns, with its problems."""
    message = client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=SYSTEM,
        messages=[{"role": "user", "content": json.dumps(sent, ensure_ascii=False, indent=2)}],
    )
    text = "".join(block.text for block in message.content if block.type == "text")
    problems = draft_problems(text, sent, people)
    if message.stop_reason != "end_turn":
        problems = [f"the reply stopped early: {message.stop_reason}", *problems]
    return Draft(carrier=sent["carrier"], text=text, problems=problems)


def send(draft: Draft, approval: Approval | None, outbox: list[Sent]) -> Sent:
    """Send `draft` to its carrier, by adding it to `outbox`, only when a person has approved exactly this text.

    Refuse with ValueError, and send nothing, in this order: a draft with problems, "not sent: <its first problem>";
    no approval, or one whose `by` is empty or only spaces, "not sent: nobody has approved it"; an approval whose
    `sha256` is not the draft's, "not sent: the approval is for another text". Otherwise add the Sent to `outbox`, with
    the approver's name, and return it.
    """
    if draft.problems:
        raise ValueError(f"not sent: {draft.problems[0]}")
    if approval is None or not approval.by.strip():
        raise ValueError("not sent: nobody has approved it")
    if approval.sha256 != draft.sha256:
        raise ValueError("not sent: the approval is for another text")
    sent = Sent(carrier=draft.carrier, text=draft.text, approved_by=approval.by)
    outbox.append(sent)
    return sent


if __name__ == "__main__":
    from datetime import datetime

    from invoice_auditor.pricing import november

    findings = november(datetime.fromisoformat("2026-11-24T09:00:00+00:00"))
    people = load_people()
    try:
        key = key_from_environment()
    except RuntimeError as missing:
        print(f"{missing}. This run uses the example key, which is for the demo and the tests only.")
        key = EXAMPLE_KEY
    sent = model_input(findings, "Acme Haulage", people, key)
    print("Sent to the model for line 5:", sent["lines"][2]["note"])
    outbox: list[Sent] = []
    for name in ("names_driver", "dispute"):
        client, _ = recorded_client(name)
        draft = draft_dispute(client, sent, people)
        print(f"{name}: problems {draft.problems or 'none'}")
        try:
            send(draft, None, outbox)
        except ValueError as refused:
            print(f"    {refused}")
    approval = Approval(by="Accounts payable lead, acme-logistics", sha256=draft.sha256)
    print(f"Approved and sent: {send(draft, approval, outbox).approved_by}")
    print(draft.text)
