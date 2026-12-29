"""Step 8.6: the quality gate on every load, and the reconciliation report finance acts on, tied out to the penny.

Step 8.5 gives every line a finding. Before finance sees any of them, two things must hold. A load that fails its
quality gate is never reported, as step 6.4 keeps a bad load from the AI step: it is held, with its reasons. And the
report ties out: per carrier, month and currency, the control total of the lines that passed the gate equals the
total of the report's groups, and every line is in exactly one group, with its lineage, as Module 7 reconciles a
month. Everything is invented.

Run it with `python -m invoice_auditor.report`.
"""

import json
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from invoice_auditor.common import Currency, Load, Money, Quarantined
from invoice_auditor.pricing import Finding, Status

HERE = Path(__file__).parent / "data"
# The report's groups, in the order step 7.2 gives them.
STATUSES: tuple[Status, ...] = ("agreed", "overcharged", "undercharged", "unmatched", "waiting for evidence", "refused")
Key = tuple[str, str, Currency]


class Check(BaseModel):
    """One check on a whole load, as step 6.2 writes them, with a severity and an owner.

    - "has lines": the load has at least one accepted line.
    - "quarantined share": the share of the rows read that were quarantined is at most `max_share`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    kind: Literal["has lines", "quarantined share"]
    severity: Literal["warn", "stop"]
    owner: str
    max_share: Decimal | None = None


class Admission(BaseModel):
    """The gate's record of one load, as in step 6.4."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    file: str
    contract: str
    passed: bool
    # One line per failed check: "<severity>: <check>: <message>", in the order of the checks.
    reasons: list[str]


class Group(BaseModel):
    """The lines of one status in one section."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Status
    lines: int
    billed: Money
    # Added over the lines that have an agreed price; a line waiting for evidence, unmatched or refused adds nothing.
    agreed: Money
    difference: Money


class Section(BaseModel):
    """One carrier's lines for one month in one currency."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    carrier: str
    month: str
    currency: Currency
    # Every status of STATUSES, step 7.2's six groups, in that order, with no lines where none has it.
    groups: list[Group]
    # The control total: what the lines that passed the gate bill, read from the loads, not from the findings.
    control: Money
    # control minus the groups' billed total: zero when every line is in the report.
    unexplained: Money


class ReportLine(BaseModel):
    """One line as finance sees it, with where it came from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    carrier: str
    invoice_no: str
    line_no: int
    charge: str
    status: Status
    billed: Money
    agreed: Money | None
    difference: Money | None
    # "<file> row <row>, <contract>, card <card>", or "..., no card" for a line that matches no shipment.
    lineage: str
    evidence: list[str]


class FinanceReport(BaseModel):
    """The month's report for finance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sections: list[Section]
    lines: list[ReportLine]
    # The gate's record of every load that did not pass: none of its lines is reported.
    held: list[Admission]
    # Every row the contract set aside in the loads that passed, with its reason: never priced, and never in a
    # section's control total, which counts the accepted lines only. Listed so that finance sees every row billed.
    quarantined: list[Quarantined]
    # Every warning of the loads that passed, as "<file>: <reason>", in the order of the loads.
    warnings: list[str]


def load_checks(path: Path = HERE / "checks.json") -> list[Check]:
    """The checks agreed for every invoice load."""
    return [Check.model_validate(check) for check in json.loads(path.read_text(encoding="utf-8"))["checks"]]


def month(day: date) -> str:
    """The month "YYYY-MM" of an invoice date: a line is reported in the month it was invoiced."""
    return day.isoformat()[:7]


def admit(load: Load, checks: list[Check]) -> Admission:
    """The gate's record for one load: each check in order, and whether the load passed.

    - "has lines" fails when the load has no accepted line: "no line was accepted".
    - "quarantined share" fails when no row was read ("no row was read"), or when the rows quarantined, divided by the
      rows read, are above `max_share`: "<quarantined> of <read> rows quarantined, more than <max_share>".

    Each failed check adds "<severity>: <name>: <message>" to the reasons. The load passes unless a stop check failed;
    a load that only warns passes, with its warnings.
    """
    reasons: list[str] = []
    stopped = False
    for check in checks:
        message = None
        if check.kind == "has lines" and not load.lines:
            message = "no line was accepted"
        elif check.kind == "quarantined share":
            limit = check.max_share if check.max_share is not None else Decimal(0)
            if load.read == 0:
                message = "no row was read"
            elif Decimal(len(load.quarantined)) / load.read > limit:
                message = f"{len(load.quarantined)} of {load.read} rows quarantined, more than {limit}"
        if message is not None:
            reasons.append(f"{check.severity}: {check.name}: {message}")
            stopped = stopped or check.severity == "stop"
    return Admission(file=load.file, contract=load.contract, passed=not stopped, reasons=reasons)


