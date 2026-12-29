"""Tests for step 8.7. The findings are step 8.5's on 24 November; the model is played by dispute_replies.json, so no
call leaves this computer."""

import json
from datetime import datetime
from functools import cache

import pytest

from invoice_auditor.common import EXAMPLE_KEY, PHONE_PLACEHOLDER, pseudonym
from invoice_auditor.dispute import (
    Approval,
    draft_dispute,
    draft_problems,
    load_people,
    model_input,
    recorded_client,
    send,
)
from invoice_auditor.pricing import november

PEOPLE = load_people()
FINDINGS = november(datetime.fromisoformat("2026-11-24T09:00:00+00:00"))


@cache
def haulage():
    """What the model is sent for Acme Haulage's dispute: built once, when a test first needs it."""
    return model_input(FINDINGS, "Acme Haulage", PEOPLE, EXAMPLE_KEY)


def drafted(name):
    client, requests = recorded_client(name)
    return draft_dispute(client, haulage(), PEOPLE), requests


def test_the_note_is_sent_with_the_driver_as_a_pseudonym_and_no_phone_number():
    line_5 = haulage()["lines"][2]
    assert (line_5["invoice_no"], line_5["line_no"]) == ("INV-8102", 5)
    assert line_5["note"] == (
        f"Driver [{pseudonym('Priya Lakhani', EXAMPLE_KEY)}] waited at the gate; call her on {PHONE_PLACEHOLDER}"
    )


def test_the_pseudonym_is_keyed_so_it_cannot_be_rebuilt_without_the_key():
    assert pseudonym("Priya Lakhani", EXAMPLE_KEY) != pseudonym("Priya Lakhani", b"another key")


def test_a_register_with_another_key_gives_other_pseudonyms_in_the_model_input():
    other = model_input(FINDINGS, "Acme Haulage", PEOPLE, b"another key")
    assert other["lines"][2]["note"] != haulage()["lines"][2]["note"]
    assert "Lakhani" not in other["lines"][2]["note"]


def test_the_model_is_sent_only_the_overcharged_lines_and_no_person():
    sent = haulage()
    assert [(x["invoice_no"], x["line_no"], x["difference"]) for x in sent["lines"]] == [
        ("INV-8102", 1, "£345.50"),
        ("INV-8102", 2, "£32.82"),
        ("INV-8102", 5, "£30.00"),
        ("INV-8103", 2, "£1.94"),
    ]
    assert sent["carrier"] == "Acme Haulage" and sent["total"] == "£410.26"
    assert set(sent["lines"][0]) == {
        "invoice_no",
        "line_no",
        "consignment_ref",
        "charge",
        "billed",
        "agreed",
        "difference",
        "evidence",
        "note",
    }
    text = json.dumps(sent)
    assert "Lakhani" not in text and "900218" not in text and "acme-haulage-2026-11.csv" not in text


def test_what_leaves_for_the_model_holds_no_person():
    _, requests = drafted("dispute")
    [request] = requests
    body = request.content.decode("utf-8")
    assert "Lakhani" not in body and "07700" not in body
    assert json.loads(json.loads(body)["messages"][0]["content"]) == haulage()


def test_a_carrier_with_nothing_to_dispute_is_refused():
    with pytest.raises(ValueError) as refused:
        model_input([f for f in FINDINGS if f.status == "agreed"], "Acme Haulage", PEOPLE, EXAMPLE_KEY)
    assert str(refused.value) == "Acme Haulage has nothing to dispute"


def test_a_good_draft_has_no_problems():
    draft, _ = drafted("dispute")
    assert draft.problems == [] and draft.carrier == "Acme Haulage"


def test_a_draft_that_names_a_driver_is_stopped_without_repeating_the_name():
    draft, _ = drafted("names_driver")
    assert draft.problems == ["the draft names a person in the register"]


def test_a_draft_that_leaves_out_a_line_is_stopped():
    draft, _ = drafted("misses_a_line")
    assert draft.problems == [
        "the draft does not give INV-8103 line 2 with its difference, £1.94",
        "the draft does not ask for the total, £410.26",
    ]


@pytest.mark.parametrize("who", ["priya lakhani", "LAKHANI", "Priya"])
def test_a_phone_number_and_any_mention_of_a_person_are_problems(who):
    text = f"INV-8102 line 1 £345.50\nCall {who} on 07700 900218.\nPlease send a credit note for £410.26."
    problems = draft_problems(text, {"lines": [haulage()["lines"][0]], "total": "£410.26"}, PEOPLE)
    assert problems == ["the draft names a person in the register", "the draft holds a UK mobile number"]


def test_a_line_and_its_difference_on_different_rows_are_not_a_dispute_of_it():
    text = "INV-8102 line 1 is wrong.\nWe dispute £345.50.\nPlease send a credit note for £410.26."
    problems = draft_problems(text, {"lines": [haulage()["lines"][0]], "total": "£410.26"}, PEOPLE)
    assert problems == ["the draft does not give INV-8102 line 1 with its difference, £345.50"]


def test_nothing_is_sent_without_a_named_approval():
    draft, _ = drafted("dispute")
    outbox = []
    for approval in (None, Approval(by="  ", sha256=draft.sha256)):
        with pytest.raises(ValueError) as refused:
            send(draft, approval, outbox)
        assert str(refused.value) == "not sent: nobody has approved it"
    assert outbox == []


