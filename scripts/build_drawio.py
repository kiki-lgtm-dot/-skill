#!/usr/bin/env python3
"""Build a conservative Feishu-importable Draw.io file from a confirmed flow IR."""

from __future__ import annotations

import argparse
import math
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from flow_ir import (
    atomic_write_bytes,
    load_json,
    semantic_sha256,
    validate_ir,
    verify_confirmation,
)


NODE_STYLES = {
    "start": "ellipse;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#E1F5E9;strokeColor=#2A8F55;strokeWidth=2;",
    "process": "rounded=1;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#E8F3FF;strokeColor=#3370FF;strokeWidth=1;",
    "decision": "rhombus;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#FFF3D6;strokeColor=#D58A00;strokeWidth=1;",
    "merge": "rhombus;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#F5F5F5;strokeColor=#646A73;strokeWidth=1;",
    "end": "ellipse;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#FDE2E2;strokeColor=#D83931;strokeWidth=2;",
    "subprocess": "rounded=1;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;double=1;fillColor=#F0E8FF;strokeColor=#7F4CC9;strokeWidth=1;",
    "document": "shape=document;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;boundedLbl=1;fillColor=#E8F3FF;strokeColor=#3370FF;strokeWidth=1;",
    "data": "shape=parallelogram;perimeter=parallelogramPerimeter;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#E1F5E9;strokeColor=#2A8F55;strokeWidth=1;",
}
EDGE_STYLE = "edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;html=0;endArrow=block;endFill=1;strokeColor=#646A73;strokeWidth=1;"
LANE_LR_STYLE = "swimlane;horizontal=0;startSize=44;whiteSpace=wrap;html=0;rounded=0;fillColor=#F5F6F7;swimlaneFillColor=#FFFFFF;strokeColor=#8F959E;"
LANE_TB_STYLE = "swimlane;horizontal=1;startSize=36;whiteSpace=wrap;html=0;rounded=0;fillColor=#F5F6F7;swimlaneFillColor=#FFFFFF;strokeColor=#8F959E;"

MAX_COORDINATE = 100_000


def node_cell_id(node_id: str) -> str:
    return f"node_{node_id}"


def edge_cell_id(edge_id: str) -> str:
    return f"edge_{edge_id}"


def lane_cell_id(lane_id: str) -> str:
    return f"lane_{lane_id}"


def _node_size(node: dict[str, Any]) -> tuple[int, int]:
    kind = node["kind"]
    label = node["label"]
    logical_lines = label.splitlines() or [""]
    visual_lines = sum(max(1, math.ceil(len(line) / 18)) for line in logical_lines)
    if kind in {"start", "end"}:
        width, base_height = 120, 60
    elif kind in {"decision", "merge"}:
        width, base_height = 150, 90
    elif kind == "document":
        width, base_height = 170, 80
    else:
        width, base_height = 170, 64
    width = min(230, max(width, 100 + min(len(max(logical_lines, key=len, default="")), 30) * 4))
    height = min(140, max(base_height, 32 + visual_lines * 18))
    return width, height


def _strongly_connected_components(
    node_ids: list[str], adjacency: dict[str, list[str]], order: dict[str, int]
) -> list[list[str]]:
    """Tarjan SCCs, deterministic for stable layout in graphs with loops."""

    index = 0
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[list[str]] = []

    def visit(node_id: str) -> None:
        nonlocal index
        indices[node_id] = index
        lowlinks[node_id] = index
        index += 1
        stack.append(node_id)
        on_stack.add(node_id)

        for target in sorted(adjacency[node_id], key=order.get):
            if target not in indices:
                visit(target)
                lowlinks[node_id] = min(lowlinks[node_id], lowlinks[target])
            elif target in on_stack:
                lowlinks[node_id] = min(lowlinks[node_id], indices[target])

        if lowlinks[node_id] == indices[node_id]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node_id:
                    break
            component.sort(key=order.get)
            components.append(component)

    for node_id in node_ids:
        if node_id not in indices:
            visit(node_id)
    components.sort(key=lambda members: min(order[item] for item in members))
    return components


def _rank_nodes(data: dict[str, Any]) -> dict[str, int]:
    node_ids = [node["id"] for node in data["nodes"]]
    order = {node_id: index for index, node_id in enumerate(node_ids)}
    adjacency: dict[str, list[str]] = {node_id: [] for node_id in node_ids}
    for edge in data["edges"]:
        adjacency[edge["from"]].append(edge["to"])

    components = _strongly_connected_components(node_ids, adjacency, order)
    component_of = {
        node_id: component_index
        for component_index, members in enumerate(components)
        for node_id in members
    }
    dag: dict[int, set[int]] = {index: set() for index in range(len(components))}
    indegree = {index: 0 for index in range(len(components))}
    for source, targets in adjacency.items():
        source_component = component_of[source]
        for target in targets:
            target_component = component_of[target]
            if source_component != target_component and target_component not in dag[source_component]:
                dag[source_component].add(target_component)
                indegree[target_component] += 1

    component_order = {
        index: min(order[node_id] for node_id in members)
        for index, members in enumerate(components)
    }
    queue = [component for component, degree in indegree.items() if degree == 0]
    queue.sort(key=component_order.get)
    ranks = {component: 0 for component in range(len(components))}
    while queue:
        component = queue.pop(0)
        for target in sorted(dag[component], key=component_order.get):
            ranks[target] = max(ranks[target], ranks[component] + 1)
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
                queue.sort(key=component_order.get)
    return {node_id: ranks[component_of[node_id]] for node_id in node_ids}