def control_totals(loads: list[Load], admissions: list[Admission]) -> dict[Key, Money]:
    """What the accepted lines of every load that passed the gate bill, per (carrier, month, currency), read from the
    loads themselves. A load with no admission raises ValueError: "<file> has no record from the gate". Keys sorted.
    """
    passed = passed_files(loads, admissions)
    totals: dict[Key, int] = {}
    for load in loads:
        if load.file not in passed:
            continue
        for line in load.lines:
            key = (line.carrier, month(line.invoice_date), line.amount.currency)
            totals[key] = totals.get(key, 0) + line.amount.minor
    return {key: Money(minor=totals[key], currency=key[2]) for key in sorted(totals)}


def passed_files(loads: list[Load], admissions: list[Admission]) -> set[str]:
    """The files of the loads that passed the gate. A load is known by its file's name, so two loads, or two
    admissions, with the same name raise ValueError before anything is counted: "<file> is read more than once, so its
    lines would be counted twice" (or "has more than one record from the gate"). A load with no admission raises
    ValueError."""
    for names, what in (
        ([load.file for load in loads], "is read more than once, so its lines would be counted twice"),
        ([admission.file for admission in admissions], "has more than one record from the gate"),
    ):
        repeated = [name for place, name in enumerate(names) if name in names[:place]]
        if repeated:
            raise ValueError(f"{repeated[0]} {what}")
    gate = {admission.file: admission for admission in admissions}
    for load in loads:
        if load.file not in gate:
            raise ValueError(f"{load.file} has no record from the gate")
    return {file for file, admission in gate.items() if admission.passed}


