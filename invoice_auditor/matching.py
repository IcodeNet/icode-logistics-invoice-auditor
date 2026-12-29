"""Step 8.4: every invoice line matched to its shipment, one shipment per consignment, and no money counted twice.

Steps 8.2 and 8.3 give the lines of three carriers, each held to its contract. To price a line the auditor needs the
consignment it bills: its weight, its size and when it was delivered, from the transport system. That system sends an
update each time a consignment changes, so a consignment can appear twice. This step keeps the latest update of each
consignment, as step 4.2 does, and joins the lines to it in Polars, as step 3.3 does: references normalised on both
sides, a line that matches nothing kept, and the rows and pence checked after the join. Everything is invented.

Run it with `python -m invoice_auditor.matching`.
"""

import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import polars as pl
from pydantic import BaseModel, ConfigDict

from invoice_auditor.common import Line, normalise_ref

HERE = Path(__file__).parent / "data"


class Shipment(BaseModel):
    """One consignment, from its latest update in the transport system."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    carrier: str
    customer: str
    delivered_on: date
    postcode: str
    # The actual weight in whole kilograms, rounded up, whatever unit the update wrote it in (step 2.3).
    actual_kg: int
    length_cm: int
    width_cm: int
    height_cm: int


@dataclass(frozen=True)
class Match:
    """A line and the shipment it bills."""

    line: Line
    shipment: Shipment


@dataclass(frozen=True)
class Joined:
    """Every line, matched or not, in the order of the lines."""

    matched: list[Match]
    unmatched: list[Line]


def load_updates(path: Path = HERE / "shipments.csv") -> pl.DataFrame:
    """The transport system's updates, every column read as text, as step 1.2 reads a file."""
    return pl.read_csv(path, infer_schema=False)


def to_shipment(row: dict[str, str]) -> Shipment:
    """One latest update as a Shipment: tonnes to kilograms, then rounded up to a whole kilogram."""
    weight = Decimal(row["weight"]) * (1000 if row["unit"] == "t" else 1)
    return Shipment(
        key=row["key"],
        carrier=row["carrier"],
        customer=row["customer"],
        delivered_on=date.fromisoformat(row["delivered_on"]),
        postcode=row["postcode"],
        actual_kg=math.ceil(weight),
        length_cm=int(row["length_cm"]),
        width_cm=int(row["width_cm"]),
        height_cm=int(row["height_cm"]),
    )


def latest_shipments(updates: pl.DataFrame) -> pl.DataFrame:
    """One row per consignment: its latest update, with a `key` column, the reference normalised by `normalise_ref`.

    - A reference that does not normalise raises ValueError: "update <update_no> of <consignment_ref>: not a
      consignment reference".
    - The latest update of a key is the one with the latest `updated_at`, compared as moments in time, not as text,
      whatever order the updates come in.
    - Two updates of one key at the same latest moment raise ValueError, because neither is the latest: "<key>:
      updates <a> and <b> are both at <updated_at>", the two update numbers in the order of the file.

    Rows sorted by key; every column of `updates` kept, as text, with `key` first.
    """
    keys = [normalise_ref(ref) for ref in updates.get_column("consignment_ref").to_list()]
    for key, row in zip(keys, updates.iter_rows(named=True), strict=True):
        if key is None:
            raise ValueError(f"update {row['update_no']} of {row['consignment_ref']}: not a consignment reference")
    keyed = updates.with_columns(
        key=pl.Series(keys, dtype=pl.String),
        moment=pl.col("updated_at").str.to_datetime(time_zone="UTC"),
    )
    newest = keyed.filter(pl.col("moment") == pl.col("moment").max().over("key"))
    for (key,), group in newest.group_by("key", maintain_order=True):
        if group.height > 1:
            first, second = group.get_column("update_no").to_list()[:2]
            raise ValueError(f"{key}: updates {first} and {second} are both at {group.item(0, 'updated_at')}")
    return newest.drop("moment").select("key", *updates.columns).sort("key")


