"""Tests for step 8.1. The criteria come from criteria.json; nothing here calls a model or reads a carrier's file."""

from decimal import Decimal

import pytest

from invoice_auditor.brief import METRICS, Criteria, Criterion, criteria_problems, load_criteria, sign_off, verdicts

CRITERIA = load_criteria()


def with_criterion(metric, target, owner="Head of Finance, acme-logistics"):
    new = Criterion(metric=metric, target=Decimal(target), owner=owner, reason="agreed in a test")
    kept = [c for c in CRITERIA.criteria if c.metric != metric]
    return Criteria(criteria=[*kept, new])


def all_met():
    return {c.metric: c.target for c in CRITERIA.criteria}


def test_acme_logistics_criteria_can_be_signed_against():
    assert criteria_problems(CRITERIA) == []
    assert [c.metric for c in CRITERIA.criteria] == list(METRICS)


def test_every_criterion_names_the_person_who_answers_for_it():
    assert all(c.owner.strip() and c.reason.strip() for c in CRITERIA.criteria)


@pytest.mark.parametrize("owner", ["", "   "])
def test_a_criterion_with_no_owner_is_named(owner):
    problems = criteria_problems(with_criterion("false_disputes", "0.02", owner=owner))
    assert problems == ["false_disputes: has no owner, so nobody answers for it"]


@pytest.mark.parametrize(
    ("metric", "target", "problem"),
    [
        ("out_of_contract_approved", "1", "out_of_contract_approved: a gate is at most 0, not 1"),
        ("personal_data_to_model", "0.5", "personal_data_to_model: a gate is at most 0, not 0.5"),
        ("unexplained_pence", "-1", "unexplained_pence: a gate is at most 0, not -1"),
        ("overcharges_found", "95", "overcharges_found: a share to reach is above 0 and at most 1, not 95"),
        ("found_to_the_penny", "0", "found_to_the_penny: a share to reach is above 0 and at most 1, not 0"),
        ("false_disputes", "1", "false_disputes: a share to stay under is at least 0 and below 1, not 1"),
        ("false_disputes", "-0.01", "false_disputes: a share to stay under is at least 0 and below 1, not -0.01"),
    ],
)
def test_a_target_that_cannot_be_signed_against_is_named(metric, target, problem):
    assert criteria_problems(with_criterion(metric, target)) == [problem]


@pytest.mark.parametrize(("metric", "target"), [("overcharges_found", "1"), ("false_disputes", "0")])
def test_the_edges_of_a_share_are_fair_targets(metric, target):
    assert criteria_problems(with_criterion(metric, target)) == []


def test_an_unknown_number_a_repeat_and_a_missing_one_are_named_in_order():
    unknown = Criterion(metric="accuracy", target=Decimal("0.9"), owner="Head of Finance", reason="r")
    repeat = Criterion(metric="false_disputes", target=Decimal("0.5"), owner="", reason="r")
    kept = [c for c in CRITERIA.criteria if c.metric != "unexplained_pence"]
    problems = criteria_problems(Criteria(criteria=[*kept, unknown, repeat]))
    assert problems == [
        "accuracy: not a number the auditor measures",
        "false_disputes: agreed more than once",
        "unexplained_pence: not agreed",
    ]


def test_no_criteria_at_all_are_every_number_not_agreed():
    assert criteria_problems(Criteria(criteria=[])) == [f"{metric}: not agreed" for metric in METRICS]


def test_each_number_is_compared_the_way_it_is_agreed():
    measured = {**all_met(), "overcharges_found": Decimal("0.99"), "false_disputes": Decimal("0.03")}
    found = {v.metric: v.outcome for v in verdicts(CRITERIA, measured)}
    assert found == {
        "overcharges_found": "missed",
        "found_to_the_penny": "met",
        "false_disputes": "missed",
        "out_of_contract_approved": "met",
        "unexplained_pence": "met",
        "personal_data_to_model": "met",
    }


def test_a_number_exactly_at_its_target_is_met():
    measured = {**all_met(), "false_disputes": Decimal("0.02")}
    assert all(v.outcome == "met" for v in verdicts(CRITERIA, measured))


@pytest.mark.parametrize("value", [None, "missing"])
def test_a_number_not_measured_is_never_met(value):
    measured = all_met()
    if value is None:
        measured["personal_data_to_model"] = None
    else:
        del measured["personal_data_to_model"]
    verdict = next(v for v in verdicts(CRITERIA, measured) if v.metric == "personal_data_to_model")
    assert verdict.outcome == "not measured" and verdict.measured is None


def test_verdicts_keep_the_first_criterion_of_a_metric_and_skip_unknown_ones():
    extra = Criterion(metric="accuracy", target=Decimal("0.9"), owner="o", reason="r")
    repeat = Criterion(metric="false_disputes", target=Decimal("0.5"), owner="o", reason="r")
    found = verdicts(Criteria(criteria=[*CRITERIA.criteria, extra, repeat]), all_met())
    assert [v.metric for v in found] == list(METRICS)
    assert next(v for v in found if v.metric == "false_disputes").target == Decimal("0.02")


def test_ready_only_when_everything_is_met():
    assert sign_off(CRITERIA, all_met()) == ["Ready to hand over"]


def test_not_ready_names_each_number_that_stops_it_with_its_owner():
    measured = {**all_met(), "overcharges_found": Decimal("0.9"), "personal_data_to_model": None}
    assert sign_off(CRITERIA, measured) == [
        "Not ready to hand over",
        "overcharges_found: 0.9, and the bar is at least 1 (Head of Finance, acme-logistics)",
        "personal_data_to_model: not measured, so not met (Data protection lead, acme-logistics)",
    ]


def test_numbers_that_meet_unfit_criteria_prove_nothing():
    criteria = with_criterion("out_of_contract_approved", "5")
    assert sign_off(criteria, {**all_met(), "out_of_contract_approved": Decimal("3")}) == [
        "Not ready to hand over",
        "out_of_contract_approved: a gate is at most 0, not 5",
    ]


def test_no_criteria_are_never_ready():
    assert sign_off(Criteria(criteria=[]), {})[0] == "Not ready to hand over"
