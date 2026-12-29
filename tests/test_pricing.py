"""Tests for step 8.5. The rate cards, events and October's payments are in invoice_auditor/data. Every expected
amount here is worked out by hand from the cards, as the lesson shows, never by the code under test."""

from datetime import date, datetime, timedelta

import pytest

from invoice_auditor.common import Event, Line, Money
from invoice_auditor.matching import Joined, Match, Shipment
from invoice_auditor.pricing import agreed_price, audit, load_cards, load_events, load_history, november

CARDS = load_cards()
EVENTS = load_events()
EARLY = datetime.fromisoformat("2026-11-21T09:00:00+00:00")
LATER = datetime.fromisoformat("2026-11-24T09:00:00+00:00")
CLOSED = datetime.fromisoformat("2026-12-01T00:00:00+00:00")


def key(finding):
    return (finding.line.invoice_no, finding.line.line_no)


def at(now):
    return {key(f): f for f in november(now)}


def shipment(kg=500, length=100, width=100, height=100, delivered=date(2026, 11, 5), ref="ACM-200101"):
    return Shipment(
        key=ref,
        carrier="Acme Haulage",
        customer="acme-garden-supplies",
        delivered_on=delivered,
        postcode="NG7 9ZX",
        actual_kg=kg,
        length_cm=length,
        width_cm=width,
        height_cm=height,
    )


def match(charge, amount, quantity=1, currency="GBP", **ship):
    line = Line(
        carrier="Acme Haulage",
        invoice_no="INV-1",
        line_no=1,
        invoice_date=date(2026, 11, 12),
        consignment_ref="ACM-200101",
        charge=charge,
        quantity=quantity,
        amount=Money(minor=amount, currency=currency),
        note="",
        file="f.csv",
        row=1,
        contract="c v1",
    )
    return Match(line=line, shipment=shipment(**ship))


def wait(minutes, ref="ACM-200101", start="2026-11-05T09:00:00+00:00", ids=("EV-1", "EV-2")):
    arrived = datetime.fromisoformat(start)
    common = {"consignment_ref": ref, "postcode": "NG7 9ZX", "received_time": arrived}
    return [
        Event(event_id=ids[0], kind="arrived", event_time=arrived, **common),
        Event(event_id=ids[1], kind="departed", event_time=arrived + timedelta(minutes=minutes), **common),
    ]


HAULAGE = CARDS["Acme Haulage"]


def test_the_tier_comes_from_the_chargeable_weight_not_the_actual_one():
    bulky = match("delivery", 82000, kg=610, length=240, width=120, height=180)
    agreed, steps = agreed_price(bulky, HAULAGE, [], EARLY)
    assert agreed == Money(minor=82000, currency="GBP")
    assert steps == [
        "actual 610 kg, volumetric 1037 kg (240 × 120 × 180 cm ÷ 5000): chargeable 1037 kg",
        "1037 kg is in the tier over 1000 kg up to 2000 kg: £820.00",
    ]


@pytest.mark.parametrize(("kg", "price"), [(500, 24000), (501, 29500), (2500, 110450), (2501, 145000)])
def test_a_weight_on_a_tier_bound_is_in_the_lower_tier(kg, price):
    agreed, _ = agreed_price(match("delivery", 0, kg=kg, length=10, width=10, height=10), HAULAGE, [], EARLY)
    assert agreed == Money(minor=price, currency="GBP")


def test_the_fuel_surcharge_is_a_share_of_the_agreed_delivery_never_of_what_was_billed():
    fuel = match("fuel surcharge", 13775, kg=2400, delivered=date(2026, 11, 9))
    agreed, steps = agreed_price(fuel, HAULAGE, [], EARLY)
    assert agreed == Money(minor=10493, currency="GBP")
    assert steps[1:] == [
        "the fuel surcharge for a delivery on 2026-11-09: 9.5%",
        "9.5% of £1,104.50 is 10492.75 pence, rounded half up: £104.93",
    ]


def test_the_surcharge_changes_on_its_day():
    before, _ = agreed_price(match("fuel surcharge", 0, kg=760, delivered=date(2026, 11, 15)), HAULAGE, [], EARLY)
    on, _ = agreed_price(match("fuel surcharge", 0, kg=760, delivered=date(2026, 11, 16)), HAULAGE, [], EARLY)
    assert (before.minor, on.minor) == (3686, 3492)


