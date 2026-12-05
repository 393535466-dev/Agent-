"""Export the actual compiled graph for a trusted validator."""

import json

from workflow.graph import get_graph


def main():
    graph = get_graph().get_graph()
    nodes = [node_id for node_id in graph.nodes if node_id not in {"__start__", "__end__"}]
    edges = [{"source": edge.source, "target": edge.target, "condition": edge.data}
             for edge in graph.edges
             if edge.source not in {"__start__", "__end__"} and edge.target not in {"__start__", "__end__"}]
    print(json.dumps({"nodes": nodes, "edges": edges, "mermaid": graph.draw_mermaid()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
