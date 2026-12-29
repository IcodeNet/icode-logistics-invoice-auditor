"""Tests for step 8.3. The model is played by recorded.json through httpx2's MockTransport: no network, no key, no
money. The invoice is ET-5512.txt in invoice_auditor/data."""

import json
from pathlib import Path

import pytest

from invoice_auditor.common import EXAMPLE_KEY, PHONE_PLACEHOLDER, register_names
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
PEOPLE = register_names(HERE / "people.json")


def invoice(name):
    body = json.loads((HERE / "recorded.json").read_text(encoding="utf-8"))[name]["body"]
    return ExtractedInvoice.model_validate_json(body["content"][0]["text"])


def run(name):
    client, sent = recorded_client(name)
    return extract(client, TEXT, "ET-5512.txt", EURO, PEOPLE, EXAMPLE_KEY), sent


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
    assert result == ForAPerson(
        [
            "line 6: ACM-200302 Tail lift, 1 for 50.00, is not a row of the invoice",
            "line 6 is not a place in the table, which has 5 rows",
            "the reply's total 2222.40 is not the invoice's total 2172.40",
            "the lines add up to 2222.40, and the invoice's total is 2172.40",
        ]
    )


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
    problems = grounding_problems(changed(moved), TEXT)
    assert problems[0] == "line 3: ACM-200302 Transport, 1 for 94.40, is not a row of the invoice"


def test_part_of_an_amount_is_not_the_amount():
    lines = invoice("extracted").lines
    part = [*lines[:4], line(5, "ACM-200302", "Pallet exchange", 4, "8.00")]
    problems = grounding_problems(changed(part), TEXT)
    assert problems[0] == "line 5: ACM-200302 Pallet exchange, 4 for 8.00, is not a row of the invoice"


def test_lines_that_do_not_add_up_to_the_total_are_named_with_both():
    problems = grounding_problems(changed(invoice("extracted").lines[:4]), TEXT)
    assert problems == [
        "row 5 of the invoice is not in the reply",
        "the lines add up to 2124.40, and the invoice's total is 2172.40",
    ]


def test_a_line_left_out_with_the_total_lowered_to_match_is_found_from_the_printed_total():
    problems = grounding_problems(changed(invoice("extracted").lines[:4], total="2124.40"), TEXT)
    assert problems == [
        "row 5 of the invoice is not in the reply",
        "the reply's total 2124.40 is not the invoice's total 2172.40",
        "the lines add up to 2124.40, and the invoice's total is 2172.40",
    ]


def test_a_service_swapped_for_another_on_the_same_row_is_not_a_row_of_the_invoice():
    lines = invoice("extracted").lines
    swapped = [*lines[:4], line(5, "ACM-200302", "Tail lift", 4, "48.00")]
    assert grounding_problems(changed(swapped), TEXT) == [
        "line 5: ACM-200302 Tail lift, 4 for 48.00, is not a row of the invoice"
    ]


def test_a_quantity_changed_on_the_same_row_is_not_a_row_of_the_invoice():
    lines = invoice("extracted").lines
    fewer = [*lines[:3], line(4, "ACM-200302", "Waiting time", 1, "90.00"), lines[4]]
    assert grounding_problems(changed(fewer), TEXT) == [
        "line 4: ACM-200302 Waiting time, 1 for 90.00, is not a row of the invoice"
    ]


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"invoice_date": "2026-10-20"}, "the invoice date 2026-10-20 is not on the invoice"),
        ({"currency": "GBP"}, "the currency GBP is not the invoice's"),
    ],
)
def test_a_date_or_currency_that_is_not_the_invoices_is_named(fields, problem):
    assert grounding_problems(changed(**fields), TEXT) == [problem]


def test_a_changed_currency_sends_the_invoice_to_a_person():
    body = json.loads((HERE / "recorded.json").read_text(encoding="utf-8"))["extracted"]
    reply = json.loads(body["body"]["content"][0]["text"])
    assert grounding_problems(ExtractedInvoice.model_validate({**reply, "currency": "GBP"}), TEXT)


