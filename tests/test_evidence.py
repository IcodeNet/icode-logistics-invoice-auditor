"""Tests for step 8.8. The golden set is golden.json, written by hand; the criteria are step 8.1's. Every model is
played by recorded replies."""

from decimal import Decimal

import pytest

from invoice_auditor.brief import load_criteria
from invoice_auditor.dispute import load_people
from invoice_auditor.evidence import Record, evidence, handover_note, load_cases, measure, run_golden
from invoice_auditor.pricing import load_cards, load_history

CASES = load_cases()
CARDS = load_cards()
HISTORY = load_history()
PEOPLE = load_people()
CRITERIA = load_criteria()


def record(case, expected, found, out_of_contract=False):
    return Record(
        case=case,
        out_of_contract=out_of_contract,
        expected_status=expected[0],
        expected_difference_minor=expected[1],
        found_status=found[0],
        found_difference_minor=found[1],
    )


def test_the_golden_set_holds_hidden_overcharges_and_right_lines():
    statuses = [case.expected_status for case in CASES]
    assert statuses.count("overcharged") == 7 and statuses.count("agreed") == 6
    assert statuses.count("refused") == 1 and statuses.count("undercharged") == 1
    assert all(case.why for case in CASES)


def test_every_golden_case_is_judged_as_a_person_judged_it():
    records = run_golden(CASES, CARDS, HISTORY)
    assert [(r.found_status, r.found_difference_minor) for r in records] == [
        (r.expected_status, r.expected_difference_minor) for r in records
    ]


def test_the_expected_answers_come_from_the_case_not_from_the_auditor():
    # A card whose surcharge never drops to 9.0% prices G04 at 9.5%: the auditor is wrong, and the record says so.
    haulage = CARDS["Acme Haulage"]
    broken = {**CARDS, "Acme Haulage": haulage.model_copy(update={"fuel": haulage.fuel[:1]})}
    g04 = next(r for r in run_golden(CASES, broken, HISTORY) if r.case == "G04")
    assert (g04.expected_status, g04.expected_difference_minor) == ("overcharged", 228)
    assert (g04.found_status, g04.found_difference_minor) == ("agreed", 0)


def test_a_wrong_card_fails_the_measure():
    northern = CARDS["Acme Northern Freight"]
    broken = {**CARDS, "Acme Northern Freight": northern.model_copy(update={"rounding": "half up"})}
    measured = measure(run_golden(CASES, broken, HISTORY), None, None, PEOPLE)
    assert measured["overcharges_found"] == Decimal(6) / Decimal(7)


def test_the_six_numbers_of_the_brief_from_the_records():
    records = [
        record("A", ("overcharged", 100), ("overcharged", 100)),
        record("B", ("overcharged", 100), ("overcharged", 90)),
        record("C", ("overcharged", 100), ("agreed", 0)),
        record("D", ("overcharged", 50), ("overcharged", 50), out_of_contract=True),
        record("E", ("overcharged", 50), ("agreed", 0), out_of_contract=True),
        record("F", ("agreed", 0), ("agreed", 0)),
        record("G", ("agreed", 0), ("overcharged", 10)),
        record("H", ("agreed", 0), ("waiting for evidence", None)),
        record("I", ("agreed", 0), ("agreed", 0)),
        record("J", ("overcharged", 70), ("waiting for evidence", None)),
    ]
    measured = measure(records, None, None, PEOPLE)
    assert measured == {
        "overcharges_found": Decimal(3) / Decimal(6),
        "found_to_the_penny": Decimal(2) / Decimal(3),
        "false_disputes": Decimal(1) / Decimal(4),
        "out_of_contract_approved": Decimal(1),
        "unexplained_pence": None,
        "personal_data_to_model": None,
    }


def test_nothing_to_measure_is_not_measured():
    measured = measure([record("F", ("agreed", 0), ("agreed", 0))], None, None, PEOPLE)
    assert measured["overcharges_found"] is None and measured["found_to_the_penny"] is None
    assert measured["false_disputes"] == 0


def test_every_name_and_phone_number_sent_to_a_model_is_counted():
    sent = ['{"note": "Priya Lakhani, 07700 900218"}', "sam okafor and SAM OKAFOR", "Okafor", "Marshall signed"]
    assert measure([], None, sent, PEOPLE)["personal_data_to_model"] == 5
    assert measure([], None, [], PEOPLE)["personal_data_to_model"] == 0


def test_unexplained_pence_over_and_under_do_not_cancel():
    from invoice_auditor.common import Money
    from invoice_auditor.report import FinanceReport, Section

    def section(minor):
        return Section(
            carrier="c",
            month="2026-11",
            currency="GBP",
            groups=[],
            control=Money(minor=0, currency="GBP"),
            unexplained=Money(minor=minor, currency="GBP"),
        )

    two = FinanceReport(sections=[section(4500), section(-4500)], lines=[], held=[], quarantined=[], warnings=[])
    assert measure([], two, None, PEOPLE)["unexplained_pence"] == 9000


def test_november_meets_every_criterion_and_is_ready_to_hand_over():
    records, measured = evidence()
    assert measured == {
        "overcharges_found": 1,
        "found_to_the_penny": 1,
        "false_disputes": 0,
        "out_of_contract_approved": 0,
        "unexplained_pence": 0,
        "personal_data_to_model": 0,
    }
    note = handover_note(CRITERIA, measured, records)
    assert note == [
        "Ready to hand over",
        "Measured on 15 golden lines, 7 with a hidden overcharge, on November 2026's report, and on every request"
        " sent to a model.",
        "Not shown here: how the auditor runs on acme-logistics' own computers (course 7), and lines unlike any in"
        " the golden set.",
    ]


