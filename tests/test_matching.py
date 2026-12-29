"""Tests for step 8.4. The shipments are the transport system's updates in shipments.csv; the lines are November's,
read as steps 8.2 and 8.3 read them."""

from datetime import date

import polars as pl
import pytest

from invoice_auditor.common import Line, Money
from invoice_auditor.matching import join_lines, latest_shipments, load_updates, november_lines, to_shipment

UPDATES = load_updates()
LINES = november_lines()


def update(ref, number, at, weight="500"):
    return {
        "consignment_ref": ref,
        "update_no": number,
        "updated_at": at,
        "carrier": "Acme Haulage",
        "customer": "acme-garden-supplies",
        "delivered_on": "2026-11-05",
        "postcode": "NG7 9ZX",
        "weight": weight,
        "unit": "kg",
        "length_cm": "100",
        "width_cm": "100",
        "height_cm": "100",
    }


def frame(*rows):
    return pl.DataFrame(list(rows), schema={column: pl.String for column in UPDATES.columns})


def line(ref, amount=10000, currency="GBP", line_no=1):
    return Line(
        carrier="Acme Haulage",
        invoice_no="INV-1",
        line_no=line_no,
        invoice_date=date(2026, 11, 12),
        consignment_ref=ref,
        charge="delivery",
        quantity=1,
        amount=Money(minor=amount, currency=currency),
        note="",
        file="f.csv",
        row=line_no,
        contract="c v1",
    )


def test_one_row_per_consignment_the_latest_update():
    latest = latest_shipments(UPDATES)
    assert latest.height == 11 and latest.get_column("key").is_unique().all()
    assert latest.columns == ["key", *UPDATES.columns]
    row = latest.filter(pl.col("key") == "ACM-200104").row(0, named=True)
    assert row["update_no"] == "2" and row["weight"] == "900"
    assert latest.get_column("key").to_list() == sorted(latest.get_column("key").to_list())


def test_a_reference_written_another_way_is_keyed_and_kept_as_written():
    row = latest_shipments(UPDATES).filter(pl.col("key") == "ACM-200105").row(0, named=True)
    assert row["consignment_ref"] == "ACM 200105"


def test_the_latest_is_found_by_time_whatever_the_order_of_the_file():
    updates = frame(
        update("ACM-200101", "2", "2026-11-06T09:00:00+00:00", "900"),
        update("ACM-200101", "1", "2026-11-05T09:00:00+00:00", "800"),
    )
    assert latest_shipments(updates).item(0, "weight") == "900"


def test_times_are_compared_as_moments_not_as_text():
    # 10:00 in UTC+01:00 is 09:00 UTC, before 09:30 UTC, though its text sorts after it.
    updates = frame(
        update("ACM-200101", "1", "2026-11-05T09:30:00+00:00", "800"),
        update("ACM-200101", "2", "2026-11-05T10:00:00+01:00", "900"),
    )
    assert latest_shipments(updates).item(0, "weight") == "800"


def test_two_updates_at_the_same_latest_moment_are_refused():
    updates = frame(
        update("ACM-200101", "1", "2026-11-05T09:00:00+00:00"),
        update("acm 200101", "2", "2026-11-05T09:00:00+00:00"),
    )
    with pytest.raises(ValueError) as refused:
        latest_shipments(updates)
    assert str(refused.value) == "ACM-200101: updates 1 and 2 are both at 2026-11-05T09:00:00+00:00"


def test_a_reference_that_does_not_normalise_is_refused():
    with pytest.raises(ValueError) as refused:
        latest_shipments(frame(update("ACM-2OO101", "3", "2026-11-05T09:00:00+00:00")))
    assert str(refused.value) == "update 3 of ACM-2OO101: not a consignment reference"


def test_every_november_line_is_matched_or_kept_unmatched():
    joined = join_lines(LINES, latest_shipments(UPDATES))
    assert len(joined.matched) + len(joined.unmatched) == len(LINES) == 26
    assert [(line.invoice_no, line.line_no) for line in joined.unmatched] == [("NF-3342", 6)]
    assert [match.line for match in joined.matched] == [
        line for line in LINES if line.invoice_no != "NF-3342" or line.line_no != 6
    ]


def test_a_line_is_matched_to_its_shipment_by_its_normalised_reference():
    joined = join_lines(LINES, latest_shipments(UPDATES))
    by_line = {(m.line.invoice_no, m.line.line_no): m.shipment for m in joined.matched}
    assert by_line[("INV-8101", 3)].key == "ACM-200102"
    assert by_line[("INV-8103", 1)].key == "ACM-200105"
    assert by_line[("INV-8102", 5)].actual_kg == 900
    assert by_line[("INV-8102", 1)].actual_kg == 2400


def test_joining_every_update_is_refused_before_a_detention_charge_is_counted_twice():
    keys = pl.Series([f"ACM-{ref[-6:]}" for ref in UPDATES.get_column("consignment_ref")], dtype=pl.String)
    with pytest.raises(ValueError) as refused:
        join_lines(LINES, UPDATES.with_columns(key=keys))
    assert str(refused.value) == "the shipments repeat ACM-200104, so a join would count their lines more than once"


def test_lines_that_share_a_consignment_each_keep_their_own_money():
    shipments = latest_shipments(frame(update("ACM-200101", "1", "2026-11-05T09:00:00+00:00")))
    joined = join_lines([line("ACM-200101", 100, line_no=1), line("acm 200101", 200, line_no=2)], shipments)
    assert [m.line.amount.minor for m in joined.matched] == [100, 200] and joined.unmatched == []


def test_a_reference_that_does_not_normalise_is_unmatched_and_kept_in_order():
    shipments = latest_shipments(frame(update("ACM-200101", "1", "2026-11-05T09:00:00+00:00")))
    lines = [line("ACM-2OO101", line_no=1), line("ACM-200101", line_no=2), line("ACM-200999", line_no=3)]
    joined = join_lines(lines, shipments)
    assert [m.line.line_no for m in joined.matched] == [2]
    assert [x.line_no for x in joined.unmatched] == [1, 3]


def test_no_lines_join_to_nothing():
    joined = join_lines([], latest_shipments(UPDATES))
    assert joined.matched == [] and joined.unmatched == []


def test_a_shipment_in_tonnes_is_whole_kilograms_rounded_up():
    row = {**update("ACM-200101", "1", "2026-11-05T09:00:00+00:00", "1.2345"), "unit": "t", "key": "ACM-200101"}
    assert to_shipment(row).actual_kg == 1235