def join_lines(lines: list[Line], shipments: pl.DataFrame) -> Joined:
    """Every line joined to its shipment by key, in Polars, as step 3.3 joins them.

    - Count the rows per key on the shipments' side first. A key that appears more than once raises ValueError, before
      anything is joined, because every line of it would be counted once per row: "the shipments repeat <keys>, so a
      join would count their lines more than once", the keys sorted and joined with ", ".
    - Each line's key is its `consignment_ref` normalised by `normalise_ref`. A line whose reference does not
      normalise, or whose key has no shipment, is unmatched, and kept.
    - After the join, the lines matched and unmatched together are exactly the lines given, in the same number and
      with the same pence in each currency; if not, raise ValueError: "the join changed the lines: <n> in, <m> out".

    Matched and unmatched lines keep the order of `lines`. Each match holds the line and `to_shipment` of its row.
    """
    counts = shipments.group_by("key").len().filter(pl.col("len") > 1)
    if counts.height:
        repeated = ", ".join(sorted(counts.get_column("key").to_list()))
        raise ValueError(f"the shipments repeat {repeated}, so a join would count their lines more than once")
    frame = pl.DataFrame(
        {
            "index": list(range(len(lines))),
            "key": [normalise_ref(line.consignment_ref) for line in lines],
        },
        schema={"index": pl.Int64, "key": pl.String},
    )
    joined = frame.join(shipments, on="key", how="left", nulls_equal=False).sort("index")
    matched: list[Match] = []
    unmatched: list[Line] = []
    for row in joined.iter_rows(named=True):
        line = lines[row["index"]]
        if row["carrier"] is None:
            unmatched.append(line)
        else:
            matched.append(Match(line=line, shipment=to_shipment(row)))
    out = [match.line for match in matched] + unmatched

    def pence(group: list[Line]) -> dict[str, int]:
        totals: dict[str, int] = {}
        for line in group:
            totals[line.amount.currency] = totals.get(line.amount.currency, 0) + line.amount.minor
        return totals

    if len(out) != len(lines) or pence(out) != pence(lines):
        raise ValueError(f"the join changed the lines: {len(lines)} in, {len(out)} out")
    return Joined(matched=matched, unmatched=unmatched)


def november_lines() -> list[Line]:
    """Every line that November's files and Acme Euro Transport's text invoice give, as steps 8.2 and 8.3 read
    them, with the recorded reply that reads the text invoice correctly."""
    from invoice_auditor.common import EXAMPLE_KEY, register_names
    from invoice_auditor.extract import ForAPerson, extract, recorded_client
    from invoice_auditor.ingest import Landing, land_and_read, load_contracts

    contracts = load_contracts()
    lines = [line for load in land_and_read(Landing(), contracts) for line in load.lines]
    client, _ = recorded_client("extracted")
    text = (HERE / "ET-5512.txt").read_text(encoding="utf-8")
    names = register_names(HERE / "people.json")
    euro = extract(client, text, "ET-5512.txt", contracts.of("acme-euro-invoices"), names, EXAMPLE_KEY)
    if isinstance(euro, ForAPerson):
        raise ValueError(f"ET-5512.txt is for a person: {'; '.join(euro.reasons)}")
    return lines + euro.lines


if __name__ == "__main__":
    lines = november_lines()
    updates = load_updates()
    shipments = latest_shipments(updates)
    print(f"{updates.height} updates, {shipments.height} consignments.")
    joined = join_lines(lines, shipments)
    print(f"{len(joined.matched)} lines matched, {len(joined.unmatched)} unmatched:")
    for line in joined.unmatched:
        print(f"    {line.carrier} {line.invoice_no} line {line.line_no}: {line.consignment_ref!r}")
    try:
        keys = pl.Series([normalise_ref(ref) for ref in updates.get_column("consignment_ref")], dtype=pl.String)
        join_lines(lines, updates.with_columns(key=keys))
    except ValueError as refused:
        print(f"Joined to every update instead: {refused}.")