@pytest.mark.parametrize("found", [("agreed", 0), ("overcharged", 227)])
def test_the_note_names_each_case_the_auditor_got_wrong(found):
    records = [record("G04", ("overcharged", 228), found), record("G01", ("agreed", 0), ("agreed", 0))]
    measured = measure(records, None, None, PEOPLE)
    note = handover_note(CRITERIA, measured, records)
    assert note[0] == "Not ready to hand over"
    assert f"G04: expected overcharged by 228 pence, found {found[0]} by {found[1]} pence" in note
    assert not any(line.startswith("G01") for line in note)
    assert any(line.startswith("Measured on 2 golden lines, 1 with a hidden overcharge") for line in note)


def test_a_case_with_no_difference_found_says_no():
    records = [record("G05", ("overcharged", 2500), ("waiting for evidence", None))]
    note = handover_note(CRITERIA, measure(records, None, None, PEOPLE), records)
    assert "G05: expected overcharged by 2500 pence, found waiting for evidence by no pence" in note


def test_what_a_model_reads_is_scanned_decoded_not_as_escaped_json():
    import json

    import httpx2

    from invoice_auditor.evidence import request_texts

    note = {"lines": [{"note": "call 07700\t900218"}]}
    body = {"system": "s", "messages": [{"role": "user", "content": json.dumps(note)}]}
    request = httpx2.Request("POST", "https://model.example/v1/messages", json=body)
    sent = request_texts([request])
    assert measure([], None, sent, PEOPLE)["personal_data_to_model"] == 1


def test_a_wrong_golden_case_that_no_number_counts_still_fails_the_gate():
    # A fee agreed a penny high turns G06's tail lift into an undercharge: no share or gate counts it.
    haulage = CARDS["Acme Haulage"]
    dearer = {**CARDS, "Acme Haulage": haulage.model_copy(update={"fees": {**haulage.fees, "tail lift": "45.01"}})}
    records = run_golden(CASES, dearer, HISTORY)
    measured = measure(records, None, [], PEOPLE)
    note = handover_note(CRITERIA, {**measured, "unexplained_pence": Decimal(0)}, records)
    assert note[0] == "Not ready to hand over"
    assert "G06: expected agreed by 0 pence, found undercharged by -1 pence" in note


def test_a_refused_golden_case_judged_unmatched_fails_the_gate():
    records = [record("G14", ("refused", None), ("unmatched", None))]
    measured = {
        name: Decimal(1) if name in ("overcharges_found", "found_to_the_penny") else Decimal(0)
        for name in (
            "overcharges_found",
            "found_to_the_penny",
            "false_disputes",
            "out_of_contract_approved",
            "unexplained_pence",
            "personal_data_to_model",
        )
    }
    note = handover_note(CRITERIA, measured, records)
    assert note[0] == "Not ready to hand over"
    assert "G14: expected refused by no pence, found unmatched by no pence" in note


@pytest.mark.parametrize(
    "number", ["0161 496 0000", "07700-900218", "+44 (0)7700 900218", "(07700) 900218", "07700900218"]
)
def test_a_long_number_is_counted_whatever_its_format_without_step_7_3s_pattern(number):
    assert measure([], None, [f"call {number}"], PEOPLE)["personal_data_to_model"] == 1


def test_amounts_dates_and_references_are_not_long_numbers():
    sent = ["£1,450.00 on 2026-11-09 for ACM-200103, 10492.75 pence, INV-8102 line 1"]
    assert measure([], None, sent, PEOPLE)["personal_data_to_model"] == 0


def test_the_system_prompt_is_read_too():
    import json

    import httpx2

    from invoice_auditor.evidence import request_texts

    body = {"system": "Ring 07700 900218 with questions.", "messages": [{"role": "user", "content": "hello"}]}
    request = httpx2.Request("POST", "https://model.example/v1/messages", json=body)
    assert measure([], None, request_texts([request]), PEOPLE)["personal_data_to_model"] == 1
    assert json.loads(request.content)["system"]


def test_the_pack_drafts_a_dispute_for_every_carrier_with_an_overcharge():
    from invoice_auditor.evidence import DISPUTE_REPLIES

    assert set(DISPUTE_REPLIES) == {"Acme Haulage", "Acme Northern Freight", "Acme Euro Transport"}


def test_the_pack_sends_a_dispute_for_every_carrier_with_an_overcharge_to_the_scan(monkeypatch):
    from invoice_auditor import evidence as main

    asked = []
    real = main.dispute_client

    def recording(*names):
        asked.extend(names)
        return real(*names)

    monkeypatch.setattr(main, "dispute_client", recording)
    main.evidence()
    assert sorted(asked) == ["dispute", "dispute_euro", "dispute_northern"]


@pytest.mark.parametrize("value", ['"441614960000"', "441614960000"])
def test_a_number_sent_as_a_number_or_as_text_is_counted(value):
    import httpx2

    from invoice_auditor.evidence import request_texts

    body = {"system": "", "messages": [{"role": "user", "content": '{"call": ' + value + "}"}]}
    request = httpx2.Request("POST", "https://model.example/v1/messages", json=body)
    assert measure([], None, request_texts([request]), PEOPLE)["personal_data_to_model"] == 1


@pytest.mark.parametrize("number", ["07700\n900218", "07700.900123", "07700\r\n900218"])
def test_a_number_broken_over_lines_or_with_full_stops_is_counted(number):
    assert measure([], None, [f"call {number}"], PEOPLE)["personal_data_to_model"] == 1