def test_an_invoice_with_no_printed_total_is_for_a_person():
    text = "\n".join(row for row in TEXT.splitlines() if not row.startswith("Total"))
    # With no Total row the table runs on to the footer, whose row is in no reply.
    assert grounding_problems(invoice("extracted"), text) == [
        "row 6 of the invoice is not in the reply",
        "the invoice prints no single total",
    ]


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


# A text whose foot mentions another date, another currency, another invoice and another amount: none of them is
# the header's or the Total row's.
NOTED = TEXT + "Delivery note: ET-5521 delivered 2026-11-19; credit (GBP) 2.124,40 offered on an earlier invoice.\n"


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"invoice_date": "2026-11-19"}, "the invoice date 2026-11-19 is not on the invoice"),
        ({"currency": "GBP"}, "the currency GBP is not the invoice's"),
        ({"invoice_no": "ET-5521"}, "the invoice number ET-5521 is not on the invoice"),
    ],
)
def test_a_value_found_elsewhere_in_the_text_is_not_the_headers(fields, problem):
    assert grounding_problems(changed(**fields), NOTED) == [problem]


def test_an_amount_elsewhere_in_the_text_is_not_the_printed_total():
    problems = grounding_problems(changed(invoice("extracted").lines[:4], total="2124.40"), NOTED)
    assert problems == [
        "row 5 of the invoice is not in the reply",
        "the reply's total 2124.40 is not the invoice's total 2172.40",
        "the lines add up to 2124.40, and the invoice's total is 2172.40",
    ]


def test_the_faithful_reply_still_grounds_on_the_noted_text():
    assert grounding_problems(invoice("extracted"), NOTED) == []


def test_a_header_value_is_never_read_from_below_the_table():
    # The header loses its date; a note at the foot gives one. The header has none, so the reply's date is not it.
    text = TEXT.replace("Invoice date: 2026-11-20", "") + "Invoice date: 2026-11-20 (of the credit note)\n"
    assert grounding_problems(invoice("extracted"), text) == ["the invoice date 2026-11-20 is not on the invoice"]


def test_a_reply_line_that_is_only_part_of_a_longer_row_is_not_that_row():
    text = TEXT.replace(
        "ACM-200302    Pallet exchange      4          48,00",
        "ACM-200302    Pallet exchange      4          48,00   x2",
    )
    assert grounding_problems(invoice("extracted"), text) == [
        "line 5: ACM-200302 Pallet exchange, 4 for 48.00, is not a row of the invoice"
    ]


def test_a_line_number_is_the_lines_place_in_the_table():
    lines = invoice("extracted").lines
    swapped = [lines[1].model_copy(update={"line_no": 1}), lines[0].model_copy(update={"line_no": 2}), *lines[2:]]
    assert grounding_problems(changed(swapped), TEXT) == [
        "line 1: ACM-200301 Fuel surcharge is row 2 of the invoice",
        "line 2: ACM-200301 Transport is row 1 of the invoice",
    ]


def test_two_rows_whose_amounts_cancel_cannot_both_be_left_out():
    extra = (
        "ACM-200302    Pallet credit        1          100,00\nACM-200302    Pallet debit         1         -100,00\n"
    )
    text = TEXT.replace("\nTotal due", "\n" + extra + "Total due", 1)
    assert grounding_problems(invoice("extracted"), text) == [
        "row 6 of the invoice is not in the reply",
        "row 7 of the invoice is not in the reply",
    ]


def test_a_line_left_out_is_found_even_when_another_amount_is_not_an_amount():
    european = invoice("european_amounts")
    assert grounding_problems(european.model_copy(update={"lines": european.lines[:4]}), TEXT) == [
        "row 5 of the invoice is not in the reply"
    ]


def test_a_row_in_the_reply_twice_is_named():
    lines = invoice("extracted").lines
    assert "row 5 of the invoice is in the reply 2 times" in grounding_problems(changed([*lines, lines[4]]), TEXT)


