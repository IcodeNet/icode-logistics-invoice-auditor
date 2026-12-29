"""Tests for step 8.2. The carriers' files, the contracts and the event stream are in invoice_auditor/data; Kafka is
played by FakeConsumer, so no broker is needed."""

import hashlib
from datetime import datetime
from pathlib import Path

import pytest

from invoice_auditor.ingest import (
    ARRIVALS,
    Crashed,
    EventStore,
    FakeConsumer,
    Landing,
    check_rows,
    consume,
    contract_for,
    land,
    land_and_read,
    load_contracts,
    read_invoice,
    row_problem,
)

HERE = Path(__file__).parents[1] / "invoice_auditor" / "data"
CONTRACTS = load_contracts()
NORTHERN = CONTRACTS.of("acme-northern-invoices")
OLD_HEADER = ["Invoice", "Date", "Line", "Consignment", "Service", "Qty", "Net", "Currency"]
NEW_HEADER = ["Invoice", "Date", "Line", "Consignment", "Service", "Qty", "Net amount", "Currency", "Notes"]


def at(text):
    return datetime.fromisoformat(text)


def row(**changes):
    base = {
        "invoice_no": "NF-3301",
        "invoice_date": "2026-11-09",
        "line_no": "1",
        "consignment_ref": "ACM-200201",
        "charge": "delivery",
        "quantity": "1",
        "amount": "690.00",
        "currency": "GBP",
    }
    return {**base, **changes}


# Landing


def test_a_file_lands_with_its_hash_size_source_and_version(tmp_path):
    landing = Landing()
    path = HERE / "acme-haulage-2026-11.csv"
    entry = land(landing, path, "acme-haulage-invoices", at("2026-11-13T07:10:00+00:00"))
    data = path.read_bytes()
    assert entry is not None and landing.entries == [entry]
    assert entry.name == "acme-haulage-2026-11.csv" and entry.sha256 == hashlib.sha256(data).hexdigest()
    assert entry.size == len(data) and entry.version == 1 and entry.source == "acme-haulage-invoices"
    assert landing.blobs[entry.sha256] == data


def test_the_same_bytes_under_another_name_land_once():
    landing = Landing()
    when = at("2026-11-14T07:12:00+00:00")
    land(landing, HERE / "acme-haulage-2026-11.csv", "acme-haulage-invoices", when)
    assert land(landing, HERE / "acme-haulage-2026-11-resent.csv", "acme-haulage-invoices", when) is None
    assert len(landing.entries) == 1 and len(landing.blobs) == 1


def test_a_corrected_file_with_the_same_name_is_a_new_version(tmp_path):
    landing = Landing()
    path = tmp_path / "acme-haulage-2026-11.csv"
    path.write_bytes((HERE / "acme-haulage-2026-11.csv").read_bytes())
    land(landing, path, "acme-haulage-invoices", at("2026-11-13T07:10:00+00:00"))
    path.write_bytes(path.read_bytes().replace(b"412.50", b"412.00"))
    entry = land(landing, path, "acme-haulage-invoices", at("2026-11-15T07:10:00+00:00"))
    assert entry is not None and entry.version == 2 and len(landing.entries) == 2


def test_novembers_four_arrivals_land_as_three_files():
    landing = Landing()
    loads = land_and_read(landing, CONTRACTS)
    assert len(ARRIVALS) == 4 and len(landing.entries) == 3
    assert [load.file for load in loads] == [
        "acme-northern-2026-11-a.csv",
        "acme-haulage-2026-11.csv",
        "acme-northern-2026-11-b.csv",
    ]


# The contract version


def test_the_old_layout_is_read_by_version_1_before_the_change():
    assert contract_for(NORTHERN, OLD_HEADER, at("2026-11-10T06:45:00+00:00")).version == "1"


