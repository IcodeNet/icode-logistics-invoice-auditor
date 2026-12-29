"""Tests of the ways this project differs from the course's solution (README.md, "Changes since the course")."""

from decimal import Decimal

import pytest

from invoice_auditor import dispute, evidence
from invoice_auditor.dispute import KEY_VARIABLE, key_from_environment


def test_the_data_paths_do_not_depend_on_the_current_folder(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # a folder with none of the data files; the package is already imported
    records, measured = evidence.evidence()
    assert len(records) == 13 and measured["unexplained_pence"] == 0


def test_the_pseudonym_key_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv(KEY_VARIABLE, "k" * 32)
    assert key_from_environment() == b"k" * 32


def test_a_missing_pseudonym_key_is_refused(monkeypatch):
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    with pytest.raises(RuntimeError, match="AUDITOR_PSEUDONYM_KEY is not set"):
        key_from_environment()


def test_a_pseudonym_key_too_short_to_be_safe_is_refused(monkeypatch):
    monkeypatch.setenv(KEY_VARIABLE, "short")
    with pytest.raises(RuntimeError, match="shorter than 32 bytes"):
        key_from_environment()


def test_the_example_key_is_too_short_for_a_deployment(monkeypatch):
    monkeypatch.setenv(KEY_VARIABLE, dispute.EXAMPLE_KEY.decode())
    with pytest.raises(RuntimeError):
        key_from_environment()


def test_the_evidence_pack_passes_the_gate_when_every_criterion_is_met(capsys):
    assert evidence.main() == 0
    assert "Ready to hand over" in capsys.readouterr().out


def test_the_evidence_pack_fails_the_gate_when_a_criterion_is_missed(monkeypatch, capsys):
    real = evidence.measure

    def one_missed(*args, **kwargs):
        return {**real(*args, **kwargs), "overcharges_found": Decimal("0.5")}

    monkeypatch.setattr(evidence, "measure", one_missed)
    assert evidence.main() == 1
    assert "Not ready to hand over" in capsys.readouterr().out
