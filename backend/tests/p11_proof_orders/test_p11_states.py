"""P-11: the proof-order state machine.

Fails on main: app/modules/proof_orders/states.py does not exist there.
"""

from __future__ import annotations

import itertools

import pytest

from app.modules.proof_orders.states import (
    ALLOWED_TRANSITIONS,
    CANCELLABLE,
    TERMINAL,
    IllegalTransitionError,
    ProofOrderStatus,
    assert_transition,
    can_transition,
    forward_steps,
)

S = ProofOrderStatus

LEGAL = {
    (S.DRAFT, S.SUBMITTED),
    (S.DRAFT, S.CANCELLED),
    (S.DRAFT, S.FAILED),
    (S.SUBMITTED, S.IN_PRODUCTION),
    (S.SUBMITTED, S.CANCELLED),
    (S.SUBMITTED, S.FAILED),
    (S.IN_PRODUCTION, S.SHIPPED),
    (S.IN_PRODUCTION, S.FAILED),
    (S.SHIPPED, S.DELIVERED),
}


@pytest.mark.parametrize(("a", "b"), list(itertools.product(S, S)))
def test_exactly_the_documented_transitions_are_legal(a, b):
    assert can_transition(a, b) is ((a, b) in LEGAL)
    if (a, b) in LEGAL:
        assert_transition(a, b)
    else:
        with pytest.raises(IllegalTransitionError):
            assert_transition(a, b)


def test_terminal_states_have_no_exits_and_cancel_is_pre_production_only():
    for s in TERMINAL:
        assert ALLOWED_TRANSITIONS[s] == frozenset()
    assert {S.DRAFT, S.SUBMITTED} == CANCELLABLE
    assert not can_transition(S.IN_PRODUCTION, S.CANCELLED)
    assert not can_transition(S.SHIPPED, S.CANCELLED)


def test_forward_jump_is_walked_step_by_step():
    assert forward_steps(S.SUBMITTED, S.SHIPPED) == [S.IN_PRODUCTION, S.SHIPPED]
    assert forward_steps(S.SUBMITTED, S.DELIVERED) == [S.IN_PRODUCTION, S.SHIPPED, S.DELIVERED]
    assert forward_steps(S.SUBMITTED, S.FAILED) == [S.FAILED]


@pytest.mark.parametrize(
    ("a", "b"),
    [(S.SHIPPED, S.IN_PRODUCTION), (S.IN_PRODUCTION, S.SUBMITTED), (S.CANCELLED, S.SUBMITTED), (S.SHIPPED, S.FAILED)],
)
def test_backward_or_sideways_jumps_raise(a, b):
    with pytest.raises(IllegalTransitionError):
        forward_steps(a, b)
