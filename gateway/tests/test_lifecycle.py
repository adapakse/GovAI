"""Cykl życia systemu AI w bramce (034): decyzja o blokadzie na podstawie etapu i rodzaju klucza."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from models import AgentRecord


BASE = dict(id="a", name="A", status="active", risk_level="limited", requires_oversight=False, model_id="m",
            allowed_data_cats=[], owner_email="o@x.test", team="t", monthly_budget_eur=0.0)


def _agent(stage: str, enforced: bool) -> AgentRecord:
    return AgentRecord(**BASE, lifecycle_stage=stage, lifecycle_enforced=enforced)


@pytest.mark.parametrize("stage", ["proposed", "assessment", "pilot", "rejected", "retired"])
def test_not_enforced_never_blocks(stage):
    assert _agent(stage, False).lifecycle_blocks(pilot_key=False) is None


def test_production_passes_any_key():
    assert _agent("production", True).lifecycle_blocks(pilot_key=False) is None
    assert _agent("production", True).lifecycle_blocks(pilot_key=True) is None


def test_pilot_requires_pilot_key():
    assert _agent("pilot", True).lifecycle_blocks(pilot_key=False) == "pilot_key_required"
    assert _agent("pilot", True).lifecycle_blocks(pilot_key=True) is None


@pytest.mark.parametrize("stage", ["proposed", "assessment", "rejected", "retired"])
def test_unapproved_blocked_even_with_pilot_key(stage):
    assert _agent(stage, True).lifecycle_blocks(pilot_key=True) == "not_approved"


def test_defaults_are_backward_compatible():
    # Rekord bez pól cyklu życia (starszy pakiet LGW) zachowuje się jak produkcja bez egzekwowania.
    a = AgentRecord(**BASE)
    assert a.lifecycle_stage == "production" and a.lifecycle_enforced is False
    assert a.lifecycle_blocks(pilot_key=False) is None
