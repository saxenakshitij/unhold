"""The conversation state machine.

A pure transition table, tested on its own. Resting states persist between turns
(``voice_session.state``); ROUTING and RESPONDING exist only inside a turn. An illegal
transition is an error the orchestrator turns into a safe reply, never a crash.
"""
from __future__ import annotations

from enum import Enum


class State(str, Enum):
    GREETING = "GREETING"
    LISTENING = "LISTENING"
    VERIFYING = "VERIFYING"
    ROUTING = "ROUTING"
    SPECIALIST_ACTIVE = "SPECIALIST_ACTIVE"
    CONFIRMING = "CONFIRMING"
    RESPONDING = "RESPONDING"
    CLOSING = "CLOSING"
    COMPLETED = "COMPLETED"
    ESCALATED = "ESCALATED"
    FAILED = "FAILED"


S = State
TERMINAL = frozenset({S.COMPLETED, S.ESCALATED, S.FAILED})
#: States a session can rest in between turns.
RESTING = frozenset({S.GREETING, S.LISTENING, S.VERIFYING, S.SPECIALIST_ACTIVE,
                     S.CONFIRMING, S.COMPLETED, S.ESCALATED, S.FAILED})

TRANSITIONS: dict[State, frozenset[State]] = {
    S.GREETING: frozenset({S.VERIFYING, S.ROUTING, S.RESPONDING, S.CLOSING, S.ESCALATED, S.FAILED}),
    S.LISTENING: frozenset({S.VERIFYING, S.ROUTING, S.RESPONDING, S.CONFIRMING, S.CLOSING,
                            S.ESCALATED, S.FAILED}),
    S.VERIFYING: frozenset({S.ROUTING, S.RESPONDING, S.VERIFYING, S.SPECIALIST_ACTIVE, S.ESCALATED,
                            S.CLOSING, S.FAILED}),
    S.ROUTING: frozenset({S.SPECIALIST_ACTIVE, S.RESPONDING, S.VERIFYING, S.ESCALATED, S.FAILED}),
    # VERIFYING is reachable from an open task or a waiting confirmation because
    # verification can lapse (a long silence) while either is open.
    S.SPECIALIST_ACTIVE: frozenset({S.RESPONDING, S.CONFIRMING, S.SPECIALIST_ACTIVE, S.ROUTING,
                                    S.VERIFYING, S.ESCALATED, S.FAILED}),
    S.CONFIRMING: frozenset({S.SPECIALIST_ACTIVE, S.ROUTING, S.RESPONDING, S.CONFIRMING,
                             S.VERIFYING, S.ESCALATED, S.FAILED}),
    S.RESPONDING: frozenset({S.LISTENING, S.VERIFYING, S.SPECIALIST_ACTIVE, S.CONFIRMING,
                             S.CLOSING, S.ESCALATED, S.FAILED}),
    S.CLOSING: frozenset({S.COMPLETED, S.ESCALATED, S.FAILED}),
    S.COMPLETED: frozenset(),
    S.ESCALATED: frozenset(),
    S.FAILED: frozenset(),
}


class IllegalTransition(Exception):
    def __init__(self, before: State, after: State):
        super().__init__(f"illegal transition {before.value} -> {after.value}")
        self.before, self.after = before, after


def check(before: State, after: State) -> None:
    if after not in TRANSITIONS[before]:
        raise IllegalTransition(before, after)


class Machine:
    """Walks the table and keeps the trail, which is recorded on the turn's span."""

    def __init__(self, start: State):
        self.state = start
        self.trail: list[str] = [start.value]

    def move(self, to: State) -> State:
        check(self.state, to)
        self.state = to
        self.trail.append(to.value)
        return to

    @property
    def rested(self) -> State:
        """The resting state to persist: the last RESTING state on the trail."""
        for name in reversed(self.trail):
            if State(name) in RESTING:
                return State(name)
        return self.state
