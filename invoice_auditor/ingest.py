"""Step 8.2: three carriers' invoice files and the delivery event stream, landed once and read against their contracts.

Step 8.1 agreed what the auditor must show. Its first job is to read what arrives: Acme Haulage's and Acme Northern
Freight's invoice files, each in its own layout, and the transport team's stream of delivery events. Each file lands
once by the hash of its bytes (step 1.1), is read by the contract version in force when it landed (steps 1.3 and 1.4),
and every row the contract refuses is quarantined with its reason. The events are stored before their offset is
committed, so a crash repeats events and never loses one (step 5.1). Everything is invented.

Run it with `python -m invoice_auditor.ingest`.
"""

import csv
import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from invoice_auditor.common import AMOUNT, Currency, Event, Line, Load, Quarantined, to_money

HERE = Path(__file__).parent / "data"
Row = dict[str, str]
# The auditor's own names for an invoice line's fields. Every carrier's columns map to these; `note` is optional.
FIELDS = ("invoice_no", "invoice_date", "line_no", "consignment_ref", "charge", "quantity", "amount", "currency")
CURRENCIES = ("GBP", "EUR")


class Version(BaseModel):
    """One version of a carrier's layout, agreed with its owner from a moment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    agreed_from: AwareDatetime
    # Each column of the carrier's file, and the auditor's field it holds.
    columns: dict[str, str]
    # The carrier's name for a charge, and the auditor's. A charge not listed keeps its own name, in lower case.
    charges: dict[str, str]


class Contract(BaseModel):
    """A carrier's invoice contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    carrier: str
    owner: str
    kind: Literal["csv", "text"]
    versions: list[Version]


class EventsContract(BaseModel):
    """The delivery events' contract, as in Module 5."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    owner: str
    lateness_hours: int


class Contracts(BaseModel):
    """Every source's contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    about: str = ""
    invoices: list[Contract]
    events: EventsContract

    def of(self, source: str) -> Contract:
        return next(contract for contract in self.invoices if contract.source == source)


def load_contracts(path: Path = HERE / "contracts.json") -> Contracts:
    """The contracts in `contracts.json`."""
    data = json.loads(path.read_text(encoding="utf-8"))
    data["about"] = data.pop("_about", "")
    return Contracts.model_validate(data)


class Entry(BaseModel):
    """One file in the landing manifest, as in step 1.1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    sha256: str
    size: int
    source: str
    landed_at: AwareDatetime
    # 1 for the first file of this name, 2 for the next one with other bytes, and so on.
    version: int


class Landing:
    """The landing area: every file's bytes, stored once under their hash, and the manifest."""

    def __init__(self) -> None:
        self.entries: list[Entry] = []
        self.blobs: dict[str, bytes] = {}


def land(landing: Landing, path: Path, source: str, landed_at: datetime) -> Entry | None:
    """Land the file at `path` once, as step 1.1 does, and return its manifest entry, or None when the same bytes
    have landed before, under any name.

    The file is known by the SHA-256 hash of its bytes, as hex. New bytes are stored under their hash, and an entry
    is added to `landing.entries` with the file's name (not its folder), its size in bytes, the source, `landed_at`
    and its version: one more than the number of entries already in the manifest with the same name.
    """
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if sha in landing.blobs:
        return None
    landing.blobs[sha] = data
    version = 1 + sum(entry.name == path.name for entry in landing.entries)
    entry = Entry(name=path.name, sha256=sha, size=len(data), source=source, landed_at=landed_at, version=version)
    landing.entries.append(entry)
    return entry


def contract_for(contract: Contract, header: list[str], landed_at: datetime) -> Version:
    """The version of `contract` that reads a file with this `header`, landed at `landed_at`.

    The version in force is the one with the latest `agreed_from` at or before `landed_at`, whatever order the
    versions are listed in. None in force raises ValueError: "<source>: no version is agreed at <landed_at>", with
    `isoformat()`. A header whose columns are not exactly that version's (in any order) raises ValueError, never a
    read under another version: "<source>: the header does not match version <version>", then "; missing <columns>"
    when the version's columns are not all there, and "; new <columns>" when the header has others, each list in its
    own order and joined with ", ".

    Before any of that, a header that names a column more than once raises ValueError, because a reader keeps only
    one of the two: "<source>: the header repeats <columns>", each repeated column once, in the order of the header.
    """
    repeated = [column for place, column in enumerate(header) if column in header[:place]]
    if repeated:
        raise ValueError(f"{contract.source}: the header repeats {', '.join(dict.fromkeys(repeated))}")
    in_force = [version for version in contract.versions if version.agreed_from <= landed_at]
    if not in_force:
        raise ValueError(f"{contract.source}: no version is agreed at {landed_at.isoformat()}")
    version = max(in_force, key=lambda candidate: candidate.agreed_from)
    missing = [column for column in version.columns if column not in header]
    new = [column for column in header if column not in version.columns]
    if missing or new:
        message = f"{contract.source}: the header does not match version {version.version}"
        if missing:
            message += f"; missing {', '.join(missing)}"
        if new:
            message += f"; new {', '.join(new)}"
        raise ValueError(message)
    return version