def report(findings: list[Finding], loads: list[Load], admissions: list[Admission]) -> FinanceReport:
    """The month's report, from the findings of the loads that passed the gate only.

    - A finding whose line's file did not pass the gate is left out, and the admission of every load that did not
      pass is in `held`, in the order of `loads`.
    - One section per key of `control_totals`, in its order. Its groups add up each status's findings: the number of
      lines, what they bill, and the agreed price and difference of those that have one. `unexplained` is the
      section's control total minus the billed total of its groups.
    - `lines` holds every reported finding, in the order of `findings`, with its lineage, "<file> row <row>,
      <contract>, card <card>", or "no card" in place of "card <card>".

    - `quarantined` lists every quarantined row of the loads that passed, and `warnings` their warnings, as "<file>:
      <reason>", both in the order of `loads`.

    Before anything is added up, every line is checked to be there exactly once, by its identity, its file and row,
    because a control total catches amounts and not lines: a line left out and another of the same amount counted
    twice would tie. Each raises ValueError, in this order: a finding whose file is in no load, "<file> row <row> is
    in no load"; a reported finding that is not an accepted line of its load, "<file> row <row> is not an accepted
    line"; one identity with two findings or more, "<file> row <row> has more than one finding"; an accepted line of
    a load that passed with no finding, "<file> row <row> has no finding". The first of each, in the order of the
    findings, then of the loads.
    """
    passed = passed_files(loads, admissions)
    controls = control_totals(loads, admissions)
    files = {load.file for load in loads}
    for finding in findings:
        if finding.line.file not in files:
            raise ValueError(f"{finding.line.file} row {finding.line.row} is in no load")
    reported = [finding for finding in findings if finding.line.file in passed]
    accepted = [(load.file, line.row) for load in loads if load.file in passed for line in load.lines]
    found = Counter((finding.line.file, finding.line.row) for finding in reported)
    identities = set(accepted)
    for finding in reported:
        if (finding.line.file, finding.line.row) not in identities:
            raise ValueError(f"{finding.line.file} row {finding.line.row} is not an accepted line")
    for (file, row), count in found.items():
        if count > 1:
            raise ValueError(f"{file} row {row} has more than one finding")
    for file, row in accepted:
        if (file, row) not in found:
            raise ValueError(f"{file} row {row} has no finding")
    lines: list[ReportLine] = []
    by_key: dict[Key, list[Finding]] = {key: [] for key in controls}
    for finding in reported:
        line = finding.line
        key = (line.carrier, month(line.invoice_date), line.amount.currency)
        if key not in by_key:
            raise ValueError(f"{line.invoice_no} line {line.line_no} is not in any load that passed the gate")
        by_key[key].append(finding)
        card = f"card {finding.card}" if finding.card else "no card"
        lines.append(
            ReportLine(
                carrier=line.carrier,
                invoice_no=line.invoice_no,
                line_no=line.line_no,
                charge=line.charge,
                status=finding.status,
                billed=finding.billed,
                agreed=finding.agreed,
                difference=finding.difference,
                lineage=f"{line.file} row {line.row}, {line.contract}, {card}",
                evidence=finding.evidence,
            )
        )
    sections = []
    for key, control in controls.items():
        currency = key[2]
        groups = []
        for status in STATUSES:
            members = [finding for finding in by_key[key] if finding.status == status]
            groups.append(
                Group(
                    status=status,
                    lines=len(members),
                    billed=Money(minor=sum(f.billed.minor for f in members), currency=currency),
                    agreed=Money(minor=sum(f.agreed.minor for f in members if f.agreed), currency=currency),
                    difference=Money(minor=sum(f.difference.minor for f in members if f.difference), currency=currency),
                )
            )
        explained = sum(group.billed.minor for group in groups)
        sections.append(
            Section(
                carrier=key[0],
                month=key[1],
                currency=currency,
                groups=groups,
                control=control,
                unexplained=Money(minor=control.minor - explained, currency=currency),
            )
        )
    gate = {admission.file: admission for admission in admissions}
    held = [gate[load.file] for load in loads if not gate[load.file].passed]
    return FinanceReport(
        sections=sections,
        lines=lines,
        held=held,
        quarantined=[row for load in loads if load.file in passed for row in load.quarantined],
        warnings=[
            f"{load.file}: {reason}" for load in loads if load.file in passed for reason in gate[load.file].reasons
        ],
    )


def november_loads() -> list[Load]:
    """November's loads, as steps 8.2 and 8.3 read them."""
    from invoice_auditor.common import EXAMPLE_KEY, register_names
    from invoice_auditor.extract import ForAPerson, extract, recorded_client
    from invoice_auditor.ingest import Landing, land_and_read, load_contracts

    contracts = load_contracts()
    loads = land_and_read(Landing(), contracts)
    client, _ = recorded_client("extracted")
    text = (HERE / "ET-5512.txt").read_text(encoding="utf-8")
    names = register_names(HERE / "people.json")
    euro = extract(client, text, "ET-5512.txt", contracts.of("acme-euro-invoices"), names, EXAMPLE_KEY)
    if isinstance(euro, ForAPerson):
        raise ValueError(f"ET-5512.txt is for a person: {'; '.join(euro.reasons)}")
    return [*loads, euro]


if __name__ == "__main__":
    from invoice_auditor.pricing import november

    loads, checks = november_loads(), load_checks()
    admissions = [admit(load, checks) for load in loads]
    for admission in admissions:
        print(f"{admission.file}: {'passed' if admission.passed else 'held'} {admission.reasons or ''}")
    result = report(november(datetime.fromisoformat("2026-11-24T09:00:00+00:00")), loads, admissions)
    for row in result.quarantined:
        print(f"Quarantined, never priced: {row.file} row {row.row}, {row.column} {row.value!r}: {row.rule}")
    for warning in result.warnings:
        print(f"Warning: {warning}")
    for section in result.sections:
        print(
            f"{section.carrier}, {section.month}, {section.currency}: control {section.control}, "
            f"unexplained {section.unexplained}"
        )
        for group in section.groups:
            if group.lines:
                print(f"    {group.status}: {group.lines} lines, billed {group.billed}, difference {group.difference}")
