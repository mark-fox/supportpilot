from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from inspect import isawaitable
from typing import TypedDict


class NodeTiming(TypedDict):
    """Actual execution timestamps for a workflow node."""

    started_at: datetime
    completed_at: datetime


def timed_node(
    node_name: str,
    node: Callable[..., dict | Awaitable[dict]],
) -> Callable[..., Awaitable[dict]]:
    """Wrap a synchronous or asynchronous workflow node with timing."""

    async def execute(state: dict) -> dict:
        started_at = datetime.now(UTC)

        result = node(state)

        if isawaitable(result):
            result = await result

        completed_at = datetime.now(UTC)

        return {
            **result,
            "node_timings": {
                **state["node_timings"],
                node_name: {
                    "started_at": started_at,
                    "completed_at": completed_at,
                },
            },
        }

    return execute
