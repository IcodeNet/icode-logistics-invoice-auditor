"""Tests for step 8.3. The model is played by recorded.json through httpx2's MockTransport: no network, no key, no
money. The invoice is ET-5512.txt in invoice_auditor/data."""

import json
from pathlib import Path

import pytest

from invoice_auditor.extract import (
    MAX_TOKENS,
    MODEL,
    SYSTEM,
    ExtractedInvoice,
    ExtractedLine,
    ForAPerson,
    ask_for_invoice,
    extract,
    grounding_problems,
    recorded_client,
)
from invoice_auditor.ingest import load_contracts

HERE = Path(__file__).parents[1] / "invoice_auditor" / "data"
TEXT = (HERE / "ET-5512.txt").read_text(encoding="utf-8")
EURO = load_contracts().of("acme-euro-invoices")


def invoice(name):
    body = json.loads((HERE / "recorded.json").read_text(encoding="utf-8"))[name]["body"]
    return ExtractedInvoice.model_validate_json(body["content"][0]["text"])


def run(name):
    client, sent = recorded_client(name)
    return extract(client, TEXT, "ET-5512.txt", EURO), sent


def test_one_request_with_the_schema_and_only_the_invoice_text():
    client, sent = recorded_client("extracted")
    message = ask_for_invoice(client, TEXT)
    assert message.parsed_output == invoice("extracted")
    [request] = sent
    body = json.loads(request.content)
    assert body["model"] == MODEL and body["max_tokens"] == MAX_TOKENS and body["system"] == SYSTEM
    assert body["messages"] == [{"role": "user", "content": TEXT}]
    schema = body["output_config"]["format"]["schema"]
    assert set(schema["properties"]) == {"invoice_no", "invoice_date", "currency", "lines", "total"}


def test_a_faithful_reply_is_loaded_through_the_same_contract_as_a_file():
    load, _ = run("extracted")
    assert not isinstance(load, ForAPerson)
    assert load.contract == "acme-euro-invoices v1" and load.read == 5 and load.quarantined == []
    assert [(line.line_no, line.charge, line.quantity, str(line.amount)) for line in load.lines] == [
        (1, "delivery", 1, "€1,180.00"),
        (2, "fuel surcharge", 1, "€94.40"),
        (3, "delivery", 1, "€760.00"),
        (4, "detention", 2, "€90.00"),
        (5, "pallet exchange", 4, "€48.00"),
    ]
    assert all(line.carrier == "Acme Euro Transport" and line.file == "ET-5512.txt" for line in load.lines)
    assert [line.row for line in load.lines] == [1, 2, 3, 4, 5]


def test_amounts_written_the_european_way_are_quarantined_by_the_contract_not_trusted():
    load, _ = run("european_amounts")
    assert not isinstance(load, ForAPerson)
    assert load.lines == [] and load.read == 5
    assert [(q.row, q.column, q.value) for q in load.quarantined][:2] == [
        (1, "amount", "1.180,00"),
        (2, "amount", "94,40"),
    ]
    assert {q.rule for q in load.quarantined} == {"kind: an amount with at most two decimal places"}


def test_a_line_that_is_not_on_the_invoice_stops_the_whole_invoice():
    result, _ = run("invented_line")
    assert result == ForAPerson(["line 6: ACM-200302 Tail lift 50.00 is not on the invoice"])


def test_a_reply_cut_off_at_its_limit_is_for_a_person_even_though_it_parses():
    result, _ = run("cut_off")
    assert result == ForAPerson(["the reply stopped early: max_tokens"])


def test_a_reply_that_is_not_an_invoice_is_for_a_person():
    result, _ = run("not_an_invoice")
    assert result == ForAPerson(["the reply is not an invoice"])


def test_a_faithful_reading_has_no_grounding_problems():
    assert grounding_problems(invoice("extracted"), TEXT) == []


def changed(lines=None, **fields):
    base = invoice("extracted")
    return base.model_copy(update={**fields, **({"lines": lines} if lines is not None else {})})


def line(no, ref, service, quantity, amount):
    return ExtractedLine(line_no=no, consignment_ref=ref, service=service, quantity=quantity, amount=amount)


def test_an_amount_on_another_consignments_row_is_not_on_the_invoice():
    lines = invoice("extracted").lines
    moved = [*lines[:2], line(3, "ACM-200302", "Transport", 1, "94.40"), *lines[3:]]
    problems = grounding_problems(changed(moved, total="1506.80"), TEXT)
    assert problems == ["line 3: ACM-200302 Transport 94.40 is not on the invoice"]


def test_part_of_an_amount_is_not_the_amount():
    lines = invoice("extracted").lines
    part = [*lines[:4], line(5, "ACM-200302", "Pallet exchange", 4, "8.00")]
    problems = grounding_problems(changed(part, total="2132.40"), TEXT)
    assert problems == ["line 5: ACM-200302 Pallet exchange 8.00 is not on the invoice"]


def test_lines_that_do_not_add_up_to_the_total_are_named_with_both():
    problems = grounding_problems(changed(invoice("extracted").lines[:4]), TEXT)
    assert problems == ["the lines add up to 2124.40, and the invoice's total is 2172.40"]


def test_a_total_written_with_a_thousands_comma_is_read_exactly():
    assert grounding_problems(changed(total="2,172.40"), TEXT) == []


def test_an_invoice_number_that_is_not_on_the_invoice_is_named():
    problems = grounding_problems(changed(invoice_no="ET-5521"), TEXT)
    assert problems == ["the invoice number ET-5521 is not on the invoice"]


def test_amounts_that_are_not_amounts_are_left_to_the_contract():
    assert grounding_problems(invoice("european_amounts"), TEXT) == []


@pytest.mark.parametrize("name", ["invented_line", "cut_off", "not_an_invoice"])
def test_nothing_from_an_invoice_for_a_person_is_loaded(name):
    result, _ = run(name)
    assert isinstance(result, ForAPerson) and result.reasons