def test_an_approval_of_another_text_does_not_send_this_one():
    draft, _ = drafted("dispute")
    other, _ = drafted("misses_a_line")
    with pytest.raises(ValueError) as refused:
        send(draft, Approval(by="Accounts payable lead", sha256=other.sha256), [])
    assert str(refused.value) == "not sent: the approval is for another text"


def test_a_draft_with_problems_is_never_sent_even_when_approved():
    draft, _ = drafted("names_driver")
    outbox = []
    with pytest.raises(ValueError) as refused:
        send(draft, Approval(by="Accounts payable lead", sha256=draft.sha256), outbox)
    assert str(refused.value) == "not sent: the draft names a person in the register" and outbox == []


def test_an_approved_draft_is_sent_once_with_who_approved_it():
    draft, _ = drafted("dispute")
    outbox = []
    sent = send(draft, Approval(by="Accounts payable lead", sha256=draft.sha256), outbox)
    assert outbox == [sent] and sent.approved_by == "Accounts payable lead" and sent.text == draft.text


def test_a_name_or_number_in_the_charge_or_the_evidence_is_redacted_too():
    finding = next(f for f in FINDINGS if (f.line.invoice_no, f.line.line_no) == ("INV-8102", 1))
    line = finding.line.model_copy(update={"charge": "delivery for Dee Marsh"})
    named = finding.model_copy(update={"line": line, "evidence": [*finding.evidence, "call 07700 900218"]})
    sent = model_input([named], "Acme Haulage", PEOPLE, EXAMPLE_KEY)
    text = json.dumps(sent)
    assert "Marsh" not in text and "900218" not in text
    assert sent["lines"][0]["charge"] == f"delivery for [{pseudonym('Dee Marsh', EXAMPLE_KEY)}]"
    assert sent["lines"][0]["evidence"][-1] == f"call {PHONE_PLACEHOLDER}"


def test_line_1_is_not_found_in_line_10():
    one = {**haulage()["lines"][0], "difference": "£5.00"}
    text = "INV-8102 line 10, a difference of £5.00\nPlease send a credit note for £5.00."
    problems = draft_problems(text, {"lines": [one], "total": "£5.00"}, PEOPLE)
    assert problems == ["the draft does not give INV-8102 line 1 with its difference, £5.00"]


@pytest.mark.parametrize(
    "number", ["07700 900218", "07700-900218", "+44 (0)7700 900218", "(07700) 900218", "+447700900218"]
)
def test_every_way_of_writing_a_uk_mobile_number_is_removed_before_the_model(number):
    finding = next(f for f in FINDINGS if (f.line.invoice_no, f.line.line_no) == ("INV-8102", 5))
    noted = finding.model_copy(update={"line": finding.line.model_copy(update={"note": f"call {number}"})})
    sent = model_input([noted], "Acme Haulage", PEOPLE, EXAMPLE_KEY)
    assert sent["lines"][0]["note"] == f"call {PHONE_PLACEHOLDER}"


def test_the_invoice_number_is_redacted_too():
    finding = next(f for f in FINDINGS if (f.line.invoice_no, f.line.line_no) == ("INV-8102", 1))
    line = finding.line.model_copy(update={"invoice_no": "INV-8102 Priya Lakhani 07700 900218"})
    sent = model_input([finding.model_copy(update={"line": line})], "Acme Haulage", PEOPLE, EXAMPLE_KEY)
    assert "Lakhani" not in sent["lines"][0]["invoice_no"] and "900218" not in sent["lines"][0]["invoice_no"]


def test_a_full_name_wins_over_another_persons_first_name():
    from invoice_auditor.common import redact

    people = ["Tom Reed", "Tom Smith"]
    assert redact("Tom Smith signed", people, EXAMPLE_KEY) == f"[{pseudonym('Tom Smith', EXAMPLE_KEY)}] signed"


def test_the_total_is_the_amount_the_credit_note_row_asks_for():
    one = {**haulage()["lines"][0], "difference": "£30.00"}
    sent = {"lines": [one], "total": "£30.00"}
    good = "INV-8102 line 1, a difference of £30.00\nPlease send a credit note for £30.00."
    assert draft_problems(good, sent, PEOPLE) == []
    asks_more = "INV-8102 line 1, a difference of £30.00\nPlease send a credit note for £130.00."
    assert draft_problems(asks_more, sent, PEOPLE) == ["the draft does not ask for the total, £30.00"]
    two = "INV-8102 line 1, a difference of £30.00\nPlease send a credit note for £30.00 and £100.00."
    assert draft_problems(two, sent, PEOPLE) == ["the draft does not ask for the total, £30.00"]


def test_a_mobile_number_broken_over_two_lines_is_removed():
    finding = next(f for f in FINDINGS if (f.line.invoice_no, f.line.line_no) == ("INV-8102", 5))
    noted = finding.model_copy(update={"line": finding.line.model_copy(update={"note": "call 07700\n900218"})})
    assert model_input([noted], "Acme Haulage", PEOPLE, EXAMPLE_KEY)["lines"][0]["note"] == f"call {PHONE_PLACEHOLDER}"
