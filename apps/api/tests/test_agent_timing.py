from datetime import UTC, datetime

import pytest

from app.agent.timing import NodeExecutionError, timed_node


@pytest.mark.asyncio
@pytest.mark.parametrize("is_async", [True, False])
async def test_timed_node_captures_execution_failure(
    is_async: bool,
) -> None:
    def failing_node(state: dict) -> dict:
        raise RuntimeError("Simulated tool failure")

    async def failing_async_node(state: dict) -> dict:
        raise RuntimeError("Simulated tool failure")

    node = failing_async_node if is_async else failing_node

    wrapped_node = timed_node("knowledge_search", node)

    previous_timing = {
        "started_at": datetime.now(UTC),
        "completed_at": datetime.now(UTC),
    }

    state = {
        "node_timings": {
            "classification": previous_timing,
        },
    }

    with pytest.raises(NodeExecutionError) as exc_info:
        await wrapped_node(state)

    error = exc_info.value

    assert error.node_name == "knowledge_search"
    assert error.started_at <= error.completed_at

    assert error.completed_timings == {
        "classification": previous_timing,
    }

    assert isinstance(error.__cause__, RuntimeError)
    assert str(error) == "Workflow node 'knowledge_search' failed."
    assert "Simulated tool failure" not in str(error)
