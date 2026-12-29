"""What every step of the auditor shares: exact money, consignment references, UK months, and the shapes of a landed
invoice line, a quarantined row and a delivery event.

Each part was written in an earlier module of the course, and is named where it comes from. Every company, line and
event is invented.
"""

import hashlib
import hmac
import json
import re
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict

Currency = Literal["GBP", "EUR"]
Rounding = Literal["half up", "half even"]
UK = ZoneInfo("Europe/London")
# An amount as a carrier writes it, as in step 2.1: an optional minus, digits with commas between thousands or none,
# and up to two decimal places.
AMOUNT = re.compile(r"-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?")
# As in step 3.2: separators removed, then ACM and six digits, or six digits alone.
SEPARATORS = re.compile(r"[\s\-/.]")
REFERENCE = re.compile(r"(?:ACM)?([0-9]{6})")


class Money(BaseModel):
    """Whole pence (or cents) and the currency, as in step 2.1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    minor: int
    currency: Currency

    def __str__(self) -> str:
        sign = "-" if self.minor < 0 else ""
        amount = abs(self.minor)
        symbol = {"GBP": "£", "EUR": "€"}[self.currency]
        return f"{sign}{symbol}{amount // 100:,}.{amount % 100:02d}"


def to_money(amount: str, currency: Currency) -> Money:
    """An amount written as text, read exactly as whole pence or cents, as step 2.1 reads it. Text that is not an
    amount with at most two decimal places raises ValueError."""
    if not AMOUNT.fullmatch(amount):
        raise ValueError(f"{amount!r} is not an amount with at most two decimal places")
    return Money(minor=int(Decimal(amount.replace(",", "")) * 100), currency=currency)


def round_minor(exact: Decimal, rule: Rounding) -> int:
    """Exact pence rounded to whole pence by a card's rule, as in step 2.1: half up takes 0.5 away from zero, half
    even to the nearest even penny."""
    return int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP if rule == "half up" else ROUND_HALF_EVEN))


def normalise_ref(written: str) -> str | None:
    """A consignment reference as acme-logistics writes it, `ACM-` and six digits, or None, as in step 3.2. A letter O
    where a zero belongs, or a digit too many or too few, gives None: guessing would turn a mistake into a key."""
    match = REFERENCE.fullmatch(SEPARATORS.sub("", written.upper()))
    return f"ACM-{match.group(1)}" if match else None


# Step 7.3's PHONE, PHONE_PLACEHOLDER, pseudonym and redact, byte for byte (a repository test checks it): every UK
# mobile number, with +44, (0), spaces, hyphens, brackets or a line break, and every known name, replaced before a
# model sees them.
PHONE = re.compile(
    r"(?<![0-9+])(?:\+44[ \t\r\n-]*(?:\(0\)[ \t\r\n-]*)?7|\(07|07)"
    r"[0-9]{3}\)?[ \t\r\n-]*[0-9]{3}[ \t\r\n-]*[0-9]{3}(?![0-9])"
)
PHONE_PLACEHOLDER = "[phone]"
# The key for pseudonyms in the examples and tests. In production the key comes from the customer's secret store
# (course 7) and never from a file, because anyone with the key can test a name against a pseudonym.
EXAMPLE_KEY = b"example-key-for-tests-only"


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


def register_names(path: Path) -> list[str]:
    """The names in the register of people the carriers' text can name (people.json), as `redact` takes them."""
    return [str(person["name"]) for person in json.loads(path.read_text(encoding="utf-8"))["people"]]


def period(moment: datetime) -> str:
    """The UK month a moment falls in, "YYYY-MM", as in step 5.2."""
    if moment.utcoffset() is None:
        raise ValueError(f"{moment.isoformat()} has no offset from UTC, so it is not a moment")
    return moment.astimezone(UK).strftime("%Y-%m")


def bounds(month: str) -> tuple[datetime, datetime]:
    """The UTC start of a UK month and the UTC start of the next, as in step 5.2."""
    start = date.fromisoformat(f"{month}-01")
    after = date(start.year + start.month // 12, start.month % 12 + 1, 1)
    return (
        datetime(start.year, start.month, 1, tzinfo=UK).astimezone(UTC),
        datetime(after.year, after.month, 1, tzinfo=UK).astimezone(UTC),
    )


class Line(BaseModel):
    """One invoice line as the auditor holds it, whatever the carrier's layout, with its lineage (step 6.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    carrier: str
    invoice_no: str
    line_no: int
    invoice_date: date
    # As the carrier wrote it. Step 8.4 adds the normalised key beside it.
    consignment_ref: str
    # "delivery", "fuel surcharge", "detention", or the name of an extra fee, such as "tail lift".
    charge: str
    # Hours for detention, and 1 for a delivery and its fuel surcharge.
    quantity: int
    amount: Money
    # A note the carrier wrote, which can name a driver. Never sent to a model (step 8.7).
    note: str
    # Lineage: the landed file, the row in it (1 for the first row after the header), and the contract version.
    file: str
    row: int
    contract: str


class Quarantined(BaseModel):
    """A row the contract refuses, with the reason, as in step 1.3. A quarantined row is kept, never dropped."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str
    row: int
    column: str
    value: str
    rule: str


class Load(BaseModel):
    """One file read against its contract: what was read, accepted and quarantined. The counts always add up."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str
    contract: str
    read: int
    lines: list[Line]
    quarantined: list[Quarantined]


class Event(BaseModel):
    """One delivery event from the transport team's stream, as in Module 5."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str
    consignment_ref: str
    kind: Literal["arrived", "departed", "signed"]
    postcode: str
    event_time: AwareDatetime
    received_time: AwareDatetime