def row_problem(row: Row, accepted: dict[tuple[str, str], int]) -> tuple[str, str] | None:
    """The first rule `row` breaks, as (column, rule), or None when it breaks none, as step 1.3 checks a row.

    `row` is in the auditor's field names, or, for a record with more or fewer cells than the header, holds only
    "cells", such as "10 of 9". `accepted` maps the key of each row already accepted, (`invoice_no`, the
    `line_no` as a whole number written without leading zeros), to that row's number. The rules, in this order:

    - first, a record whose width is not the header's: ("cells", "width: not the header's number of cells")
    - each field of FIELDS, in that order, is present and not empty or only spaces: (<field>, "required")
    - `invoice_date` is a date: ("invoice_date", "kind: a date, YYYY-MM-DD")
    - `line_no`, then `quantity`, is digits only, and at least 1: (<field>, "kind: a whole number from 1")
    - `amount` is an amount, as AMOUNT says: ("amount", "kind: an amount with at most two decimal places")
    - `currency` is one of CURRENCIES, exactly as written, with no spaces: ("currency", "agreed values: GBP, EUR")
    - the key is not in `accepted`: ("invoice_no, line_no", "key: repeats row <n>")
    """
    if "cells" in row:
        return "cells", "width: not the header's number of cells"
    for field in FIELDS:
        if not row.get(field, "").strip():
            return field, "required"
    try:
        date.fromisoformat(row["invoice_date"])
    except ValueError:
        return "invoice_date", "kind: a date, YYYY-MM-DD"
    for field in ("line_no", "quantity"):
        if not (row[field].isascii() and row[field].isdigit() and int(row[field]) >= 1):
            return field, "kind: a whole number from 1"
    if not AMOUNT.fullmatch(row["amount"]):
        return "amount", "kind: an amount with at most two decimal places"
    if row["currency"] not in CURRENCIES:
        return "currency", f"agreed values: {', '.join(CURRENCIES)}"
    key = (row["invoice_no"], str(int(row["line_no"])))
    if key in accepted:
        return "invoice_no, line_no", f"key: repeats row {accepted[key]}"
    return None


def check_rows(rows: list[Row], file: str, carrier: str, contract: str) -> Load:
    """Every row, already in the auditor's field names, held to the contract, as step 1.3 holds it.

    Rows are numbered from 1. A row that breaks a rule (`row_problem`) is quarantined with that rule and the
    value as written; for a repeated key the value is "<invoice_no>/<line_no>". Every other row becomes a Line, with
    `note` empty when the row has none, and its lineage: the file, its row number and `contract`. `read` is the
    number of rows, so accepted and quarantined always add up to it.
    """
    lines: list[Line] = []
    quarantined: list[Quarantined] = []
    accepted: dict[tuple[str, str], int] = {}
    for number, row in enumerate(rows, start=1):
        found = row_problem(row, accepted)
        if found:
            column, rule = found
            value = f"{row['invoice_no']}/{row['line_no']}" if rule.startswith("key") else row.get(column, "")
            quarantined.append(Quarantined(file=file, row=number, column=column, value=value, rule=rule))
            continue
        accepted[(row["invoice_no"], str(int(row["line_no"])))] = number
        currency: Currency = "GBP" if row["currency"] == "GBP" else "EUR"
        lines.append(
            Line(
                carrier=carrier,
                invoice_no=row["invoice_no"],
                line_no=int(row["line_no"]),
                invoice_date=date.fromisoformat(row["invoice_date"]),
                consignment_ref=row["consignment_ref"],
                charge=row["charge"],
                quantity=int(row["quantity"]),
                amount=to_money(row["amount"], currency),
                note=row.get("note", ""),
                file=file,
                row=number,
                contract=contract,
            )
        )
    return Load(file=file, contract=contract, read=len(rows), lines=lines, quarantined=quarantined)


