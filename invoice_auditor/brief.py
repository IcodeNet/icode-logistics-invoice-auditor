"""Step 8.1: acme-logistics' brief for the freight invoice auditor, and the success criteria it signs against.

The capstone builds the first version of the freight invoice and rate-card auditor. Before any of it is built, the
customer and the team agree in writing what "ready to hand over" means: a number per criterion, who answers for it,
and why. This step checks that the criteria are fit to sign against, compares measurements with them, and writes the
line that decides. Every company, person and number is invented.

Run it with `python -m invoice_auditor.brief`.
"""

import json
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

HERE = Path(__file__).parent / "data"
Comparison = Literal["at least", "at most"]
Kind = Literal["share", "gate"]

# Every number the auditor measures, what kind it is and how it is compared. A share is a fraction of a set of lines
# (0.95 for 95 in every 100); a gate is a count that must stay at zero. Step 8.8 measures each one.
METRICS: dict[str, tuple[Kind, Comparison]] = {
    # The share of the golden set's overcharged lines that the auditor disputes.
    "overcharges_found": ("share", "at least"),
    # The share of those found whose overcharge is the exact amount, to the penny.
    "found_to_the_penny": ("share", "at least"),
    # The share of lines billed at the agreed price that the auditor disputes all the same.
    "false_disputes": ("share", "at most"),
    # Lines with a fee that is not on the rate card that the auditor approves.
    "out_of_contract_approved": ("gate", "at most"),
    # Pence of the accepted lines' billed total that no line of the report explains; quarantined rows are listed
    # beside the report, never priced.
    "unexplained_pence": ("gate", "at most"),
    # Mentions of people in the register, and numbers of ten digits or more, in anything sent to a model.
    "personal_data_to_model": ("gate", "at most"),
}


class Criterion(BaseModel):
    """One number agreed with the customer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: str
    target: Decimal
    # The person at acme-logistics who answers for this number, and decides what happens when it is missed.
    owner: str
    # Why it matters, in the customer's words.
    reason: str


class Criteria(BaseModel):
    """The criteria as agreed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    about: str = ""
    criteria: list[Criterion]


class Verdict(BaseModel):
    """One criterion compared with what was measured."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: str
    comparison: Comparison
    target: Decimal
    owner: str
    # None when the number was not measured.
    measured: Decimal | None
    outcome: Literal["met", "missed", "not measured"]


def load_criteria(path: Path = HERE / "criteria.json") -> Criteria:
    """The criteria in `criteria.json`."""
    data = json.loads(path.read_text(encoding="utf-8"))
    data["about"] = data.pop("_about", "")
    return Criteria.model_validate(data)


def criteria_problems(criteria: Criteria) -> list[str]:
    """What makes the criteria unfit to sign against, one line per problem.

    For each criterion, in the order of the list, the first of these that applies:

    - a metric the auditor does not measure (not in METRICS): "<metric>: not a number the auditor measures"
    - the second and later criterion for a metric already agreed: "<metric>: agreed more than once"
    - an owner that is empty or only spaces: "<metric>: has no owner, so nobody answers for it"
    - a gate whose target is not 0: "<metric>: a gate is at most 0, not <target>"
    - a share to reach ("at least") whose target is not above 0 and at most 1: "<metric>: a share to reach is above
      0 and at most 1, not <target>"
    - a share to stay under ("at most") whose target is not at least 0 and below 1: "<metric>: a share to stay under
      is at least 0 and below 1, not <target>"

    Then, for each metric in METRICS that no criterion names, in the order of METRICS: "<metric>: not agreed".
    Targets are written as the criteria write them, such as 0.02. An empty list means the criteria can be signed.
    """
    problems: list[str] = []
    seen: set[str] = set()
    for criterion in criteria.criteria:
        metric, target = criterion.metric, criterion.target
        if metric not in METRICS:
            problems.append(f"{metric}: not a number the auditor measures")
            continue
        if metric in seen:
            problems.append(f"{metric}: agreed more than once")
            continue
        seen.add(metric)
        kind, comparison = METRICS[metric]
        if not criterion.owner.strip():
            problems.append(f"{metric}: has no owner, so nobody answers for it")
        elif kind == "gate" and target != 0:
            problems.append(f"{metric}: a gate is at most 0, not {target}")
        elif kind == "share" and comparison == "at least" and not 0 < target <= 1:
            problems.append(f"{metric}: a share to reach is above 0 and at most 1, not {target}")
        elif kind == "share" and comparison == "at most" and not 0 <= target < 1:
            problems.append(f"{metric}: a share to stay under is at least 0 and below 1, not {target}")
    problems.extend(f"{metric}: not agreed" for metric in METRICS if metric not in seen)
    return problems


def verdicts(criteria: Criteria, measured: dict[str, Decimal | None]) -> list[Verdict]:
    """Each criterion the auditor measures compared with `measured`, in the order of the criteria. The first criterion
    for a metric counts; one the auditor does not measure is left out.

    A metric missing from `measured`, or measured as None, is "not measured": it is never met. Otherwise it is "met"
    when the measured number is at least (or at most, as METRICS says) the target, and "missed" when not.
    """
    found: list[Verdict] = []
    seen: set[str] = set()
    for criterion in criteria.criteria:
        if criterion.metric not in METRICS or criterion.metric in seen:
            continue
        seen.add(criterion.metric)
        comparison = METRICS[criterion.metric][1]
        value = measured.get(criterion.metric)
        if value is None:
            outcome: Literal["met", "missed", "not measured"] = "not measured"
        elif value >= criterion.target if comparison == "at least" else value <= criterion.target:
            outcome = "met"
        else:
            outcome = "missed"
        found.append(
            Verdict(
                metric=criterion.metric,
                comparison=comparison,
                target=criterion.target,
                owner=criterion.owner,
                measured=value,
                outcome=outcome,
            )
        )
    return found


def sign_off(criteria: Criteria, measured: dict[str, Decimal | None]) -> list[str]:
    """The lines that decide, first line first.

    "Ready to hand over" alone, when `criteria_problems` finds nothing and every verdict is met. Otherwise "Not ready
    to hand over", then each problem from `criteria_problems`, then for each verdict that is not met, in order:

    - missed: "<metric>: <measured>, and the bar is <comparison> <target> (<owner>)"
    - not measured: "<metric>: not measured, so not met (<owner>)"
    """
    problems = criteria_problems(criteria)
    unmet = [verdict for verdict in verdicts(criteria, measured) if verdict.outcome != "met"]
    if not problems and not unmet:
        return ["Ready to hand over"]
    lines = ["Not ready to hand over", *problems]
    for verdict in unmet:
        if verdict.outcome == "missed":
            lines.append(
                f"{verdict.metric}: {verdict.measured}, and the bar is {verdict.comparison} {verdict.target}"
                f" ({verdict.owner})"
            )
        else:
            lines.append(f"{verdict.metric}: not measured, so not met ({verdict.owner})")
    return lines


if __name__ == "__main__":
    criteria = load_criteria()
    print("Problems with the criteria:", criteria_problems(criteria) or "none")
    # A first measurement, before the build is finished: the dispute step (8.7) is not built, so nothing measures
    # what reaches the model yet.
    first: dict[str, Decimal | None] = {
        "overcharges_found": Decimal("0.9"),
        "found_to_the_penny": Decimal("1"),
        "false_disputes": Decimal("0"),
        "out_of_contract_approved": Decimal("1"),
        "unexplained_pence": Decimal("0"),
    }
    for line in sign_off(criteria, first):
        print(line)