def _layout_without_lanes(
    data: dict[str, Any], ranks: dict[str, int]
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], int, int]:
    direction = data["direction"]
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for node in data["nodes"]:
        groups[ranks[node["id"]]].append(node)

    positions: dict[str, dict[str, Any]] = {}
    max_x = 0
    max_y = 0
    for rank in sorted(groups):
        for slot, node in enumerate(groups[rank]):
            width, height = _node_size(node)
            if direction == "LR":
                x, y = 40 + rank * 270, 40 + slot * 150
            else:
                x, y = 40 + slot * 250, 40 + rank * 170
            positions[node["id"]] = {
                "x": x,
                "y": y,
                "width": width,
                "height": height,
                "parent": "1",
                "global_x": x,
                "global_y": y,
            }
            max_x = max(max_x, x + width)
            max_y = max(max_y, y + height)
    return positions, [], max_x + 40, max_y + 40


def _layout_with_lanes(
    data: dict[str, Any], ranks: dict[str, int]
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], int, int]:
    direction = data["direction"]
    nodes_by_lane: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in data["nodes"]:
        nodes_by_lane[node["lane"]].append(node)

    positions: dict[str, dict[str, Any]] = {}
    lane_geometries: list[dict[str, Any]] = []
    max_rank = max(ranks.values(), default=0)

    if direction == "LR":
        lane_width = max(420, 100 + (max_rank + 1) * 270)
        lane_y = 30
        for lane in data["lanes"]:
            lane_nodes = nodes_by_lane[lane["id"]]
            by_rank: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for node in lane_nodes:
                by_rank[ranks[node["id"]]].append(node)
            max_slots = max((len(items) for items in by_rank.values()), default=1)
            lane_height = max(150, 55 + max_slots * 140)
            geometry = {
                "id": lane["id"],
                "label": lane["label"],
                "x": 30,
                "y": lane_y,
                "width": lane_width,
                "height": lane_height,
                "style": LANE_LR_STYLE,
            }
            lane_geometries.append(geometry)
            for rank in sorted(by_rank):
                for slot, node in enumerate(by_rank[rank]):
                    width, height = _node_size(node)
                    x = 70 + rank * 270
                    y = 35 + slot * 140
                    positions[node["id"]] = {
                        "x": x,
                        "y": y,
                        "width": width,
                        "height": height,
                        "parent": lane_cell_id(lane["id"]),
                        "global_x": geometry["x"] + x,
                        "global_y": geometry["y"] + y,
                    }
            lane_y += lane_height + 20
        return positions, lane_geometries, lane_width + 60, lane_y + 10

    lane_x = 30
    lane_height = max(420, 85 + (max_rank + 1) * 170)
    for lane in data["lanes"]:
        lane_nodes = nodes_by_lane[lane["id"]]
        by_rank = defaultdict(list)
        for node in lane_nodes:
            by_rank[ranks[node["id"]]].append(node)
        max_slots = max((len(items) for items in by_rank.values()), default=1)
        lane_width = max(250, 40 + max_slots * 240)
        geometry = {
            "id": lane["id"],
            "label": lane["label"],
            "x": lane_x,
            "y": 30,
            "width": lane_width,
            "height": lane_height,
            "style": LANE_TB_STYLE,
        }
        lane_geometries.append(geometry)
        for rank in sorted(by_rank):
            for slot, node in enumerate(by_rank[rank]):
                width, height = _node_size(node)
                x = 35 + slot * 240
                y = 60 + rank * 170
                positions[node["id"]] = {
                    "x": x,
                    "y": y,
                    "width": width,
                    "height": height,
                    "parent": lane_cell_id(lane["id"]),
                    "global_x": geometry["x"] + x,
                    "global_y": geometry["y"] + y,
                }
        lane_x += lane_width + 20
    return positions, lane_geometries, lane_x + 10, lane_height + 60


def _add_geometry(
    cell: ET.Element,
    *,
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
    relative: bool = False,
) -> ET.Element:
    attributes: dict[str, str] = {"as": "geometry"}
    if relative:
        attributes["relative"] = "1"
    else:
        attributes.update(
            {
                "x": str(x),
                "y": str(y),
                "width": str(width),
                "height": str(height),
            }
        )
    return ET.SubElement(cell, "mxGeometry", attributes)


