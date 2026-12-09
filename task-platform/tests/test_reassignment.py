import pytest
from pydantic import ValidationError

from task_platform.reassignment import ReassignmentProbeInput, prepare_checkpoint


def test_prepare_checkpoint_marks_state_ready() -> None:
    assert prepare_checkpoint({"request_id": "test", "prepared": False}) == {
        "prepared": True
    }


def test_first_attempt_wait_has_reassignment_floor() -> None:
    with pytest.raises(ValidationError):
        ReassignmentProbeInput(request_id="test", first_attempt_wait_seconds=39)