"""Determine which critical requirements still need clarification."""

from agent_factory.models import Progress, RequirementItem


def compute_progress(items: list[RequirementItem]) -> Progress | None:
    applicable = [item for item in items if item.required and item.status != "not_applicable"]
    if not applicable:
        return None
    pending = [item for item in applicable if item.status == "pending"]
    return Progress(done=len(applicable) - len(pending), total=len(applicable), pending=pending)
