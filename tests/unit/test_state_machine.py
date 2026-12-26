import pytest
from pilot.core.errors import IllegalTransition
from pilot.execution.states import ExecState, TERMINAL, TRANSITIONS, IntentState, INTENT_TRANSITIONS, check_transition, check_intent_transition


def test_terminal_states_have_no_exits():
    for s in TERMINAL: assert TRANSITIONS[s] == set()


def test_every_state_defined_and_reaches_a_terminal():
    assert set(TRANSITIONS) == set(ExecState)
    for s in ExecState:
        seen, stack = set(), [s]
        while stack:
            x = stack.pop()
            if x in seen: continue
            seen.add(x); stack.extend(TRANSITIONS[x])
        assert seen & TERMINAL, f"{s} cannot reach a terminal state"


@pytest.mark.parametrize("a,b", [("PENDING", "SUCCEEDED"), ("PENDING", "RETRY_WAIT"), ("SUCCEEDED", "RUNNING"), ("FAILED", "RUNNING"), ("CANCELLED", "PENDING"),
                                  ("RECONCILIATION_REQUIRED", "SUCCEEDED"), ("RETRY_WAIT", "SUCCEEDED"), ("AWAITING_APPROVAL", "SUCCEEDED")])
def test_illegal_execution_transitions(a, b):
    with pytest.raises(IllegalTransition): check_transition(a, b)


def test_success_only_reachable_from_running():
    assert [a for a, outs in TRANSITIONS.items() if ExecState.SUCCEEDED in outs] == [ExecState.RUNNING]


def test_reconciliation_cannot_skip_to_success_or_resume_blindly():
    assert TRANSITIONS[ExecState.RECONCILIATION_REQUIRED] == {ExecState.RUNNING, ExecState.FAILED, ExecState.CANCELLED}


def test_committed_intent_is_final_and_uncertain_cannot_be_replayed_in_flight():
    assert INTENT_TRANSITIONS[IntentState.COMMITTED_VERIFIED] == set()
    with pytest.raises(IllegalTransition): check_intent_transition("UNCERTAIN", "IN_FLIGHT")      # must reconcile (-> NOT_EXECUTED) first
    with pytest.raises(IllegalTransition): check_intent_transition("PLANNED", "COMMITTED_VERIFIED")
    check_intent_transition("UNCERTAIN", "NOT_EXECUTED"); check_intent_transition("NOT_EXECUTED", "IN_FLIGHT")
