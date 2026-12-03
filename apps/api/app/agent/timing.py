from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from inspect import isawaitable
from typing import TypedDict


class NodeTiming(TypedDict):
    """Actual execution timestamps for a workflow node."""

    started_at: datetime
    completed_at: datetime


class NodeExecutionError(Exception):
    """A workflow node failed during execution."""

    def __init__(
        self,
        node_name: str,
        started_at: datetime,
        completed_at: datetime,
        completed_timings: dict[str, NodeTiming],
    ) -> None:
        self.node_name = node_name
        self.started_at = started_at
        self.completed_at = completed_at
        self.completed_timings = completed_timings

        super().__init__(f"Workflow node '{node_name}' failed.")


def timed_node(
    node_name: str,
    node: Callable[..., dict | Awaitable[dict]],
) -> Callable[..., Awaitable[dict]]:
    """Wrap a synchronous or asynchronous workflow node with timing."""

    async def execute(state: dict) -> dict:
        started_at = datetime.now(UTC)

        try:
            result = node(state)

            if isawaitable(result):
                result = await result

        except Exception as exc:
            raise NodeExecutionError(
                node_name=node_name,
                started_at=started_at,
                completed_at=datetime.now(UTC),
                completed_timings=dict(state["node_timings"]),
            ) from exc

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
