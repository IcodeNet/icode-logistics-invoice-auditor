"""Step 8.5: every line priced by its carrier's rate card, and every difference explained to the penny.

Step 8.4 gives each line with the shipment it bills. This step prices it as Module 2 does: the chargeable weight from
the actual weight and the volume, the tier for that weight, the fuel surcharge for the delivery date, each card's own
rounding rule, and the agreed fees. Detention is agreed only for the minutes the delivery events prove, as step 5.5
proves them, and waits while the month can still receive late events. A fee that is not on the card is never agreed,
whatever was paid before. Every finding carries the steps a finance team can check. Everything is invented.

Run it with `python -m invoice_auditor.pricing`.
"""

import json
import math
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from invoice_auditor.common import Currency, Event, Line, Money, Rounding, bounds, normalise_ref, round_minor, to_money
from invoice_auditor.matching import Joined, Match, Shipment, join_lines, latest_shipments, load_updates, november_lines

HERE = Path(__file__).parent / "data"
Status = Literal["agreed", "overcharged", "undercharged", "waiting for evidence", "unmatched", "refused"]


class Tier(BaseModel):
    """Chargeable weights over `over_kg`, up to and including `up_to_kg` (None: no upper bound)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    over_kg: int
    up_to_kg: int | None
    price: str


class Fuel(BaseModel):
    """A fuel surcharge, a percentage of the delivery price, for deliveries from `from_day`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    from_day: date
    percent: Decimal


class Detention(BaseModel):
    """What a driver's wait costs: `per_hour`, by the minute, beyond `free_minutes` a visit."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    per_hour: str
    free_minutes: int


class RateCard(BaseModel):
    """One carrier's rate card."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    carrier: str
    version: str
    currency: Currency
    rounding: Rounding
    volumetric_divisor: int
    tiers: list[Tier]
    fuel: list[Fuel]
    fees: dict[str, str]
    detention: Detention


class Paid(BaseModel):
    """A line acme-logistics paid before the auditor existed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    carrier: str
    invoice_no: str
    charge: str
    amount: str
    currency: Currency


class Finding(BaseModel):
    """One line, what was agreed for it, and why."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    line: Line
    status: Status
    billed: Money
    # None while the evidence is not in, and for a line that matches no shipment.
    agreed: Money | None
    # Billed minus agreed: above zero is an overcharge, below zero an undercharge. None when agreed is None.
    difference: Money | None
    # The card's version that priced the line, or None.
    card: str | None
    # Each step to the agreed price, and anything else a person should know, in words a finance team can check.
    evidence: list[str]


def load_cards(path: Path = HERE / "rate_cards.json") -> dict[str, RateCard]:
    """Each carrier's card, by carrier."""
    cards = [RateCard.model_validate(card) for card in json.loads(path.read_text(encoding="utf-8"))["cards"]]
    return {card.carrier: card for card in cards}


def load_history(path: Path = HERE / "history.json") -> list[Paid]:
    """What was paid in October, before the auditor."""
    return [Paid.model_validate(paid) for paid in json.loads(path.read_text(encoding="utf-8"))["paid"]]


def load_events(path: Path = HERE / "topic.jsonl") -> list[Event]:
    """Every event in the stream, once each, as step 8.2's store keeps them."""
    events: dict[str, Event] = {}
    for text in path.read_text(encoding="utf-8").splitlines():
        event = Event.model_validate_json(text)
        events.setdefault(event.event_id, event)
    return list(events.values())


def bound(tier: Tier) -> str:
    """A tier's bounds as a person reads them: "over 250 kg up to 500 kg", or "over 2000 kg"."""
    return f"over {tier.over_kg} kg" + ("" if tier.up_to_kg is None else f" up to {tier.up_to_kg} kg")


def tier_for(card: RateCard, kg: int) -> Tier:
    """The tier that prices `kg`, as in step 2.4."""
    for tier in card.tiers:
        if tier.over_kg < kg and (tier.up_to_kg is None or kg <= tier.up_to_kg):
            return tier
    raise ValueError(f"no tier of {card.carrier}'s card {card.version} prices {kg} kg")


