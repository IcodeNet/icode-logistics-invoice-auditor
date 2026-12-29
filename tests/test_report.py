"""Tests for step 8.6. The loads are November's, read as steps 8.2 and 8.3 read them; the findings are step 8.5's on
24 November."""

from datetime import datetime
from decimal import Decimal

import pytest

from invoice_auditor.common import Load, Money, Quarantined
from invoice_auditor.pricing import november
from invoice_auditor.report import Check, admit, control_totals, load_checks, november_loads, report

CHECKS = load_checks()
LOADS = november_loads()
FINDINGS = november(datetime.fromisoformat("2026-11-24T09:00:00+00:00"))


def passed():
    return [admit(load, CHECKS) for load in LOADS]


def emptied(load):
    return Load(file=load.file, contract=load.contract, read=load.read, lines=[], quarantined=[])


def held_back(load):
    """The same file with four of its six rows quarantined, so it stops at the gate."""
    quarantined = [
        Quarantined(file=load.file, row=row, column="amount", value="", rule="required") for row in (3, 4, 5, 6)
    ]
    return Load(file=load.file, contract=load.contract, read=6, lines=load.lines[:2], quarantined=quarantined)


def test_novembers_loads_all_pass_two_with_a_warning():
    admissions = passed()
    assert [a.passed for a in admissions] == [True, True, True, True]
    assert admissions[0].reasons == ["warn: no row quarantined: 1 of 5 rows quarantined, more than 0"]
    assert admissions[1].reasons == ["warn: no row quarantined: 1 of 12 rows quarantined, more than 0"]
    assert admissions[2].reasons == [] and admissions[3].reasons == []


def test_a_load_with_no_lines_stops():
    admission = admit(emptied(LOADS[2]), CHECKS)
    assert not admission.passed
    assert admission.reasons[0] == "stop: the load has lines: no line was accepted"


def test_a_load_with_no_rows_stops_on_every_share_check():
    nothing = Load(file="x.csv", contract="c v1", read=0, lines=[], quarantined=[])
    assert admit(nothing, CHECKS).reasons == [
        "stop: the load has lines: no line was accepted",
        "stop: at most a quarter of the rows quarantined: no row was read",
        "warn: no row quarantined: no row was read",
    ]


def test_a_quarter_quarantined_exactly_still_passes():
    check = Check(name="q", kind="quarantined share", severity="stop", owner="o", max_share=Decimal("0.25"))
    load = LOADS[0]
    four = Load(file="f", contract="c", read=4, lines=load.lines[:3], quarantined=load.quarantined[:1])
    assert admit(four, [check]).passed


def test_a_load_that_only_warns_passes():
    check = Check(name="w", kind="has lines", severity="warn", owner="o")
    admission = admit(emptied(LOADS[2]), [check])
    assert admission.passed and admission.reasons == ["warn: w: no line was accepted"]


def test_novembers_report_ties_to_the_control_totals_to_the_penny():
    result = report(FINDINGS, LOADS, passed())
    assert [(s.carrier, s.currency, str(s.control), str(s.unexplained)) for s in result.sections] == [
        ("Acme Euro Transport", "EUR", "€2,172.40", "€0.00"),
        ("Acme Haulage", "GBP", "£3,982.20", "£0.00"),
        ("Acme Northern Freight", "GBP", "£2,039.70", "£0.00"),
    ]
    assert result.held == []


def test_every_line_is_in_exactly_one_group():
    result = report(FINDINGS, LOADS, passed())
    assert len(result.lines) == len(FINDINGS) == 26
    for section in result.sections:
        assert [g.status for g in section.groups] == [
            "agreed",
            "overcharged",
            "undercharged",
            "unmatched",
            "waiting for evidence",
            "refused",
        ]
        assert sum(g.billed.minor for g in section.groups) == section.control.minor
    haulage = {g.status: (g.lines, str(g.billed), str(g.difference)) for g in result.sections[1].groups}
    assert haulage["overcharged"] == (4, "£1,744.61", "£410.26")
    assert haulage["agreed"] == (7, "£2,237.59", "£0.00")


def test_a_report_from_a_load_that_failed_its_gate_leaves_its_lines_out_and_says_why():
    loads = [*LOADS[:2], held_back(LOADS[2]), LOADS[3]]
    admissions = [admit(load, CHECKS) for load in loads]
    assert not admissions[2].passed
    result = report(FINDINGS, loads, admissions)
    assert [a.file for a in result.held] == ["acme-northern-2026-11-b.csv"]
    assert all(line.invoice_no != "NF-3342" for line in result.lines)
    northern = next(s for s in result.sections if s.carrier == "Acme Northern Freight")
    assert str(northern.control) == "£1,144.68" and str(northern.unexplained) == "£0.00"


def finding_for(invoice_no, line_no):
    return next(f for f in FINDINGS if (f.line.invoice_no, f.line.line_no) == (invoice_no, line_no))


def test_a_line_left_out_is_named_not_hidden():
    missing = [f for f in FINDINGS if f is not finding_for("INV-8102", 4)]
    with pytest.raises(ValueError) as refused:
        report(missing, LOADS, passed())
    assert str(refused.value) == "acme-haulage-2026-11.csv row 8 has no finding"


def test_a_line_counted_twice_is_named():
    with pytest.raises(ValueError) as refused:
        report([*FINDINGS, finding_for("INV-8102", 1)], LOADS, passed())
    assert str(refused.value) == "acme-haulage-2026-11.csv row 5 has more than one finding"


