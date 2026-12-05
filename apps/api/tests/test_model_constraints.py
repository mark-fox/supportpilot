from sqlalchemy import UniqueConstraint

from app.models import HumanReview


def test_human_review_enforces_one_review_per_agent_run() -> None:
    """Ensure each agent run can have only one human review."""

    constraints = [
        constraint
        for constraint in HumanReview.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    ]

    matching_constraints = [
        constraint
        for constraint in constraints
        if constraint.name == "uq_human_reviews_agent_run_id"
    ]

    assert len(matching_constraints) == 1

    constraint = matching_constraints[0]

    assert list(constraint.columns.keys()) == ["agent_run_id"]
