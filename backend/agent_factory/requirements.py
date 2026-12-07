"""Determine which critical requirements still need clarification."""

import re

from agent_factory.models import Progress, ProjectSpec, RequirementItem


def compute_progress(items: list[RequirementItem]) -> Progress | None:
    applicable = [item for item in items if item.required and item.status != "not_applicable"]
    if not applicable:
        return None
    pending = [item for item in applicable if item.status == "pending"]
    return Progress(done=len(applicable) - len(pending), total=len(applicable), pending=pending)


def validate_requested_capabilities(spec: ProjectSpec, messages: list[dict[str, str]]) -> None:
    """Catch explicit requirements that a syntactically valid design could omit."""
    text = "。".join(message.get("content", "") for message in messages if message.get("role") == "user")
    sentences = re.split(r"[。；;\n]", text)
    positive_model = any(
        re.search(r"(?:调用|使用|接入|通过).{0,18}(?:模型|大模型|LLM)", sentence, re.IGNORECASE)
        and not re.search(r"(?:不|无需|不要|禁止|不需要).{0,6}(?:调用|使用|接入).{0,18}(?:模型|大模型|LLM)", sentence, re.IGNORECASE)
        for sentence in sentences
    )
    if positive_model and not any(node.kind == "llm" for node in spec.nodes):
        raise ValueError("用户明确要求调用模型，设计必须包含 llm 节点。")
    if re.search(r"统计.{0,4}字符(?:数|长度)?|字符(?:数|长度)?统计", text) and not any(
            node.kind == "tool" and node.tool == "count_text" for node in spec.nodes):
        raise ValueError("用户要求统计字符，设计必须包含 count_text 工具节点。")
    threshold = re.search(r"(?<!不)(?:超过|大于|多于)\s*(\d+)\s*(?:个)?字符", text)
    if threshold and not any(edge.condition == "length_gt:" + threshold.group(1) for edge in spec.edges):
        raise ValueError(f"用户要求按字符长度分支，需包含 length_gt:{threshold.group(1)} 条件。")