def test_the_new_layout_is_read_by_version_2_from_the_moment_it_is_agreed():
    assert contract_for(NORTHERN, NEW_HEADER, at("2026-11-16T00:00:00+00:00")).version == "2"
    assert contract_for(NORTHERN, list(reversed(NEW_HEADER)), at("2026-11-20T06:50:00+00:00")).version == "2"


def test_the_new_layout_before_it_is_agreed_is_refused_not_read_by_another_version():
    with pytest.raises(ValueError) as refused:
        contract_for(NORTHERN, NEW_HEADER, at("2026-11-15T23:59:00+00:00"))
    assert str(refused.value) == (
        "acme-northern-invoices: the header does not match version 1; missing Net; new Net amount, Notes"
    )


def test_the_old_layout_after_the_change_is_refused():
    with pytest.raises(ValueError) as refused:
        contract_for(NORTHERN, OLD_HEADER, at("2026-11-20T06:50:00+00:00"))
    assert str(refused.value) == (
        "acme-northern-invoices: the header does not match version 2; missing Net amount, Notes; new Net"
    )


def test_a_file_before_any_version_is_refused():
    with pytest.raises(ValueError) as refused:
        contract_for(NORTHERN, OLD_HEADER, at("2026-02-01T00:00:00+00:00"))
    assert str(refused.value) == "acme-northern-invoices: no version is agreed at 2026-02-01T00:00:00+00:00"


def test_each_northern_file_is_read_by_its_own_version():
    a = read_invoice(HERE / "acme-northern-2026-11-a.csv", NORTHERN, at("2026-11-10T06:45:00+00:00"))
    b = read_invoice(HERE / "acme-northern-2026-11-b.csv", NORTHERN, at("2026-11-20T06:50:00+00:00"))
    assert a.contract == "acme-northern-invoices v1" and b.contract == "acme-northern-invoices v2"
    assert [line.charge for line in b.lines][:3] == ["delivery", "fuel surcharge", "detention"]
    assert b.lines[4].charge == "pallet exchange"
    assert "07700 900456" in b.lines[2].note


# The rules on each row


def test_a_good_row_breaks_no_rule():
    assert row_problem(row(), {}) is None


@pytest.mark.parametrize(
    ("changes", "found"),
    [
        ({"consignment_ref": ""}, ("consignment_ref", "required")),
        ({"amount": "   "}, ("amount", "required")),
        ({"invoice_no": "", "amount": ""}, ("invoice_no", "required")),
        ({"invoice_date": "09/11/2026"}, ("invoice_date", "kind: a date, YYYY-MM-DD")),
        ({"line_no": "0"}, ("line_no", "kind: a whole number from 1")),
        ({"line_no": "1.0"}, ("line_no", "kind: a whole number from 1")),
        ({"quantity": "-2"}, ("quantity", "kind: a whole number from 1")),
        ({"quantity": "٣"}, ("quantity", "kind: a whole number from 1")),
        ({"amount": "690,00"}, ("amount", "kind: an amount with at most two decimal places")),
        ({"amount": "1.180,00"}, ("amount", "kind: an amount with at most two decimal places")),
        ({"currency": "STG"}, ("currency", "agreed values: GBP, EUR")),
        ({"currency": "GBP "}, ("currency", "agreed values: GBP, EUR")),
        ({"currency": "gbp"}, ("currency", "agreed values: GBP, EUR")),
    ],
)
def test_each_rule_is_named_with_its_column(changes, found):
    assert row_problem(row(**changes), {}) == found


def test_a_row_with_the_key_of_an_accepted_row_is_named_with_that_row():
    assert row_problem(row(line_no="01"), {("NF-3301", "1"): 4}) == ("invoice_no, line_no", "key: repeats row 4")
    assert row_problem(row(line_no="2"), {("NF-3301", "1"): 4}) is None


