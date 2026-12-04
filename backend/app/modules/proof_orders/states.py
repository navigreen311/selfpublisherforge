"""Proof-order fulfilment states and the transitions allowed between them.

::

    draft ──► submitted ──► in_production ──► shipped ──► delivered
      │           │               │
      │           ├──► cancelled  └──► failed
      ├──► cancelled
      └──► failed (the vendor rejected the submission)

* ``cancelled`` is reachable only before production starts (draft, submitted).
* ``failed`` carries a reason; it is reachable until the copy leaves the printer.
* ``delivered``, ``cancelled`` and ``failed`` are terminal.

Anything not listed in ``ALLOWED_TRANSITIONS`` is refused with
``IllegalTransitionError`` -- including a vendor that reports a status going
backwards. A vendor that moves *forward* along the linear path faster than we
poll (e.g. ``submitted`` straight to ``shipped``) is walked one legal step at a
time by the service, each step recorded and timestamped.
"""

from __future__ import annotations

from enum import StrEnum


class ProofOrderStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    IN_PRODUCTION = "in_production"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    FAILED = "failed"


S = ProofOrderStatus

ALLOWED_TRANSITIONS: dict[ProofOrderStatus, frozenset[ProofOrderStatus]] = {
    S.DRAFT: frozenset({S.SUBMITTED, S.CANCELLED, S.FAILED}),
    S.SUBMITTED: frozenset({S.IN_PRODUCTION, S.CANCELLED, S.FAILED}),
    S.IN_PRODUCTION: frozenset({S.SHIPPED, S.FAILED}),
    S.SHIPPED: frozenset({S.DELIVERED}),
    S.DELIVERED: frozenset(),
    S.CANCELLED: frozenset(),
    S.FAILED: frozenset(),
}

# The happy path, in order. Used to walk a forward jump one step at a time.
LINEAR_PATH: tuple[ProofOrderStatus, ...] = (S.DRAFT, S.SUBMITTED, S.IN_PRODUCTION, S.SHIPPED, S.DELIVERED)

TERMINAL: frozenset[ProofOrderStatus] = frozenset({S.DELIVERED, S.CANCELLED, S.FAILED})

# States in which the vendor still has something to tell us.
POLLABLE: frozenset[ProofOrderStatus] = frozenset({S.SUBMITTED, S.IN_PRODUCTION, S.SHIPPED})

# Cancelling is allowed only before production starts.
CANCELLABLE: frozenset[ProofOrderStatus] = frozenset({S.DRAFT, S.SUBMITTED})

# The timestamp column set when an order enters each state.
TIMESTAMP_COLUMN: dict[ProofOrderStatus, str] = {
    S.SUBMITTED: "submitted_at",
    S.IN_PRODUCTION: "in_production_at",
    S.SHIPPED: "shipped_at",
    S.DELIVERED: "delivered_at",
    S.CANCELLED: "cancelled_at",
    S.FAILED: "failed_at",
}


class IllegalTransitionError(ValueError):
    def __init__(self, current: ProofOrderStatus | str, target: ProofOrderStatus | str) -> None:
        self.current = ProofOrderStatus(current)
        self.target = ProofOrderStatus(target)
        super().__init__(f"A proof order cannot go from '{self.current}' to '{self.target}'.")


def can_transition(current: ProofOrderStatus | str, target: ProofOrderStatus | str) -> bool:
    return ProofOrderStatus(target) in ALLOWED_TRANSITIONS[ProofOrderStatus(current)]


def assert_transition(current: ProofOrderStatus | str, target: ProofOrderStatus | str) -> None:
    if not can_transition(current, target):
        raise IllegalTransitionError(current, target)


def forward_steps(current: ProofOrderStatus | str, target: ProofOrderStatus | str) -> list[ProofOrderStatus]:
    """The legal steps from ``current`` to ``target``.

    A direct legal transition is one step. A forward jump along the linear
    path (``submitted`` -> ``shipped``) is every intermediate state in order.
    Anything else -- backwards, sideways, out of a terminal state -- raises.
    """
    cur, tgt = ProofOrderStatus(current), ProofOrderStatus(target)
    if can_transition(cur, tgt):
        return [tgt]
    if cur in LINEAR_PATH and tgt in LINEAR_PATH:
        i, j = LINEAR_PATH.index(cur), LINEAR_PATH.index(tgt)
        if j > i:
            return list(LINEAR_PATH[i + 1 : j + 1])
    raise IllegalTransitionError(cur, tgt)