def fuel_percent(card: RateCard, delivered_on: date) -> Decimal:
    """The surcharge with the latest `from_day` on or before the delivery, as in step 2.4."""
    earlier = [fuel for fuel in card.fuel if fuel.from_day <= delivered_on]
    if not earlier:
        raise ValueError(f"no fuel surcharge on {card.carrier}'s card {card.version} for {delivered_on.isoformat()}")
    return max(earlier, key=lambda fuel: fuel.from_day).percent


def chargeable_kg(shipment: Shipment, card: RateCard) -> tuple[int, str]:
    """The chargeable weight, as in step 2.3, and the step that explains it."""
    volume = shipment.length_cm * shipment.width_cm * shipment.height_cm
    volumetric = math.ceil(Decimal(volume) / card.volumetric_divisor)
    chargeable = max(shipment.actual_kg, volumetric)
    return chargeable, (
        f"actual {shipment.actual_kg} kg, volumetric {volumetric} kg ({shipment.length_cm} × {shipment.width_cm} ×"
        f" {shipment.height_cm} cm ÷ {card.volumetric_divisor}): chargeable {chargeable} kg"
    )


def visits(events: list[Event], ref: str, postcode: str) -> list[tuple[datetime, datetime | None]]:
    """Every visit of a consignment at its delivery postcode, as step 5.5 finds them, whatever order the events are
    in: each arrival, and the departure that ends it if the next move (arrival or departure, by event time then id)
    is a departure, or None. Signatures play no part. An event's reference is normalised (step 3.2) before it is
    compared with the shipment's key, because handsets write it many ways."""
    moves = sorted(
        (event for event in events if normalise_ref(event.consignment_ref) == ref and event.postcode == postcode),
        key=lambda event: (event.event_time, event.event_id),
    )
    moves = [event for event in moves if event.kind in ("arrived", "departed")]
    found: list[tuple[datetime, datetime | None]] = []
    for place, event in enumerate(moves):
        if event.kind == "arrived":
            following = moves[place + 1] if place + 1 < len(moves) else None
            departed = following.event_time if following and following.kind == "departed" else None
            found.append((event.event_time, departed))
    return found


