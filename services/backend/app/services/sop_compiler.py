"""SOP compiler — converts graph structure into SKILL.md text instructions.

The compiler performs:
1. Depth-first traversal from start_node_id to order the steps
2. Conditional edge grouping (by priority, with condition annotations)
3. Markdown generation (YAML front matter + flow sections)

Algorithm reference: StaffDeck GraphRules.ordered_nodes()
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.schemas.sop import SopInfo

logger = logging.getLogger(__name__)


def _ordered_nodes(
    nodes: list[dict],
    edges: list[dict],
    start_node_id: str | None,
) -> list[dict]:
    """DFS from start_node_id, following edges, to produce a linear execution order.

    Falls back to the first node if start_node_id is missing or invalid.
    Unvisited nodes are appended at the end (disconnected sub-graphs).
    """
    if not nodes:
        return []

    nodes_by_id = {n["node_id"]: n for n in nodes if n.get("node_id")}

    # Group edges by source, sorted by priority
    outgoing: dict[str, list[dict]] = {}
    for edge in edges:
        src = str(edge.get("source_node_id") or "")
        dst = str(edge.get("next_node_id") or "")
        if not src or not dst:
            continue
        outgoing.setdefault(src, []).append(edge)
    for src in outgoing:
        outgoing[src].sort(key=lambda e: int(e.get("priority") or 0))

    # Determine start node
    start = str(start_node_id or "").strip() if start_node_id else ""
    if not start or start not in nodes_by_id:
        start = str(nodes[0].get("node_id") or "")

    ordered: list[dict] = []
    visited: set[str] = set()

    def visit(node_id: str) -> None:
        if not node_id or node_id in visited:
            return
        node = nodes_by_id.get(node_id)
        if not node:
            return
        visited.add(node_id)
        ordered.append(node)
        for edge in outgoing.get(node_id, []):
            visit(str(edge.get("next_node_id") or ""))

    visit(start)

    # Append any unvisited nodes (disconnected sub-graphs)
    for node in nodes:
        nid = str(node.get("node_id") or "")
        if nid and nid not in visited:
            ordered.append(node)

    return ordered


def _outgoing_edges(edges: list[dict], source_node_id: str) -> list[dict]:
    """Get edges from a specific source node, sorted by priority."""
    result = [
        e for e in edges
        if str(e.get("source_node_id") or "") == source_node_id
    ]
    result.sort(key=lambda e: int(e.get("priority") or 0))
    return result


def _edge_condition(edge: dict) -> str:
    """Extract the condition string from an edge, normalised."""
    return str(edge.get("condition") or "").strip()


def _format_list(items: list[str], prefix: str = "- ") -> str:
    """Format a list of strings as markdown bullet points."""
    if not items:
        return ""
    return "\n".join(f"{prefix}{item}" for item in items)


def compile_sop_to_skill_md(sop: SopInfo) -> tuple[str, str]:
    """Compile a SOP graph into SKILL.md content and short_description.

    Args:
        sop: SopInfo containing nodes, edges, and metadata.

    Returns:
        (skill_md_content, short_description)
    """
    nodes = [n.model_dump() for n in sop.nodes]
    edges = [e.model_dump() for e in sop.edges]

    ordered = _ordered_nodes(nodes, edges, sop.start_node_id)

    # Build YAML front matter
    desc = sop.description or f"SOP: {sop.name}"
    short_desc = desc[:256] if len(desc) > 256 else desc
    skill_slug = f"sop-{sop.slug}"

    lines: list[str] = []
    lines.append("---")
    lines.append(f"name: {skill_slug}")
    lines.append(f"description: {desc}")
    lines.append("---")
    lines.append("")

    # Title
    lines.append(f"# {sop.name}")
    lines.append("")

    # Trigger conditions
    if sop.trigger_intents:
        lines.append("## 触发条件")
        lines.append("")
        lines.append("当用户提到以下内容时启动此流程：")
        lines.append(_format_list(sop.trigger_intents))
        lines.append("")

    # Goals
    if sop.goal:
        lines.append("## 流程目标")
        lines.append("")
        lines.append(_format_list(sop.goal))
        lines.append("")

    # Required info
    if sop.required_info:
        lines.append("## 必需信息")
        lines.append("")
        lines.append("整个流程需要收集以下信息：")
        lines.append(_format_list(sop.required_info))
        lines.append("")

    # Flow steps
    if ordered:
        lines.append("## 流程步骤")
        lines.append("")
        for idx, node in enumerate(ordered, 1):
            node_name = node.get("name", node.get("node_id", ""))
            node_type = node.get("type", "collect_info")
            instruction = node.get("instruction") or ""
            expected_info = node.get("expected_user_info") or []
            allowed_actions = node.get("allowed_actions") or []
            condition = node.get("condition") or ""

            lines.append(f"### 步骤 {idx}: {node_type} — {node_name}")

            if instruction:
                lines.append(f"- **指令**: {instruction}")
            if condition:
                lines.append(f"- **条件**: {condition}")
            if expected_info:
                lines.append(f"- **需要收集的信息**: {', '.join(expected_info)}")
            if allowed_actions:
                lines.append(f"- **允许的动作**: {', '.join(allowed_actions)}")

            # Outgoing edges for this node
            out_edges = _outgoing_edges(edges, node.get("node_id", ""))
            if out_edges:
                lines.append("- **后续步骤**:")
                for edge in out_edges:
                    target = edge.get("next_node_id", "")
                    edge_cond = _edge_condition(edge)
                    edge_label = edge.get("label") or ""
                    cond_text = f"如果 {edge_cond} → " if edge_cond else ""
                    label_text = f" ({edge_label})" if edge_label else ""
                    # Find target node name
                    target_node = next(
                        (n for n in nodes if n.get("node_id") == target), None
                    )
                    target_name = target_node.get("name", target) if target_node else target
                    lines.append(f"  - {cond_text}跳转到「{target_name}」{label_text}")

            lines.append("")

    # Conditional jump rules
    conditional_edges = [e for e in edges if _edge_condition(e)]
    if conditional_edges:
        lines.append("## 条件跳转规则")
        lines.append("")
        for edge in conditional_edges:
            src = edge.get("source_node_id", "")
            dst = edge.get("next_node_id", "")
            cond = _edge_condition(edge)
            src_node = next((n for n in nodes if n.get("node_id") == src), None)
            dst_node = next((n for n in nodes if n.get("node_id") == dst), None)
            src_name = src_node.get("name", src) if src_node else src
            dst_name = dst_node.get("name", dst) if dst_node else dst
            lines.append(f"- 「{src_name}」满足条件 [{cond}] → 跳转到「{dst_name}」")
        lines.append("")

    # Terminal conditions
    if sop.terminal_node_ids:
        lines.append("## 终止条件")
        lines.append("")
        lines.append("当以下任一条件满足时，流程结束：")
        terminal_items = []
        for tid in sop.terminal_node_ids:
            tnode = next((n for n in nodes if n.get("node_id") == tid), None)
            tname = tnode.get("name", tid) if tnode else tid
            terminal_items.append(f"步骤「{tname}」完成")
        lines.append(_format_list(terminal_items))
        lines.append("")

    skill_md = "\n".join(lines)

    logger.info(
        "compile_sop_to_skill_md: compiled SOP %s (%s) with %d nodes, %d edges",
        sop.id, sop.slug, len(nodes), len(edges),
    )

    return skill_md, short_desc