def test_each_card_rounds_by_its_own_rule():
    northern = CARDS["Acme Northern Freight"]
    fuel = match("fuel surcharge", 3103, kg=720, delivered=date(2026, 11, 6))
    agreed, steps = agreed_price(fuel, northern, [], EARLY)
    assert agreed == Money(minor=3102, currency="GBP")
    assert steps[-1] == "8.5% of £365.00 is 3102.5 pence, rounded half even: £31.02"
    half_up = HAULAGE.model_copy(update={"rounding": "half up", "fuel": northern.fuel, "tiers": northern.tiers})
    agreed, _ = agreed_price(match("fuel surcharge", 3103, kg=720, delivered=date(2026, 11, 6)), half_up, [], EARLY)
    assert agreed.minor == 3103


def test_detention_is_agreed_only_for_the_minutes_the_events_prove():
    agreed, steps = agreed_price(match("detention", 12000, quantity=2), HAULAGE, wait(150), EARLY)
    assert agreed == Money(minor=9000, currency="GBP")
    assert steps == [
        "waited 150 minutes in 1 visit(s), 90 beyond the free 60 a visit",
        "90 minutes at £60.00 an hour, rounded half up: £90.00",
    ]


def test_detention_is_never_agreed_beyond_the_hours_billed():
    agreed, _ = agreed_price(match("detention", 6000, quantity=1), HAULAGE, wait(300), EARLY)
    assert agreed == Money(minor=6000, currency="GBP")


def test_free_minutes_are_per_visit():
    events = wait(70) + wait(70, start="2026-11-05T12:00:00+00:00", ids=("EV-3", "EV-4"))
    agreed, steps = agreed_price(match("detention", 6000, quantity=1), HAULAGE, events, EARLY)
    assert agreed.minor == 2000 and steps[0] == "waited 140 minutes in 2 visit(s), 20 beyond the free 60 a visit"


def test_detention_waits_while_the_month_is_open_and_is_not_agreed_once_it_closes():
    arrived = wait(90)[:1]
    assert agreed_price(match("detention", 6000), HAULAGE, arrived, EARLY) == (
        None,
        ["no departure yet for ACM-200101; 2026-11 is complete when the watermark reaches 2026-12-01T00:00:00+00:00"],
    )
    agreed, steps = agreed_price(match("detention", 6000), HAULAGE, arrived, CLOSED)
    assert agreed == Money(minor=0, currency="GBP")
    assert steps == ["no departure for ACM-200101, and 2026-11 is complete"]


def test_a_fee_on_the_card_is_its_price_times_the_quantity():
    agreed, steps = agreed_price(match("tail lift", 4500, quantity=2), HAULAGE, [], EARLY)
    assert agreed.minor == 9000 and steps == ["tail lift is agreed at £45.00 × 2: £90.00"]


def test_a_fee_not_on_the_card_is_agreed_at_nothing():
    agreed, steps = agreed_price(match("pallet exchange", 2400, quantity=2), HAULAGE, [], EARLY)
    assert agreed == Money(minor=0, currency="GBP")
    assert steps == ["pallet exchange is not on the rate card AH-2026-11, so nothing was agreed for it"]


def test_a_line_in_another_currency_than_its_card_is_refused():
    with pytest.raises(ValueError) as refused:
        agreed_price(match("delivery", 100, currency="EUR"), HAULAGE, [], EARLY)
    assert str(refused.value) == "INV-1 line 1 is in EUR, and AH-2026-11 prices in GBP"


def test_a_delivery_billed_twice_over_is_refused():
    with pytest.raises(ValueError) as refused:
        agreed_price(match("delivery", 100, quantity=2), HAULAGE, [], EARLY)
    assert str(refused.value) == "INV-1 line 1: a delivery has a quantity of 1"


# November, audited


def test_every_hidden_overcharge_in_november_is_found_to_the_penny():
    found = {k: (f.status, f.difference.minor if f.difference else None) for k, f in at(LATER).items()}
    differences = {k: v for k, v in found.items() if v[0] != "agreed"}
    assert differences == {
        ("INV-8102", 1): ("overcharged", 34550),
        ("INV-8102", 2): ("overcharged", 3282),
        ("INV-8102", 5): ("overcharged", 3000),
        ("INV-8103", 2): ("overcharged", 194),
        ("NF-3301", 4): ("overcharged", 1),
        ("NF-3342", 5): ("overcharged", 2400),
        ("NF-3342", 6): ("unmatched", None),
        ("ET-5512", 4): ("overcharged", 6000),
        ("ET-5512", 5): ("overcharged", 4800),
    }
    assert len(found) == 26


def test_a_late_departure_turns_waiting_for_evidence_into_agreed():
    assert at(EARLY)[("NF-3342", 3)].status == "waiting for evidence"
    later = at(LATER)[("NF-3342", 3)]
    assert later.status == "agreed" and later.agreed == Money(minor=5500, currency="GBP")