def build_drawio_xml(data: dict[str, Any], confirmation: dict[str, Any]) -> bytes:
    errors, _warnings = validate_ir(data, confirm_ready=True)
    errors.extend(verify_confirmation(data, confirmation))
    if errors:
        rendered = "; ".join(f"{item['path']}: {item['message']}" for item in errors[:10])
        raise ValueError(f"Confirmed IR validation failed: {rendered}")

    ranks = _rank_nodes(data)
    if data["lanes"]:
        positions, lanes, content_width, content_height = _layout_with_lanes(data, ranks)
    else:
        positions, lanes, content_width, content_height = _layout_without_lanes(data, ranks)

    if content_width > MAX_COORDINATE or content_height > MAX_COORDINATE:
        raise ValueError("Computed diagram dimensions exceed the safe coordinate limit")

    page_width = max(1169, int(math.ceil((content_width + 80) / 10.0) * 10))
    page_height = max(827, int(math.ceil((content_height + 80) / 10.0) * 10))
    semantic_hash = semantic_sha256(data)

    mxfile = ET.Element("mxfile", {"host": "app.diagrams.net", "compressed": "false", "pages": "1"})
    diagram = ET.SubElement(
        mxfile,
        "diagram",
        {"id": f"flow-{semantic_hash[:12]}", "name": data["title"][:200]},
    )
    model = ET.SubElement(
        diagram,
        "mxGraphModel",
        {
            "dx": "0",
            "dy": "0",
            "grid": "1",
            "gridSize": "10",
            "guides": "1",
            "tooltips": "1",
            "connect": "1",
            "arrows": "1",
            "fold": "1",
            "page": "1",
            "pageScale": "1",
            "pageWidth": str(page_width),
            "pageHeight": str(page_height),
            "math": "0",
            "shadow": "0",
        },
    )
    graph_root = ET.SubElement(model, "root")
    ET.SubElement(graph_root, "mxCell", {"id": "0"})
    ET.SubElement(graph_root, "mxCell", {"id": "1", "parent": "0"})

    for lane in lanes:
        cell = ET.SubElement(
            graph_root,
            "mxCell",
            {
                "id": lane_cell_id(lane["id"]),
                "value": lane["label"],
                "style": lane["style"],
                "vertex": "1",
                "parent": "1",
            },
        )
        _add_geometry(
            cell,
            x=lane["x"],
            y=lane["y"],
            width=lane["width"],
            height=lane["height"],
        )

    for node in data["nodes"]:
        position = positions[node["id"]]
        cell = ET.SubElement(
            graph_root,
            "mxCell",
            {
                "id": node_cell_id(node["id"]),
                "value": node["label"],
                "style": NODE_STYLES[node["kind"]],
                "vertex": "1",
                "parent": position["parent"],
            },
        )
        _add_geometry(
            cell,
            x=position["x"],
            y=position["y"],
            width=position["width"],
            height=position["height"],
        )

    for edge in data["edges"]:
        cell = ET.SubElement(
            graph_root,
            "mxCell",
            {
                "id": edge_cell_id(edge["id"]),
                "value": edge["label"],
                "style": EDGE_STYLE,
                "edge": "1",
                "parent": "1",
                "source": node_cell_id(edge["from"]),
                "target": node_cell_id(edge["to"]),
            },
        )
        geometry = _add_geometry(cell, relative=True)

        # Give self-loops an explicit outer control point; keep ordinary edges editable and auto-routed.
        if edge["from"] == edge["to"]:
            position = positions[edge["from"]]
            points = ET.SubElement(geometry, "Array", {"as": "points"})
            ET.SubElement(
                points,
                "mxPoint",
                {
                    "x": str(max(0, position["global_x"] + position["width"] + 60)),
                    "y": str(max(0, position["global_y"] - 45)),
                },
            )

    ET.indent(mxfile, space="  ")
    return ET.tostring(mxfile, encoding="utf-8", xml_declaration=True, short_empty_elements=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ir", required=True, help="Path to confirmed flow IR JSON")
    parser.add_argument("--confirmation", required=True, help="Path to confirmation JSON")
    parser.add_argument(
        "--confirmed",
        action="store_true",
        help="Explicit acknowledgement that the user confirmed the current IR version",
    )
    parser.add_argument("--output", required=True, help="Output .drawio path")
    parser.add_argument("--overwrite", action="store_true", help="Replace an existing output file")
    args = parser.parse_args()

    if not args.confirmed:
        print("ERROR: refusing to generate before explicit --confirmed acknowledgement", file=sys.stderr)
        return 2
    if Path(args.output).suffix.lower() != ".drawio":
        print("ERROR: output path must use the .drawio extension", file=sys.stderr)
        return 2

    try:
        data = load_json(args.ir)
        confirmation = load_json(args.confirmation)
        payload = build_drawio_xml(data, confirmation)
        atomic_write_bytes(args.output, payload, overwrite=args.overwrite)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"GENERATED: {args.output} (v{data['revision']}, {len(data['nodes'])} nodes, "
        f"{len(data['edges'])} edges, semantic_sha256={semantic_sha256(data)})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
