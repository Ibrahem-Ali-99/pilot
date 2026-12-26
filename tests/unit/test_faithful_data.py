"""Data that one step hands to the next is never altered. Found by the Phase 6 blind run: a 20000-character address was cut to 200
characters, written, verified against the same cut copy and reported as success."""
import asyncio

import pytest

from pilot.core.errors import PilotError
from pilot.evidence.sanitize import carry, sanitize
from pilot.execution.runner import Runner
from pilot.workflows.models import VerifyStep


@pytest.mark.parametrize("value", [{"address": "x" * 201}, {"address": "x" * 4000}, {"lines": [{"sku": "A", "qty": 1}] * 41}, {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}}])
def test_real_sized_data_is_carried_unchanged(value):
    assert carry(value) == value


@pytest.mark.parametrize("value", [{"address": "x" * 4001}, {"lines": [1] * 501}, {"session_token": "abc"}, {"note": "Bearer abc.def"}])
def test_data_that_cannot_be_carried_faithfully_stops_the_step_instead_of_being_altered(value):
    with pytest.raises(PilotError) as e:
        carry(value)
    assert str(e.value.category) == "VALIDATION" and not e.value.mutation_possible


def test_evidence_is_still_bounded_and_redacted():
    assert sanitize({"a": "x" * 500, "password": "p"}) == {"a": "x" * 200, "password": "<redacted>"}


def test_the_checkpoint_a_restart_resumes_from_holds_the_full_value():
    class Co:
        saved: dict = {}

        async def record_step(self, cl, step_id, state, output, event):
            self.saved = output

    co = Co()
    runner = Runner.__new__(Runner); runner.co = co
    step = VerifyStep.model_validate({"id": "v", "action": "verify.check", "failure_message": "no", "checks": [{"op": "exists", "left": {"ref": "input.long"}}],
                                      "output_map": {"long": {"ref": "input.long"}}})
    out = asyncio.run(runner._execute_step(None, None, step, {"input": {"long": "y" * 900}, "steps": {}}, {}))
    assert out["long"] == co.saved["long"] == "y" * 900