def test_an_unagreed_fee_paid_last_month_is_still_disputed_with_the_payment_as_evidence():
    finding = at(LATER)[("NF-3342", 5)]
    assert finding.status == "overcharged" and finding.agreed == Money(minor=0, currency="GBP")
    assert finding.evidence == [
        "pallet exchange is not on the rate card ANF-2026-11, so nothing was agreed for it",
        "Acme Northern Freight billed pallet exchange on NF-3190 before, and it was paid: paying it before does not"
        " make it agreed",
    ]


def test_an_unagreed_fee_never_paid_before_has_no_payment_evidence():
    joined = Joined(matched=[match("pallet exchange", 2400, quantity=2)], unmatched=[])
    [finding] = audit(joined, CARDS, [], LATER, load_history())
    assert finding.evidence == ["pallet exchange is not on the rate card AH-2026-11, so nothing was agreed for it"]


def test_a_fee_on_the_card_that_was_paid_before_gets_no_extra_evidence():
    finding = at(LATER)[("INV-8102", 4)]
    assert finding.status == "agreed" and finding.evidence == ["tail lift is agreed at £45.00 × 1: £45.00"]


def test_an_undercharge_is_named_as_one():
    [finding] = audit(Joined(matched=[match("tail lift", 4000)], unmatched=[]), CARDS, [], LATER, [])
    assert finding.status == "undercharged" and finding.difference == Money(minor=-500, currency="GBP")


def test_an_unmatched_line_has_no_price_and_says_why():
    finding = at(LATER)[("NF-3342", 6)]
    assert (finding.agreed, finding.difference, finding.card) == (None, None, None)
    assert finding.evidence == ["no shipment matches ACM-2OO299"]


def test_a_carrier_with_no_card_is_refused():
    with pytest.raises(ValueError) as refused:
        audit(Joined(matched=[match("delivery", 100)], unmatched=[]), {}, [], LATER, [])
    assert str(refused.value) == "Acme Haulage has no rate card"


def test_every_finding_names_the_card_that_priced_it():
    cards = {f.card for f in at(LATER).values()}
    assert cards == {"AH-2026-11", "ANF-2026-11", "AET-2026-11", None}


def test_the_events_are_each_counted_once_however_often_they_were_sent():
    assert len(EVENTS) == 9


@pytest.mark.parametrize("written", ["acm 200101", "200101", "ACM-200101"])
@pytest.mark.parametrize("now", [EARLY, CLOSED])
def test_events_are_matched_by_their_normalised_reference_before_and_after_the_month_closes(written, now):
    agreed, _ = agreed_price(match("detention", 12000, quantity=2), HAULAGE, wait(150, ref=written), now)
    assert agreed == Money(minor=9000, currency="GBP")


def test_a_line_billed_in_another_currency_than_its_card_is_refused_not_priced():
    [finding] = audit(Joined(matched=[match("delivery", 64000, currency="EUR")], unmatched=[]), CARDS, [], LATER, [])
    assert (finding.status, finding.agreed, finding.difference, finding.card) == ("refused", None, None, "AH-2026-11")
    assert finding.evidence == ["billed in EUR, which Acme Haulage's contract does not allow"]


def test_a_delivery_billed_twice_over_is_refused_in_the_audit_not_raised():
    [finding] = audit(Joined(matched=[match("delivery", 100, quantity=2)], unmatched=[]), CARDS, [], LATER, [])
    assert finding.status == "refused"
    assert finding.evidence == ["INV-1 line 1: a delivery has a quantity of 1"]


def test_a_fuel_surcharge_before_the_first_fuel_day_is_refused_and_the_rest_is_audited():
    early = match("fuel surcharge", 3000, delivered=date(2026, 11, 1))
    joined = Joined(matched=[early, match("tail lift", 4500)], unmatched=[])
    first, second = audit(joined, CARDS, [], LATER, [])
    assert first.status == "refused"
    assert first.evidence == ["no fuel surcharge on Acme Haulage's card AH-2026-11 for 2026-11-01"]
    assert second.status == "agreed"


def test_an_unmatched_line_in_another_currency_than_its_card_is_refused():
    euro = match("delivery", 64000, currency="EUR").line
    [finding] = audit(Joined(matched=[], unmatched=[euro]), CARDS, [], LATER, [])
    assert finding.status == "refused" and finding.card == "AH-2026-11"
    assert finding.evidence == ["billed in EUR, which Acme Haulage's contract does not allow"]
