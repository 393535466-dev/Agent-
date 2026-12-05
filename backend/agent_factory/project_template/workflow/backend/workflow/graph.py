"""Load the editable design and compile its LangGraph."""

from pathlib import Path

from agent_factory.models import ProjectSpec
from agent_factory.workflow_compiler import build_workflow

BACKEND = Path(__file__).resolve().parents[1]


def load_spec() -> ProjectSpec:
    spec = ProjectSpec.model_validate_json((BACKEND / "design.json").read_text(encoding="utf-8"))
    for node in spec.nodes:
        prompt = BACKEND / "prompts" / f"{node.id}.md"
        if prompt.is_file():
            node.prompt = prompt.read_text(encoding="utf-8")
        if node.tool == "custom_python":
            code = BACKEND / "nodes" / f"{node.id}.py"
            if not code.is_file() or code.is_symlink():
                raise ValueError(f"自定义节点 {node.id} 的代码文件缺失。")
            node.code = code.read_text(encoding="utf-8")
    return spec


def get_graph(checkpointer=None):
    return build_workflow(load_spec(), checkpointer=checkpointer)


if __name__ == "__main__":
    print(get_graph().get_graph().draw_mermaid())
