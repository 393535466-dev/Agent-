"""Observable completeness rules for requirement clarification."""


def item(identifier, status, *, required=True):
    from agent_factory.models import RequirementItem

    return RequirementItem(
        id=identifier,
        label=identifier,
        status=status,
        required=required,
        value=None,
        source="user" if status == "confirmed" else "agent",
        reason="",
    )


def test_progress_counts_only_applicable_required_items():
    from agent_factory.requirements import compute_progress

    items = [
        item("goal", "confirmed"),
        item("model", "accepted"),
        item("tools", "pending"),
        item("payments", "not_applicable"),
        item("theme", "pending", required=False),
    ]

    result = compute_progress(items)

    assert result is not None
    assert (result.done, result.total) == (2, 3)
    assert [pending.id for pending in result.pending] == ["tools"]


def test_empty_or_inapplicable_requirements_are_not_reported_as_complete():
    from agent_factory.requirements import compute_progress

    assert compute_progress([]) is None
    assert compute_progress([item("theme", "pending", required=False)]) is None
    assert compute_progress([item("payment", "not_applicable")]) is None


def test_withdrawing_an_answer_returns_it_to_pending():
    from agent_factory.requirements import compute_progress

    current = item("goal", "confirmed")
    assert compute_progress([current]).done == 1

    withdrawn = current.model_copy(update={"status": "pending", "value": None})
    result = compute_progress([withdrawn])

    assert (result.done, result.total) == (0, 1)
    assert [pending.id for pending in result.pending] == ["goal"]