def test_a_total_above_the_table_is_not_the_invoices():
    text = TEXT.replace("To: acme-logistics", "Total packages: 12\nTo: acme-logistics")
    assert grounding_problems(invoice("extracted"), text) == []


def test_two_totals_after_the_table_are_not_one_total():
    text = TEXT + "Total paid (EUR)                            0,00\n"
    assert grounding_problems(invoice("extracted"), text) == ["the invoice prints no single total"]


def test_a_total_that_is_not_an_amount_is_not_read_as_one():
    text = TEXT.replace("2.172,40", "sNaN")
    assert grounding_problems(invoice("extracted"), text) == ["the invoice prints no single total"]


def test_the_header_ends_at_the_column_headings():
    # References written as six digits alone, with a date in the foot and none on the header.
    text = (
        TEXT.replace("Invoice date: 2026-11-20", "")
        .replace("ACM-", "")
        .replace("Total due (EUR)", "Invoice date: 2026-11-20\nTotal due (EUR)")
    )
    assert "the invoice date 2026-11-20 is not on the invoice" in grounding_problems(invoice("extracted"), text)


def test_rows_are_built_in_the_order_of_their_place_so_each_keeps_its_own_lineage():
    import httpx2

    from invoice_auditor import extract as main

    body = json.loads((HERE / "recorded.json").read_text(encoding="utf-8"))["extracted"]["body"]
    reply = json.loads(body["content"][0]["text"])
    reply["lines"] = list(reversed(reply["lines"]))
    reversed_body = {**body, "content": [{"type": "text", "text": json.dumps(reply)}]}
    client = main.anthropic.Anthropic(
        api_key="test-key-not-real",
        http_client=httpx2.Client(
            transport=httpx2.MockTransport(lambda request: httpx2.Response(200, json=reversed_body))
        ),
        max_retries=0,
    )
    load = extract(client, TEXT, "ET-5512.txt", EURO, PEOPLE, EXAMPLE_KEY)
    assert [(line.line_no, line.row) for line in load.lines] == [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5)]


def test_the_model_is_sent_the_text_with_names_and_mobile_numbers_redacted():
    text = TEXT + "Questions: Dee Marsh on 07700 900218.\n"
    client, sent = recorded_client("extracted")
    extract(client, text, "ET-5512.txt", EURO, PEOPLE, EXAMPLE_KEY)
    body = json.loads(sent[0].content)["messages"][0]["content"]
    assert "Marsh" not in body and "900218" not in body and PHONE_PLACEHOLDER in body


@pytest.mark.parametrize("number", [0, 6, -1])
def test_a_line_outside_the_table_is_refused_whatever_its_amount(number):
    lines = invoice("extracted").lines
    extra = line(number, "ACM-200301", "Transport", 1, "1.180,00")
    problems = grounding_problems(changed([extra, *lines]), TEXT)
    assert problems[0] == f"line {number} is not a place in the table, which has 5 rows"


def test_an_extra_line_with_a_bad_amount_never_shifts_the_rows_lineage():
    client, _ = recorded_client("extracted")
    lines = invoice("extracted").lines
    extra = line(0, "ACM-200301", "Transport", 1, "1.180,00")
    import httpx2

    from invoice_auditor import extract as main

    body = json.loads((HERE / "recorded.json").read_text(encoding="utf-8"))["extracted"]["body"]
    reply = json.loads(body["content"][0]["text"])
    reply["lines"] = [extra.model_dump(), *[x.model_dump() for x in lines]]
    shifted = {**body, "content": [{"type": "text", "text": json.dumps(reply)}]}
    client = main.anthropic.Anthropic(
        api_key="test-key-not-real",
        http_client=httpx2.Client(transport=httpx2.MockTransport(lambda request: httpx2.Response(200, json=shifted))),
        max_retries=0,
    )
    result = extract(client, TEXT, "ET-5512.txt", EURO, PEOPLE, EXAMPLE_KEY)
    assert isinstance(result, ForAPerson)
    assert result.reasons[0] == "line 0 is not a place in the table, which has 5 rows"