def read_invoice(path: Path, contract: Contract, landed_at: datetime) -> Load:
    """A carrier's CSV file read by the version in force when it landed, every column as text (step 1.2), each
    column renamed to the auditor's field and each charge to the auditor's name, then held to the contract."""
    with path.open(encoding="utf-8", newline="") as file:
        reader = csv.reader(file)
        header = next(reader, [])
        version = contract_for(contract, header, landed_at)
        rows: list[Row] = []
        for record in reader:
            if not record:
                continue  # a blank line, as DictReader also skips
            if len(record) != len(header):
                # A cell too many or too few: quarantined with its width, never read by guessing which cell is which.
                rows.append({"cells": f"{len(record)} of {len(header)}"})
                continue
            row = {version.columns[column]: value for column, value in zip(header, record, strict=True)}
            row["charge"] = version.charges.get(row["charge"], row["charge"].strip().lower())
            rows.append(row)
    return check_rows(rows, path.name, contract.carrier, f"{contract.source} v{version.version}")


class Record(BaseModel):
    """One record from the stream: its offset in the topic, and the event as JSON text."""

    model_config = ConfigDict(frozen=True)

    offset: int
    value: str


class Crashed(Exception):
    """The fake consumer crashing on cue."""


class FakeConsumer:
    """Kafka played in memory, as in step 5.1.

    It delivers each line of `topic.jsonl` in turn from the offset `start`, and `commit(next_offset)` records the
    offset to start from after a restart. With `crash_at`, the commit of that record's offset is recorded and then
    the consumer crashes, as a process killed at that moment would.
    """

    def __init__(self, path: Path = HERE / "topic.jsonl", start: int = 0, crash_at: int | None = None) -> None:
        values = path.read_text(encoding="utf-8").splitlines()
        self.records = [Record(offset=offset, value=value) for offset, value in enumerate(values)]
        self.position = start
        self.committed = start
        self.crash_at = crash_at

    def poll(self) -> Record | None:
        if self.position >= len(self.records):
            return None
        record = self.records[self.position]
        self.position += 1
        return record

    def commit(self, next_offset: int) -> None:
        self.committed = next_offset
        if self.crash_at is not None and next_offset - 1 == self.crash_at:
            raise Crashed(f"crashed after committing offset {self.crash_at}")


class EventStore:
    """The events kept, one per `event_id`, as step 5.1's table keeps them."""

    def __init__(self) -> None:
        self.events: dict[str, Event] = {}

    def add(self, event: Event) -> bool:
        """Keep `event`, and say whether it is new: an event already kept is not kept again."""
        if event.event_id in self.events:
            return False
        self.events[event.event_id] = event
        return True


def consume(consumer: FakeConsumer, store: EventStore) -> int:
    """Read records until `poll` returns None, and return how many new events were stored.

    Each record's value is read as an Event, stored in `store`, and only then is its offset committed, as the offset
    after it (`record.offset + 1`): a crash after the store and before the commit repeats the event on the restart,
    and the store keeps it once; a commit before the store would lose it.
    """
    stored = 0
    while (record := consumer.poll()) is not None:
        if store.add(Event.model_validate_json(record.value)):
            stored += 1
        consumer.commit(record.offset + 1)
    return stored


# The files that arrive in November 2026, in the order they land: the source, the file and when it landed.
ARRIVALS = [
    ("acme-northern-invoices", "acme-northern-2026-11-a.csv", "2026-11-10T06:45:00+00:00"),
    ("acme-haulage-invoices", "acme-haulage-2026-11.csv", "2026-11-13T07:10:00+00:00"),
    ("acme-haulage-invoices", "acme-haulage-2026-11-resent.csv", "2026-11-14T07:12:00+00:00"),
    ("acme-northern-invoices", "acme-northern-2026-11-b.csv", "2026-11-20T06:50:00+00:00"),
]


def land_and_read(landing: Landing, contracts: Contracts) -> list[Load]:
    """Every file in ARRIVALS landed, and each new one read by its contract."""
    loads = []
    for source, name, when in ARRIVALS:
        landed_at = datetime.fromisoformat(when)
        if land(landing, HERE / name, source, landed_at) is not None:
            loads.append(read_invoice(HERE / name, contracts.of(source), landed_at))
    return loads


if __name__ == "__main__":
    contracts, landing = load_contracts(), Landing()
    for load in land_and_read(landing, contracts):
        print(f"{load.file} by {load.contract}: {load.read} read, {len(load.lines)} accepted, quarantined:")
        for row in load.quarantined:
            print(f"    row {row.row}, {row.column} {row.value!r}: {row.rule}")
    print(f"Landed {len(landing.entries)} files of {len(ARRIVALS)} that arrived.")
    store = EventStore()
    first = FakeConsumer(crash_at=4)
    try:
        consume(first, store)
    except Crashed as crash:
        print(f"The consumer {crash}; it restarts from offset {first.committed}.")
    consume(FakeConsumer(start=first.committed), store)
    print(f"{len(store.events)} events kept, each once.")