def test_every_row_is_accepted_or_quarantined_and_none_is_dropped():
    haulage = read_invoice(
        HERE / "acme-haulage-2026-11.csv", CONTRACTS.of("acme-haulage-invoices"), at("2026-11-13T07:10:00+00:00")
    )
    assert haulage.read == 12 and len(haulage.lines) == 11
    [copy] = haulage.quarantined
    assert (copy.row, copy.column, copy.value) == (12, "invoice_no, line_no", "INV-8103/2")
    assert copy.rule == "key: repeats row 11"
    northern = read_invoice(HERE / "acme-northern-2026-11-a.csv", NORTHERN, at("2026-11-10T06:45:00+00:00"))
    [wrong] = northern.quarantined
    assert (wrong.row, wrong.column, wrong.value) == (5, "currency", "STG")


def test_a_quarantined_row_does_not_take_a_key():
    load = check_rows([row(currency="STG"), row()], "f.csv", "Acme Northern Freight", "c v1")
    assert len(load.lines) == 1 and load.lines[0].row == 2 and len(load.quarantined) == 1


def test_accepted_lines_carry_their_lineage_and_exact_money():
    load = check_rows([row(amount="1,204.50")], "f.csv", "Acme Northern Freight", "c v1")
    [line] = load.lines
    assert (line.file, line.row, line.contract) == ("f.csv", 1, "c v1")
    assert line.amount.minor == 120450 and line.amount.currency == "GBP"


# The event stream


def test_every_event_is_stored_once_and_each_offset_committed():
    consumer, store = FakeConsumer(), EventStore()
    assert consume(consumer, store) == 9
    assert consumer.committed == len(consumer.records) == 10
    assert sorted(store.events) == sorted({r.value.split('"')[3] for r in consumer.records})


def test_a_crash_repeats_events_and_never_loses_one():
    store = EventStore()
    first = FakeConsumer(crash_at=3)
    with pytest.raises(Crashed):
        consume(first, store)
    assert first.committed == 4
    assert {"EV-201", "EV-202", "EV-203", "EV-210"} <= set(store.events)
    consume(FakeConsumer(start=first.committed), store)
    assert len(store.events) == 9


@pytest.mark.parametrize("crash_at", range(10))
def test_a_crash_at_any_offset_loses_nothing(crash_at):
    store = EventStore()
    first = FakeConsumer(crash_at=crash_at)
    try:
        consume(first, store)
    except Crashed:
        consume(FakeConsumer(start=first.committed), store)
    assert len(store.events) == 9


def test_a_restart_from_the_start_stores_nothing_new():
    store = EventStore()
    consume(FakeConsumer(), store)
    assert consume(FakeConsumer(), store) == 0 and len(store.events) == 9


def test_a_header_that_names_a_column_twice_is_refused():
    with pytest.raises(ValueError) as refused:
        contract_for(NORTHERN, [*OLD_HEADER[:6], "Net", "Net", "Currency"], at("2026-11-10T06:45:00+00:00"))
    assert str(refused.value) == "acme-northern-invoices: the header repeats Net"


def test_a_record_with_a_cell_too_many_or_too_few_is_quarantined_with_its_width(tmp_path):
    path = tmp_path / "acme-northern-2026-11-a.csv"
    lines = (HERE / "acme-northern-2026-11-a.csv").read_text(encoding="utf-8").splitlines()
    lines[1] += ",an extra cell"
    lines[2] = lines[2].rsplit(",", 1)[0]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    load = read_invoice(path, NORTHERN, at("2026-11-10T06:45:00+00:00"))
    assert load.read == 5 and len(load.lines) == 2
    assert [(q.row, q.column, q.value, q.rule) for q in load.quarantined][:2] == [
        (1, "cells", "9 of 8", "width: not the header's number of cells"),
        (2, "cells", "7 of 8", "width: not the header's number of cells"),
    ]


def test_a_record_with_the_wrong_width_breaks_that_rule_first():
    assert row_problem({"cells": "9 of 8"}, {}) == ("cells", "width: not the header's number of cells")