def test_a_line_left_out_and_another_of_the_same_amount_doubled_does_not_tie():
    # NF-3342 line 1 and NF-3301 line 3 both bill £365.00: their amounts cancel, their identities do not.
    swapped = [f for f in FINDINGS if f is not finding_for("NF-3342", 1)] + [finding_for("NF-3301", 3)]
    with pytest.raises(ValueError) as refused:
        report(swapped, LOADS, passed())
    assert str(refused.value) == "acme-northern-2026-11-a.csv row 3 has more than one finding"


def test_a_finding_for_a_row_that_is_not_an_accepted_line_is_refused():
    copy = finding_for("NF-3301", 1)
    stray = copy.model_copy(update={"line": copy.line.model_copy(update={"row": 5})})
    with pytest.raises(ValueError) as refused:
        report([*FINDINGS, stray], LOADS, passed())
    assert str(refused.value) == "acme-northern-2026-11-a.csv row 5 is not an accepted line"


def test_a_finding_from_a_file_in_no_load_is_refused():
    copy = finding_for("NF-3301", 1)
    stray = copy.model_copy(update={"line": copy.line.model_copy(update={"file": "elsewhere.csv"})})
    with pytest.raises(ValueError) as refused:
        report([*FINDINGS, stray], LOADS, passed())
    assert str(refused.value) == "elsewhere.csv row 1 is in no load"


def test_every_quarantined_row_and_warning_of_a_passed_load_is_in_the_report():
    result = report(FINDINGS, LOADS, passed())
    assert [(q.file, q.row, q.value) for q in result.quarantined] == [
        ("acme-northern-2026-11-a.csv", 5, "STG"),
        ("acme-haulage-2026-11.csv", 12, "INV-8103/2"),
    ]
    assert result.warnings == [
        "acme-northern-2026-11-a.csv: warn: no row quarantined: 1 of 5 rows quarantined, more than 0",
        "acme-haulage-2026-11.csv: warn: no row quarantined: 1 of 12 rows quarantined, more than 0",
    ]


def test_a_held_loads_quarantine_and_warnings_are_not_listed_as_reported():
    loads = [*LOADS[:2], held_back(LOADS[2]), LOADS[3]]
    admissions = [admit(load, CHECKS) for load in loads]
    findings = [f for f in FINDINGS if f.line.file != "acme-northern-2026-11-b.csv"]
    result = report(findings, loads, admissions)
    assert all(q.file != "acme-northern-2026-11-b.csv" for q in result.quarantined)
    assert all(not w.startswith("acme-northern-2026-11-b.csv") for w in result.warnings)


def test_control_totals_come_from_the_loads_per_carrier_month_and_currency():
    totals = control_totals(LOADS, passed())
    assert list(totals) == [
        ("Acme Euro Transport", "2026-11", "EUR"),
        ("Acme Haulage", "2026-11", "GBP"),
        ("Acme Northern Freight", "2026-11", "GBP"),
    ]
    assert totals[("Acme Northern Freight", "2026-11", "GBP")] == Money(minor=203970, currency="GBP")


def test_a_load_with_no_record_from_the_gate_is_refused():
    with pytest.raises(ValueError) as refused:
        control_totals(LOADS, passed()[:3])
    assert str(refused.value) == "ET-5512.txt has no record from the gate"


def test_every_reported_line_says_where_it_came_from():
    lines = {(x.invoice_no, x.line_no): x for x in report(FINDINGS, LOADS, passed()).lines}
    assert lines[("INV-8102", 5)].lineage == "acme-haulage-2026-11.csv row 9, acme-haulage-invoices v1, card AH-2026-11"
    assert lines[("NF-3342", 6)].lineage == "acme-northern-2026-11-b.csv row 6, acme-northern-invoices v2, no card"
    assert lines[("ET-5512", 4)].evidence[1] == "40 minutes at €45.00 an hour, rounded half up: €30.00"


def test_two_loads_with_the_same_file_name_are_refused_before_anything_is_counted():
    corrected = LOADS[2].model_copy(update={"read": 6})
    loads = [*LOADS, corrected]
    admissions = [*passed(), admit(corrected, CHECKS)]
    with pytest.raises(ValueError) as refused:
        report(FINDINGS, loads, admissions)
    assert str(refused.value) == (
        "acme-northern-2026-11-b.csv is read more than once, so its lines would be counted twice"
    )


def test_two_gate_records_for_one_file_are_refused():
    with pytest.raises(ValueError) as refused:
        control_totals(LOADS, [*passed(), passed()[0]])
    assert str(refused.value) == "acme-northern-2026-11-a.csv has more than one record from the gate"


def test_a_refused_line_is_in_the_refused_group_and_still_ties_out():
    from invoice_auditor.pricing import Finding

    euro = next(f for f in FINDINGS if f.line.carrier == "Acme Euro Transport")
    refused = Finding(
        line=euro.line,
        status="refused",
        billed=euro.billed,
        agreed=None,
        difference=None,
        card=euro.card,
        evidence=["billed in EUR, which the contract does not allow"],
    )
    findings = [refused if f is euro else f for f in FINDINGS]
    section = next(s for s in report(findings, LOADS, passed()).sections if s.carrier == "Acme Euro Transport")
    group = section.groups[-1]
    assert (group.status, group.lines, group.billed, group.agreed.minor) == ("refused", 1, euro.billed, 0)
    assert section.unexplained.minor == 0


def test_a_finding_whose_billed_amount_is_not_its_lines_shows_as_unexplained():
    changed = finding_for("INV-8102", 4)
    wrong = changed.model_copy(update={"billed": Money(minor=4000, currency="GBP")})
    findings = [wrong if f is changed else f for f in FINDINGS]
    haulage = next(s for s in report(findings, LOADS, passed()).sections if s.carrier == "Acme Haulage")
    assert haulage.unexplained == Money(minor=500, currency="GBP")