def agreed_price(
    match: Match, card: RateCard, events: list[Event], watermark: datetime
) -> tuple[Money | None, list[str]]:
    """The price `card` agrees for the matched line, and each step to it, or None while the events cannot prove it.

    A line in another currency than the card's raises ValueError: "<invoice_no> line <line_no> is in <currency>, and
    <card version> prices in <card currency>". Prices are written as Money prints them, such as £412.50. By charge:

    - "delivery" (quantity 1): two steps, the second step of `chargeable_kg`, then "<kg> kg is in the tier
      <bound>: <price>".
    - "fuel surcharge" (quantity 1): the percentage for the delivery date of the agreed delivery price for the same
      chargeable weight, never of what was billed, rounded by the card's rule. Three steps: `chargeable_kg`'s, "the
      fuel surcharge for a delivery on <YYYY-MM-DD>: <percent>%", then "<percent>% of <price> is <exact> pence,
      rounded <rule>: <agreed>".
    - "detention": the consignment's `visits` at the shipment's postcode. When there is none, or one has no departure,
      the wait is not proven: while the month of the delivery is open (its end, from `bounds`, after `watermark`),
      return None with "no departure yet for <key>; <YYYY-MM> is complete when the watermark reaches <end>"; once it
      is complete, nothing is agreed: £0.00 with "no departure for <key>, and <YYYY-MM> is complete". Otherwise the
      minutes beyond the card's free minutes, per visit, added up, but never more than the hours billed (`quantity`
      × 60), at the card's price an hour, rounded by its rule. Two steps: "waited <minutes> minutes in <n> visit(s),
      <beyond> beyond the free <free> a visit", then "<charged> minutes at <per_hour> an hour, rounded <rule>:
      <agreed>". <end> is written with `isoformat()`.
    - a fee on the card: its price × quantity, one step: "<charge> is agreed at <price> × <quantity>: <agreed>".
    - any other charge: £0.00, one step: "<charge> is not on the rate card <version>, so nothing was agreed for it".

    A delivery or fuel surcharge with a quantity other than 1 raises ValueError: "<invoice_no> line <line_no>: a
    <charge> has a quantity of 1".
    """
    line, shipment = match.line, match.shipment
    currency = card.currency
    if line.amount.currency != currency:
        raise ValueError(
            f"{line.invoice_no} line {line.line_no} is in {line.amount.currency}, and {card.version} prices in"
            f" {currency}"
        )
    if line.charge in ("delivery", "fuel surcharge"):
        if line.quantity != 1:
            raise ValueError(f"{line.invoice_no} line {line.line_no}: a {line.charge} has a quantity of 1")
        kg, weighed = chargeable_kg(shipment, card)
        tier = tier_for(card, kg)
        delivery = to_money(tier.price, currency)
        if line.charge == "delivery":
            return delivery, [weighed, f"{kg} kg is in the tier {bound(tier)}: {delivery}"]
        percent = fuel_percent(card, shipment.delivered_on)
        exact = Decimal(delivery.minor) * percent / 100
        agreed = Money(minor=round_minor(exact, card.rounding), currency=currency)
        return agreed, [
            weighed,
            f"the fuel surcharge for a delivery on {shipment.delivered_on.isoformat()}: {percent}%",
            f"{percent}% of {delivery} is {exact} pence, rounded {card.rounding}: {agreed}",
        ]
    if line.charge == "detention":
        found = visits(events, shipment.key, shipment.postcode)
        month = shipment.delivered_on.isoformat()[:7]
        end = bounds(month)[1]
        if not found or any(departed is None for _, departed in found):
            if end > watermark:
                return None, [
                    f"no departure yet for {shipment.key}; {month} is complete when the watermark reaches"
                    f" {end.isoformat()}"
                ]
            return Money(minor=0, currency=currency), [f"no departure for {shipment.key}, and {month} is complete"]
        waits = [int((departed - arrived).total_seconds() // 60) for arrived, departed in found if departed]
        free = card.detention.free_minutes
        beyond = sum(max(0, wait - free) for wait in waits)
        charged = min(beyond, line.quantity * 60)
        per_hour = to_money(card.detention.per_hour, currency)
        agreed = Money(minor=round_minor(Decimal(per_hour.minor * charged) / 60, card.rounding), currency=currency)
        return agreed, [
            f"waited {sum(waits)} minutes in {len(waits)} visit(s), {beyond} beyond the free {free} a visit",
            f"{charged} minutes at {per_hour} an hour, rounded {card.rounding}: {agreed}",
        ]
    if line.charge in card.fees:
        price = to_money(card.fees[line.charge], currency)
        agreed = Money(minor=price.minor * line.quantity, currency=currency)
        return agreed, [f"{line.charge} is agreed at {price} × {line.quantity}: {agreed}"]
    return Money(minor=0, currency=currency), [
        f"{line.charge} is not on the rate card {card.version}, so nothing was agreed for it"
    ]


def refused(line: Line, card: RateCard | None, reason: str) -> Finding:
    """A line refused before it is priced, with the reason as its one line of evidence."""
    return Finding(
        line=line,
        status="refused",
        billed=line.amount,
        agreed=None,
        difference=None,
        card=card.version if card else None,
        evidence=[reason],
    )


def audit(
    joined: Joined, cards: dict[str, RateCard], events: list[Event], watermark: datetime, history: list[Paid]
) -> list[Finding]:
    """One finding per line: the matched lines first, in order, then the unmatched ones.

    - A matched line is priced by its carrier's card with `agreed_price`; a carrier with no card raises ValueError:
      "<carrier> has no rate card". Its status is "waiting for evidence" when the price is None, otherwise
      "overcharged" when billed is above agreed, "undercharged" when below, and "agreed" when the same.
    - A charge that is not on the card and that `history` shows was paid before, for the same carrier and charge,
      gets one more line of evidence: "<carrier> billed <charge> on <invoice_no> before, and it was paid: paying it
      before does not make it agreed", one per invoice in the order of `history`. What was paid before never changes
      what is agreed.
    - A line, matched or not, billed in another currency than its carrier's card is `refused` before it is priced or
      matched, as step 7.2 refuses one: "billed in <currency>, which <carrier>'s contract does not allow". Nothing is
      converted to make it fit.
    - A matched line that `agreed_price` cannot price (a delivery or fuel surcharge with a quantity other than 1, a
      delivery before the card's first fuel surcharge, a weight no tier prices) is `refused` with the error's own
      message, so one odd row never stops the month's audit.
    - Any other unmatched line is "unmatched", with no card, no agreed price and one line of evidence: "no shipment
      matches <consignment_ref>".
    """
    findings: list[Finding] = []
    for match in joined.matched:
        line = match.line
        card = cards.get(line.carrier)
        if card is None:
            raise ValueError(f"{line.carrier} has no rate card")
        if line.amount.currency != card.currency:
            reason = f"billed in {line.amount.currency}, which {line.carrier}'s contract does not allow"
            findings.append(refused(line, card, reason))
            continue
        try:
            agreed, evidence = agreed_price(match, card, events, watermark)
        except ValueError as problem:
            findings.append(refused(line, card, str(problem)))
            continue
        if line.charge not in ("delivery", "fuel surcharge", "detention") and line.charge not in card.fees:
            evidence += [
                f"{line.carrier} billed {line.charge} on {paid.invoice_no} before, and it was paid: paying it before"
                " does not make it agreed"
                for paid in history
                if paid.carrier == line.carrier and paid.charge == line.charge
            ]
        status: Status
        difference = None
        if agreed is None:
            status = "waiting for evidence"
        else:
            difference = Money(minor=line.amount.minor - agreed.minor, currency=agreed.currency)
            status = "overcharged" if difference.minor > 0 else "undercharged" if difference.minor < 0 else "agreed"
        findings.append(
            Finding(
                line=line,
                status=status,
                billed=line.amount,
                agreed=agreed,
                difference=difference,
                card=card.version,
                evidence=evidence,
            )
        )
    for line in joined.unmatched:
        card = cards.get(line.carrier)
        if card is not None and line.amount.currency != card.currency:
            reason = f"billed in {line.amount.currency}, which {line.carrier}'s contract does not allow"
            findings.append(refused(line, card, reason))
            continue
        findings.append(
            Finding(
                line=line,
                status="unmatched",
                billed=line.amount,
                agreed=None,
                difference=None,
                card=None,
                evidence=[f"no shipment matches {line.consignment_ref}"],
            )
        )
    return findings


def november(now: datetime, lateness_hours: int = 96) -> list[Finding]:
    """Every November line audited at `now`, with the events received by then and the watermark `now` minus the
    events' lateness limit (step 5.3)."""
    events = [event for event in load_events() if event.received_time <= now]
    joined = join_lines(november_lines(), latest_shipments(load_updates()))
    return audit(joined, load_cards(), events, now - timedelta(hours=lateness_hours), load_history())


if __name__ == "__main__":
    for text in ("2026-11-21T09:00:00+00:00", "2026-11-24T09:00:00+00:00"):
        print(f"At {text}:")
        for finding in november(datetime.fromisoformat(text)):
            if finding.status != "agreed":
                line = finding.line
                print(
                    f"    {line.carrier} {line.invoice_no} line {line.line_no} {line.charge}: {finding.status},"
                    f" billed {finding.billed}, agreed {finding.agreed}, difference {finding.difference}"
                )
                for step in finding.evidence:
                    print(f"        {step}")
