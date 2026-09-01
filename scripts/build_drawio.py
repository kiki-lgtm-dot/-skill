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
    INVALID_XML_CHAR_RE,
    MAX_LABEL_CHARS,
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
# Third-party importers may recompute `orthogonalEdgeStyle` and discard the
# original route. `noEdgeStyle=1` makes the mxGeometry waypoints authoritative.
EDGE_STYLE = "noEdgeStyle=1;orthogonal=1;rounded=0;html=0;endArrow=block;endFill=1;strokeColor=#646A73;strokeWidth=1;"
LANE_LR_STYLE = "swimlane;horizontal=0;startSize=44;whiteSpace=wrap;html=0;rounded=0;fillColor=#F5F6F7;swimlaneFillColor=#FFFFFF;strokeColor=#8F959E;"
LANE_TB_STYLE = "swimlane;horizontal=1;startSize=36;whiteSpace=wrap;html=0;rounded=0;fillColor=#F5F6F7;swimlaneFillColor=#FFFFFF;strokeColor=#8F959E;"

STRUCTURED_NODE_STYLES = {
    "layer": "rounded=1;arcSize=15;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#FFFFFF;strokeColor=#E9E9E9;strokeWidth=2;",
    "left_band": "rounded=1;arcSize=15;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#FFFFFF;strokeColor=#D9DDE3;strokeWidth=1;dashed=1;dashPattern=3 3;",
    "right_band": "rounded=1;arcSize=15;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#FFFFFF;strokeColor=#292929;strokeWidth=3;",
    "context_frame": "rounded=1;arcSize=12;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#FFFFFF;strokeColor=#292929;strokeWidth=2;",
    "pill_node": "rounded=1;arcSize=50;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#F7F7F8;strokeColor=#E3E3E3;strokeWidth=1;",
}
PRESENTATION_STYLES = {
    "title": "text;whiteSpace=wrap;html=0;align=left;verticalAlign=middle;fontSize=26;fontStyle=1;fontColor=#111111;strokeColor=none;fillColor=none;",
    "subtitle": "text;whiteSpace=wrap;html=0;align=left;verticalAlign=middle;fontSize=17;fontColor=#687080;strokeColor=none;fillColor=none;",
    "step_title": "text;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fontSize=20;fontStyle=0;fontColor=#171717;strokeColor=none;fillColor=none;",
    "pill": "rounded=1;arcSize=50;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fontSize=20;fontColor=#171717;fillColor=#F7F7F8;strokeColor=#ECECEC;strokeWidth=1;spacing=4;",
    "card": "rounded=1;arcSize=18;whiteSpace=wrap;html=0;align=center;verticalAlign=middle;fillColor=#FFFFFF;strokeColor=#EDEDED;strokeWidth=1;",
    "card_title": "text;whiteSpace=wrap;html=0;align=left;verticalAlign=middle;fontSize=22;fontStyle=1;fontColor=#111111;strokeColor=none;fillColor=none;",
    "card_subtitle": "text;whiteSpace=wrap;html=0;align=left;verticalAlign=middle;fontSize=14;fontColor=#A3A7AE;strokeColor=none;fillColor=none;",
    "note": "text;whiteSpace=wrap;html=0;align=left;verticalAlign=middle;fontSize=16;fontColor=#687080;strokeColor=none;fillColor=none;",
}

MAX_COORDINATE = 100_000
MAX_PRESENTATION_VISUALS = 250
MAX_EDGE_WAYPOINTS = 12
EDGE_STUB = 8.0
EDGE_CLEARANCE = 4.0
CONTEXT_FRAME_INSET = 8
MIN_CONTEXT_FRAME_WIDTH = 240
MIN_CONTEXT_FRAME_HEIGHT = 160
MIN_PILL_NODE_WIDTH = 80
MIN_PILL_NODE_HEIGHT = 40


def node_cell_id(node_id: str) -> str:
    return f"node_{node_id}"


def edge_cell_id(edge_id: str) -> str:
    return f"edge_{edge_id}"


def lane_cell_id(lane_id: str) -> str:
    return f"lane_{lane_id}"


def visual_cell_id(visual_id: str) -> str:
    return f"visual_{visual_id}"


def presentation_fragments_by_owner(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Derive display text together with its confirmed line/group position."""

    result: dict[str, list[dict[str, Any]]] = {}
    for node in data["nodes"]:
        lines = node["label"].splitlines() or [""]
        first = lines[0]
        grouped_tokens: list[list[str]] = []
        if "（" in first and first.endswith("）"):
            heading, detail = first.split("（", 1)
            grouped_tokens.append([heading, detail[:-1]])
        elif " L" in first and " · " in first:
            split_at = first.find(" L")
            grouped_tokens.append([first[:split_at], first[split_at + 1 :]])
        else:
            grouped_tokens.append([first])
        for line in lines[1:]:
            grouped_tokens.append(line.split("｜"))

        fragments: list[dict[str, Any]] = []
        for line_index, group in enumerate(grouped_tokens):
            normalized_group = [token.strip() for token in group if token.strip()]
            for part_index, token in enumerate(normalized_group):
                fragments.append(
                    {
                        "text": token,
                        "line": line_index,
                        "part": part_index,
                        "parts": len(normalized_group),
                    }
                )
        if not fragments:
            raise ValueError(f"presentation cannot derive visible tokens for node {node['id']}")
        result[node["id"]] = fragments
    return result


def presentation_tokens_by_owner(data: dict[str, Any]) -> dict[str, list[str]]:
    """Return legacy label fragments; structured manifests use content groups."""

    return {
        owner: [fragment["text"] for fragment in fragments]
        for owner, fragments in presentation_fragments_by_owner(data).items()
    }


def presentation_groups_by_owner(
    data: dict[str, Any],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Return confirmed content groups keyed by owner and stable group ID."""

    result: dict[str, dict[str, dict[str, Any]]] = {}
    for node in data["nodes"]:
        groups = node.get("content_groups")
        if not isinstance(groups, list) or not groups:
            raise ValueError(
                f"structured presentation requires confirmed content_groups for node {node['id']}"
            )
        result[node["id"]] = {group["id"]: group for group in groups}
    return result


def presentation_group_fields(group: dict[str, Any]) -> list[tuple[str | None, str]]:
    """Return every required manifest field and its default visual kind."""

    kind = group["kind"]
    if kind == "heading":
        fields: list[tuple[str | None, str]] = [("title", "title")]
        if "subtitle" in group:
            fields.append(("subtitle", "subtitle"))
        return fields
    if kind == "pill":
        return [("text", "pill")]
    if kind == "card":
        fields = [(None, "card"), ("title", "card_title")]
        if "subtitle" in group:
            fields.append(("subtitle", "card_subtitle"))
        return fields
    if kind == "note":
        return [("text", "note")]
    raise ValueError(f"unsupported presentation content group kind: {kind}")


def presentation_expected_visual_kind(
    group: dict[str, Any], field: str | None, box_kind: str
) -> str | None:
    """Return the only visual kind allowed for this confirmed field and node box."""

    expected = dict(presentation_group_fields(group)).get(field)
    if box_kind == "pill_node" and group["kind"] == "heading" and field == "title":
        return "step_title"
    return expected


def presentation_visual_value(
    groups_by_owner: dict[str, dict[str, dict[str, Any]]], visual: dict[str, Any]
) -> str:
    field = visual["field"]
    if field is None:
        return ""
    return groups_by_owner[visual["owner"]][visual["group"]][field]


def _presentation_number(value: Any, *, positive: bool = False, unit: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("presentation geometry and anchors must be numbers")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("presentation geometry and anchors must be finite")
    if positive and number <= 0:
        raise ValueError("presentation width and height must be positive")
    if not positive and not unit and number < 0:
        raise ValueError("presentation coordinates must be nonnegative")
    if unit and not 0 <= number <= 1:
        raise ValueError("presentation edge anchors must be between 0 and 1")
    if abs(number) > MAX_COORDINATE:
        raise ValueError("presentation geometry exceeds the safe coordinate limit")
    return number


def _presentation_geometry(item: dict[str, Any], *, page_width: float, page_height: float) -> None:
    x = _presentation_number(item.get("x"))
    y = _presentation_number(item.get("y"))
    width = _presentation_number(item.get("width"), positive=True)
    height = _presentation_number(item.get("height"), positive=True)
    if x + width > page_width or y + height > page_height:
        raise ValueError("presentation element falls outside the declared page")


def _presentation_overlaps(left: dict[str, Any], right: dict[str, Any]) -> bool:
    overlap_x = min(left["x"] + left["width"], right["x"] + right["width"]) - max(
        left["x"], right["x"]
    )
    overlap_y = min(left["y"] + left["height"], right["y"] + right["height"]) - max(
        left["y"], right["y"]
    )
    return overlap_x > 0 and overlap_y > 0


def _presentation_contains(
    container: dict[str, Any], item: dict[str, Any], *, inset: float = 0
) -> bool:
    return (
        item["x"] >= container["x"] + inset
        and item["y"] >= container["y"] + inset
        and item["x"] + item["width"]
        <= container["x"] + container["width"] - inset
        and item["y"] + item["height"]
        <= container["y"] + container["height"] - inset
    )


def validate_presentation(data: dict[str, Any], presentation: dict[str, Any]) -> None:
    """Validate a layout-only overlay bound to an already confirmed semantic IR."""

    if not isinstance(presentation, dict):
        raise ValueError("presentation must be a JSON object")
    expected_top = {
        "schema_version",
        "profile",
        "semantic_sha256",
        "page",
        "node_boxes",
        "visuals",
        "edge_anchors",
    }
    if set(presentation) != expected_top:
        raise ValueError("presentation top-level fields do not match the required schema")
    if presentation.get("schema_version") != "1.0" or presentation.get("profile") != "absolute-flat-v1":
        raise ValueError("unsupported presentation schema or profile")
    if presentation.get("semantic_sha256") != semantic_sha256(data):
        raise ValueError("presentation semantic_sha256 does not match the confirmed IR")
    if data.get("lanes"):
        raise ValueError("absolute-flat presentation does not support IR swimlanes")

    page = presentation.get("page")
    if not isinstance(page, dict) or set(page) != {"width", "height"}:
        raise ValueError("presentation page must contain exactly width and height")
    page_width = _presentation_number(page["width"], positive=True)
    page_height = _presentation_number(page["height"], positive=True)

    node_by_id = {item["id"]: item for item in data["nodes"]}
    node_ids = set(node_by_id)
    edge_ids = {item["id"] for item in data["edges"]}
    incident_node_ids = {
        endpoint
        for edge in data["edges"]
        for endpoint in (edge["from"], edge["to"])
    }

    node_boxes = presentation.get("node_boxes")
    if not isinstance(node_boxes, list) or len(node_boxes) != len(node_ids):
        raise ValueError("presentation must define exactly one node box for every IR node")
    seen_nodes: set[str] = set()
    node_box_by_id: dict[str, dict[str, Any]] = {}
    for item in node_boxes:
        if not isinstance(item, dict) or set(item) != {
            "node_id",
            "box_kind",
            "x",
            "y",
            "width",
            "height",
        }:
            raise ValueError("invalid presentation node box fields")
        node_id = item.get("node_id")
        if node_id not in node_ids or node_id in seen_nodes:
            raise ValueError("presentation node boxes contain an unknown or duplicate node_id")
        if item.get("box_kind") not in STRUCTURED_NODE_STYLES:
            raise ValueError("presentation node box uses an unknown box_kind")
        _presentation_geometry(item, page_width=page_width, page_height=page_height)
        if item["box_kind"] == "context_frame":
            if node_by_id[node_id]["kind"] != "subprocess":
                raise ValueError("context_frame must own an IR subprocess node")
            if node_id in incident_node_ids:
                raise ValueError("context_frame must be an isolated context node")
            if (
                item["width"] < MIN_CONTEXT_FRAME_WIDTH
                or item["height"] < MIN_CONTEXT_FRAME_HEIGHT
            ):
                raise ValueError("context_frame is too small")
        elif item["box_kind"] == "pill_node":
            if node_by_id[node_id]["kind"] != "process":
                raise ValueError("pill_node may only own an IR process node")
            if (
                item["width"] < MIN_PILL_NODE_WIDTH
                or item["height"] < MIN_PILL_NODE_HEIGHT
            ):
                raise ValueError("pill_node is too small")
        seen_nodes.add(node_id)
        node_box_by_id[node_id] = item

    frame_children: dict[str, set[str]] = {
        node_id: set()
        for node_id, box in node_box_by_id.items()
        if box["box_kind"] == "context_frame"
    }
    child_frames: dict[str, set[str]] = defaultdict(set)
    ordered_boxes = list(node_box_by_id.items())
    for left_index, (left_id, left) in enumerate(ordered_boxes):
        for right_id, right in ordered_boxes[left_index + 1 :]:
            if not _presentation_overlaps(left, right):
                continue
            left_is_frame = left["box_kind"] == "context_frame"
            right_is_frame = right["box_kind"] == "context_frame"
            if left_is_frame == right_is_frame:
                raise ValueError(f"presentation node boxes overlap: {left_id}, {right_id}")
            if left_is_frame:
                frame_id, frame = left_id, left
                child_id, child = right_id, right
            else:
                frame_id, frame = right_id, right
                child_id, child = left_id, left
            if child["box_kind"] != "pill_node":
                raise ValueError("context_frame may contain only pill_node boxes")
            if not _presentation_contains(frame, child, inset=CONTEXT_FRAME_INSET):
                raise ValueError("context_frame and pill_node may not partially overlap")
            frame_children[frame_id].add(child_id)
            child_frames[child_id].add(frame_id)
    if any(not children for children in frame_children.values()):
        raise ValueError("context_frame must contain at least one pill_node")
    if any(len(frames) > 1 for frames in child_frames.values()):
        raise ValueError("pill_node may belong to at most one context_frame")

    visuals = presentation.get("visuals")
    if not isinstance(visuals, list) or not visuals or len(visuals) > MAX_PRESENTATION_VISUALS:
        raise ValueError(f"presentation visuals must contain 1-{MAX_PRESENTATION_VISUALS} items")
    groups_by_owner = presentation_groups_by_owner(data)
    expected_refs: dict[str, set[tuple[str, str | None]]] = {
        owner: {
            (group_id, field)
            for group_id, group in groups.items()
            for field, _kind in presentation_group_fields(group)
        }
        for owner, groups in groups_by_owner.items()
    }
    used_refs: dict[str, set[tuple[str, str | None]]] = {
        node_id: set() for node_id in node_ids
    }
    visuals_by_ref: dict[
        str, dict[tuple[str, str | None], dict[str, Any]]
    ] = {node_id: {} for node_id in node_ids}
    visuals_by_owner: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in node_ids}
    for node_id, box in node_box_by_id.items():
        if box["box_kind"] != "pill_node":
            continue
        groups = list(groups_by_owner[node_id].values())
        if (
            len(groups) != 1
            or groups[0]["kind"] != "heading"
            or "subtitle" in groups[0]
        ):
            raise ValueError("pill_node must contain exactly one title-only heading")
    seen_visuals: set[str] = set()
    visual_owners: set[str] = set()
    for item in visuals:
        if not isinstance(item, dict) or set(item) != {
            "id",
            "owner",
            "kind",
            "group",
            "field",
            "x",
            "y",
            "width",
            "height",
        }:
            raise ValueError("invalid presentation visual fields")
        visual_id = item.get("id")
        if not isinstance(visual_id, str) or not visual_id or len(visual_id) > 120:
            raise ValueError("presentation visual id is invalid")
        if any(not (character.isalnum() or character in "_-.:") for character in visual_id):
            raise ValueError("presentation visual id contains unsafe characters")
        if visual_id in seen_visuals:
            raise ValueError("presentation visual ids must be unique")
        if item.get("owner") not in node_ids:
            raise ValueError("presentation visual owner must reference an IR node")
        if item.get("kind") not in PRESENTATION_STYLES:
            raise ValueError("presentation visual uses an unknown kind")
        group_id = item.get("group")
        field = item.get("field")
        groups = groups_by_owner[item["owner"]]
        if not isinstance(group_id, str) or group_id not in groups:
            raise ValueError("presentation visual group must reference a confirmed content group")
        if field is not None and (not isinstance(field, str) or field not in {"title", "subtitle", "text"}):
            raise ValueError("presentation visual field must be null, title, subtitle, or text")
        ref = (group_id, field)
        expected_kind = presentation_expected_visual_kind(
            groups[group_id], field, node_box_by_id[item["owner"]]["box_kind"]
        )
        if expected_kind is None or item["kind"] != expected_kind:
            raise ValueError("presentation visual kind/field does not match its confirmed content group")
        if ref in used_refs[item["owner"]]:
            raise ValueError("each confirmed content-group field must be rendered exactly once")
        used_refs[item["owner"]].add(ref)
        visuals_by_ref[item["owner"]][ref] = item
        value = presentation_visual_value(groups_by_owner, item)
        if len(value) > MAX_LABEL_CHARS or INVALID_XML_CHAR_RE.search(value):
            raise ValueError("derived presentation visual value is invalid")
        _presentation_geometry(item, page_width=page_width, page_height=page_height)
        if item["kind"] == "card":
            if item["width"] < 80 or item["height"] < 40:
                raise ValueError("presentation card backgrounds are too small to be visible")
        elif item["width"] < 40 or item["height"] < 18:
            raise ValueError("presentation content visuals are too small to be readable")
        owner_box = node_box_by_id[item["owner"]]
        if not (
            item["x"] >= owner_box["x"]
            and item["y"] >= owner_box["y"]
            and item["x"] + item["width"] <= owner_box["x"] + owner_box["width"]
            and item["y"] + item["height"] <= owner_box["y"] + owner_box["height"]
        ):
            raise ValueError("presentation visual must stay inside its owner node box")
        seen_visuals.add(visual_id)
        visual_owners.add(item["owner"])
        visuals_by_owner[item["owner"]].append(item)
    if visual_owners != node_ids:
        raise ValueError("every IR node must own at least one presentation visual")
    for node_id, refs in expected_refs.items():
        if used_refs[node_id] != refs:
            raise ValueError(
                f"presentation must render every confirmed content-group field exactly once for {node_id}"
            )

    for frame_id, child_ids in frame_children.items():
        for visual in visuals_by_owner[frame_id]:
            for child_id in child_ids:
                if _presentation_overlaps(visual, node_box_by_id[child_id]):
                    raise ValueError(
                        "context_frame content may not cover a contained pill_node"
                    )

    for owner, owner_visuals in visuals_by_owner.items():
        cards = [item for item in owner_visuals if item["kind"] == "card"]
        content = [item for item in owner_visuals if item["kind"] != "card"]
        for left_index, left in enumerate(cards):
            for right in cards[left_index + 1 :]:
                if _presentation_overlaps(left, right):
                    raise ValueError(f"presentation card backgrounds overlap for {owner}")
        for left_index, left in enumerate(content):
            for right in content[left_index + 1 :]:
                if _presentation_overlaps(left, right):
                    raise ValueError(f"presentation content visuals overlap for {owner}")
        for item in content:
            if item["kind"] in {"card_title", "card_subtitle"}:
                matching_cards = [
                    card for card in cards if _presentation_contains(card, item)
                ]
                if len(matching_cards) != 1 or matching_cards[0]["group"] != item["group"]:
                    raise ValueError(
                        "card title and subtitle visuals must belong to their own confirmed card"
                    )
            elif any(_presentation_overlaps(card, item) for card in cards):
                raise ValueError("non-card content must not be covered by a card background")
        for card in cards:
            titles = [
                item
                for item in content
                if item["kind"] == "card_title" and _presentation_contains(card, item)
            ]
            subtitles = [
                item
                for item in content
                if item["kind"] == "card_subtitle" and _presentation_contains(card, item)
            ]
            if len(titles) != 1 or len(subtitles) > 1:
                raise ValueError("each card must contain exactly one title and at most one subtitle")
            if subtitles and (titles[0]["y"], titles[0]["x"]) > (
                subtitles[0]["y"],
                subtitles[0]["x"],
            ):
                raise ValueError("presentation card title must precede its subtitle")
            card_position = owner_visuals.index(card)
            if any(owner_visuals.index(item) < card_position for item in titles + subtitles):
                raise ValueError("card backgrounds must be emitted before their text visuals")

        groups = list(groups_by_owner[owner].values())
        heading = groups[0]
        heading_title = visuals_by_ref[owner][(heading["id"], "title")]
        if "subtitle" in heading:
            heading_subtitle = visuals_by_ref[owner][(heading["id"], "subtitle")]
            if (heading_title["y"], heading_title["x"]) > (
                heading_subtitle["y"],
                heading_subtitle["x"],
            ):
                raise ValueError("presentation heading title must precede its subtitle")

        ordered_group_ids: list[str] = []
        positioned_groups: list[tuple[tuple[float, float], str]] = []
        body_anchors: list[dict[str, Any]] = []
        for group in groups[1:]:
            group_id = group["id"]
            if group["kind"] == "pill":
                anchor = visuals_by_ref[owner][(group_id, "text")]
            elif group["kind"] == "card":
                anchor = visuals_by_ref[owner][(group_id, None)]
            elif group["kind"] == "note":
                anchor = visuals_by_ref[owner][(group_id, "text")]
            else:
                raise ValueError("only the first content group may be a heading")
            positioned_groups.append(((anchor["y"], anchor["x"]), group_id))
            ordered_group_ids.append(group_id)
            body_anchors.append(anchor)
        if [group_id for _position, group_id in sorted(positioned_groups)] != ordered_group_ids:
            raise ValueError(
                "presentation content-group geometry must preserve the confirmed reading order"
            )
        if body_anchors:
            heading_visuals = [heading_title]
            if "subtitle" in heading:
                heading_visuals.append(visuals_by_ref[owner][(heading["id"], "subtitle")])
            heading_right = max(item["x"] + item["width"] for item in heading_visuals)
            heading_bottom = max(item["y"] + item["height"] for item in heading_visuals)
            body_left = min(item["x"] for item in body_anchors)
            body_top = min(item["y"] for item in body_anchors)
            if heading_right > body_left and heading_bottom > body_top:
                raise ValueError(
                    "presentation heading must be visibly before the body, vertically or horizontally"
                )

    anchors = presentation.get("edge_anchors")
    if not isinstance(anchors, list) or len(anchors) != len(edge_ids):
        raise ValueError("presentation must define exactly one anchor set for every IR edge")
    edge_by_id = {item["id"]: item for item in data["edges"]}
    route_obstacle_ids = {
        node_id
        for node_id, box in node_box_by_id.items()
        if box["box_kind"] != "context_frame"
    }
    seen_edges: set[str] = set()
    for item in anchors:
        required_anchor_fields = {
            "edge_id",
            "exit_x",
            "exit_y",
            "entry_x",
            "entry_y",
        }
        if not isinstance(item, dict) or frozenset(item) not in {
            frozenset(required_anchor_fields),
            frozenset(required_anchor_fields | {"waypoints"}),
        }:
            raise ValueError("invalid presentation edge anchor fields")
        edge_id = item.get("edge_id")
        if edge_id not in edge_ids or edge_id in seen_edges:
            raise ValueError("presentation edge anchors contain an unknown or duplicate edge_id")
        for key in ("exit_x", "exit_y", "entry_x", "entry_y"):
            _presentation_number(item.get(key), unit=True)
        _anchor_vector(float(item["exit_x"]), float(item["exit_y"]))
        _anchor_vector(float(item["entry_x"]), float(item["entry_y"]))
        edge_route_points(
            edge_by_id[edge_id],
            node_box_by_id,
            item,
            page_width=page_width,
            page_height=page_height,
            obstacle_ids=route_obstacle_ids,
        )
        seen_edges.add(edge_id)


def presentation_maps(
    presentation: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    return (
        {item["node_id"]: item for item in presentation["node_boxes"]},
        {item["id"]: item for item in presentation["visuals"]},
        {item["edge_id"]: item for item in presentation["edge_anchors"]},
    )


def presented_node_order(
    data: dict[str, Any], node_boxes: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Place permitted container backgrounds behind every foreground business node."""

    frames = [
        node
        for node in data["nodes"]
        if node_boxes[node["id"]]["box_kind"] == "context_frame"
    ]
    foreground = [
        node
        for node in data["nodes"]
        if node_boxes[node["id"]]["box_kind"] != "context_frame"
    ]
    return frames + foreground


def structured_edge_style(anchor: dict[str, Any]) -> str:
    def render(key: str) -> str:
        return format(float(anchor[key]), ".6g")

    return (
        EDGE_STYLE
        + f"exitX={render('exit_x')};exitY={render('exit_y')};"
        + f"entryX={render('entry_x')};entryY={render('entry_y')};"
    )


def default_edge_anchor(direction: str, *, self_loop: bool = False) -> dict[str, float]:
    """Return stable perimeter anchors for ordinary generated diagrams."""

    if self_loop:
        return {"exit_x": 1.0, "exit_y": 0.35, "entry_x": 1.0, "entry_y": 0.65}
    if direction == "TB":
        return {"exit_x": 0.5, "exit_y": 1.0, "entry_x": 0.5, "entry_y": 0.0}
    return {"exit_x": 1.0, "exit_y": 0.5, "entry_x": 0.0, "entry_y": 0.5}


def _route_number(value: float) -> str:
    number = 0.0 if abs(float(value)) < 1e-9 else float(value)
    return format(number, ".6g")


def _box_values(box: dict[str, Any]) -> tuple[float, float, float, float]:
    return (
        float(box.get("global_x", box["x"])),
        float(box.get("global_y", box["y"])),
        float(box["width"]),
        float(box["height"]),
    )


def _anchor_point(box: dict[str, Any], x_key: float, y_key: float) -> tuple[float, float]:
    x, y, width, height = _box_values(box)
    return x + float(x_key) * width, y + float(y_key) * height


def _anchor_vector(x: float, y: float) -> tuple[float, float]:
    distances = [
        (abs(x), (-1.0, 0.0)),
        (abs(1.0 - x), (1.0, 0.0)),
        (abs(y), (0.0, -1.0)),
        (abs(1.0 - y), (0.0, 1.0)),
    ]
    distance, vector = min(distances, key=lambda item: item[0])
    if distance > 1e-6:
        raise ValueError("edge anchors must lie on a node perimeter")
    return vector


def _dedupe_points(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    result: list[tuple[float, float]] = []
    for point in points:
        normalized = (float(point[0]), float(point[1]))
        if not result or normalized != result[-1]:
            result.append(normalized)
    return result


def _orthogonal(points: list[tuple[float, float]]) -> bool:
    return all(
        abs(left[0] - right[0]) < 1e-6 or abs(left[1] - right[1]) < 1e-6
        for left, right in zip(points, points[1:])
    )


def _segment_hits_box(
    left: tuple[float, float], right: tuple[float, float], box: dict[str, Any]
) -> bool:
    x, y, width, height = _box_values(box)
    x -= EDGE_CLEARANCE
    y -= EDGE_CLEARANCE
    width += EDGE_CLEARANCE * 2
    height += EDGE_CLEARANCE * 2
    if abs(left[1] - right[1]) < 1e-6:
        low, high = sorted((left[0], right[0]))
        return y < left[1] < y + height and max(low, x) < min(high, x + width)
    if abs(left[0] - right[0]) < 1e-6:
        low, high = sorted((left[1], right[1]))
        return x < left[0] < x + width and max(low, y) < min(high, y + height)
    return True


def _route_is_clear(
    points: list[tuple[float, float]], obstacles: list[dict[str, Any]]
) -> bool:
    return _orthogonal(points) and not any(
        _segment_hits_box(left, right, box)
        for left, right in zip(points, points[1:])
        for box in obstacles
    )


def _route_score(points: list[tuple[float, float]]) -> tuple[float, int]:
    length = sum(
        abs(left[0] - right[0]) + abs(left[1] - right[1])
        for left, right in zip(points, points[1:])
    )
    return length + max(0, len(points) - 2) * 20, len(points)


def edge_route_points(
    edge: dict[str, Any],
    boxes: dict[str, dict[str, Any]],
    anchor: dict[str, Any],
    *,
    page_width: float,
    page_height: float,
    obstacle_ids: set[str] | None = None,
) -> list[tuple[float, float]]:
    """Return deterministic absolute orthogonal waypoints for one edge."""

    source_id = edge["from"]
    target_id = edge["to"]
    source_box = boxes[source_id]
    target_box = boxes[target_id]
    source = _anchor_point(source_box, anchor["exit_x"], anchor["exit_y"])
    target = _anchor_point(target_box, anchor["entry_x"], anchor["entry_y"])

    explicit = anchor.get("waypoints")
    if explicit is not None:
        if not isinstance(explicit, list) or not 2 <= len(explicit) <= MAX_EDGE_WAYPOINTS:
            raise ValueError(
                f"presentation edge waypoints must contain 2-{MAX_EDGE_WAYPOINTS} points"
            )
        for item in explicit:
            if not isinstance(item, dict) or set(item) != {"x", "y"}:
                raise ValueError("presentation edge waypoint must contain exactly x and y")
            x = _presentation_number(item["x"])
            y = _presentation_number(item["y"])
            if x > page_width or y > page_height:
                raise ValueError("presentation edge waypoint falls outside the declared page")
        points = [(float(item["x"]), float(item["y"])) for item in explicit]
        full_path = [source, *points, target]
        if not _orthogonal(full_path):
            raise ValueError("presentation edge waypoints must form an orthogonal route")
        obstacle_keys = obstacle_ids or set(boxes)
        obstacles = [
            boxes[node_id]
            for node_id in obstacle_keys
            if node_id not in {source_id, target_id}
        ]
        if not _route_is_clear(full_path, obstacles):
            raise ValueError("presentation edge waypoints cross an unrelated node box")
        return points

    source_vector = _anchor_vector(float(anchor["exit_x"]), float(anchor["exit_y"]))
    target_vector = _anchor_vector(float(anchor["entry_x"]), float(anchor["entry_y"]))
    source_stub = (
        source[0] + source_vector[0] * EDGE_STUB,
        source[1] + source_vector[1] * EDGE_STUB,
    )
    target_stub = (
        target[0] + target_vector[0] * EDGE_STUB,
        target[1] + target_vector[1] * EDGE_STUB,
    )

    candidates: list[list[tuple[float, float]]] = []
    if source_id == target_id:
        outside_x = min(page_width, max(source_stub[0], target_stub[0]))
        if outside_x <= source[0]:
            outside_x = max(0.0, source[0] - EDGE_STUB)
        candidates.append(
            _dedupe_points(
                [source_stub, (outside_x, source_stub[1]), (outside_x, target_stub[1]), target_stub]
            )
        )
    else:
        source_horizontal = source_vector[0] != 0
        target_horizontal = target_vector[0] != 0
        if abs(source_stub[0] - target_stub[0]) < 1e-6 or abs(source_stub[1] - target_stub[1]) < 1e-6:
            candidates.append(_dedupe_points([source_stub, target_stub]))
        if source_horizontal and target_horizontal:
            middle_x = (source_stub[0] + target_stub[0]) / 2
            candidates.append(
                _dedupe_points(
                    [source_stub, (middle_x, source_stub[1]), (middle_x, target_stub[1]), target_stub]
                )
            )
        elif not source_horizontal and not target_horizontal:
            middle_y = (source_stub[1] + target_stub[1]) / 2
            candidates.append(
                _dedupe_points(
                    [source_stub, (source_stub[0], middle_y), (target_stub[0], middle_y), target_stub]
                )
            )
        elif source_horizontal:
            candidates.append(
                _dedupe_points([source_stub, (target_stub[0], source_stub[1]), target_stub])
            )
        else:
            candidates.append(
                _dedupe_points([source_stub, (source_stub[0], target_stub[1]), target_stub])
            )

        foreground = [boxes[node_id] for node_id in (obstacle_ids or set(boxes))]
        min_x = min((_box_values(item)[0] for item in foreground), default=0.0)
        min_y = min((_box_values(item)[1] for item in foreground), default=0.0)
        max_x = max((_box_values(item)[0] + _box_values(item)[2] for item in foreground), default=page_width)
        max_y = max((_box_values(item)[1] + _box_values(item)[3] for item in foreground), default=page_height)
        top = max(0.0, min_y - EDGE_STUB)
        bottom = min(page_height, max_y + EDGE_STUB)
        left = max(0.0, min_x - EDGE_STUB)
        right = min(page_width, max_x + EDGE_STUB)
        candidates.extend(
            [
                _dedupe_points([source_stub, (source_stub[0], top), (target_stub[0], top), target_stub]),
                _dedupe_points([source_stub, (source_stub[0], bottom), (target_stub[0], bottom), target_stub]),
                _dedupe_points([source_stub, (left, source_stub[1]), (left, target_stub[1]), target_stub]),
                _dedupe_points([source_stub, (right, source_stub[1]), (right, target_stub[1]), target_stub]),
            ]
        )

    obstacle_keys = obstacle_ids or set(boxes)
    obstacles = [
        boxes[node_id]
        for node_id in obstacle_keys
        if node_id not in {source_id, target_id}
    ]
    full_candidates = [
        candidate
        for candidate in candidates
        if 2 <= len(candidate) <= MAX_EDGE_WAYPOINTS
        and _route_is_clear([source, *candidate, target], obstacles)
    ]
    if not full_candidates:
        raise ValueError(f"cannot compute a clear import-stable route for edge {edge['id']}")
    return min(full_candidates, key=lambda item: _route_score([source, *item, target]))


def append_edge_waypoints(geometry: ET.Element, points: list[tuple[float, float]]) -> None:
    array = ET.SubElement(geometry, "Array", {"as": "points"})
    for x, y in points:
        ET.SubElement(array, "mxPoint", {"x": _route_number(x), "y": _route_number(y)})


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


def _build_presented_drawio_xml(data: dict[str, Any], presentation: dict[str, Any]) -> bytes:
    validate_presentation(data, presentation)
    node_boxes, visuals, edge_anchors = presentation_maps(presentation)
    groups_by_owner = presentation_groups_by_owner(data)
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
            "pageWidth": str(presentation["page"]["width"]),
            "pageHeight": str(presentation["page"]["height"]),
            "math": "0",
            "shadow": "0",
        },
    )
    graph_root = ET.SubElement(model, "root")
    ET.SubElement(graph_root, "mxCell", {"id": "0"})
    ET.SubElement(graph_root, "mxCell", {"id": "1", "parent": "0"})

    # Keep the confirmed business nodes as visible section backgrounds and edge endpoints.
    # Structured text lives only in the independently editable, non-connectable visual cells;
    # validation proves that every confirmed content-group field remains visible.
    for node in presented_node_order(data, node_boxes):
        box = node_boxes[node["id"]]
        cell = ET.SubElement(
            graph_root,
            "mxCell",
            {
                "id": node_cell_id(node["id"]),
                "value": "",
                "style": STRUCTURED_NODE_STYLES[box["box_kind"]],
                "vertex": "1",
                "parent": "1",
            },
        )
        _add_geometry(
            cell,
            x=box["x"],
            y=box["y"],
            width=box["width"],
            height=box["height"],
        )

    # Visual cells are flat, non-connectable, plain-text elements bound to an IR owner
    # in the presentation manifest. This avoids nested groups that third-party importers
    # may flatten while keeping every title, subtitle, card and pill independently editable.
    for visual in presentation["visuals"]:
        cell = ET.SubElement(
            graph_root,
            "mxCell",
            {
                "id": visual_cell_id(visual["id"]),
                "value": presentation_visual_value(groups_by_owner, visual),
                "style": PRESENTATION_STYLES[visual["kind"]],
                "vertex": "1",
                "parent": "1",
                "connectable": "0",
            },
        )
        _add_geometry(
            cell,
            x=visual["x"],
            y=visual["y"],
            width=visual["width"],
            height=visual["height"],
        )

    route_obstacle_ids = {
        node_id
        for node_id, box in node_boxes.items()
        if box["box_kind"] != "context_frame"
    }
    for edge in data["edges"]:
        anchor = edge_anchors[edge["id"]]
        cell = ET.SubElement(
            graph_root,
            "mxCell",
            {
                "id": edge_cell_id(edge["id"]),
                "value": edge["label"],
                "style": structured_edge_style(anchor),
                "edge": "1",
                "parent": "1",
                "source": node_cell_id(edge["from"]),
                "target": node_cell_id(edge["to"]),
            },
        )
        geometry = _add_geometry(cell, relative=True)
        append_edge_waypoints(
            geometry,
            edge_route_points(
                edge,
                node_boxes,
                anchor,
                page_width=float(presentation["page"]["width"]),
                page_height=float(presentation["page"]["height"]),
                obstacle_ids=route_obstacle_ids,
            ),
        )

    ET.indent(mxfile, space="  ")
    return ET.tostring(mxfile, encoding="utf-8", xml_declaration=True, short_empty_elements=True)


def build_drawio_xml(
    data: dict[str, Any],
    confirmation: dict[str, Any],
    presentation: dict[str, Any] | None = None,
) -> bytes:
    errors, _warnings = validate_ir(data, confirm_ready=True)
    errors.extend(verify_confirmation(data, confirmation))
    if errors:
        rendered = "; ".join(f"{item['path']}: {item['message']}" for item in errors[:10])
        raise ValueError(f"Confirmed IR validation failed: {rendered}")

    if presentation is not None:
        return _build_presented_drawio_xml(data, presentation)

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
        anchor = default_edge_anchor(
            data["direction"], self_loop=edge["from"] == edge["to"]
        )
        cell = ET.SubElement(
            graph_root,
            "mxCell",
            {
                "id": edge_cell_id(edge["id"]),
                "value": edge["label"],
                "style": structured_edge_style(anchor),
                "edge": "1",
                "parent": "1",
                "source": node_cell_id(edge["from"]),
                "target": node_cell_id(edge["to"]),
            },
        )
        geometry = _add_geometry(cell, relative=True)
        append_edge_waypoints(
            geometry,
            edge_route_points(
                edge,
                positions,
                anchor,
                page_width=float(page_width),
                page_height=float(page_height),
                obstacle_ids=set(positions),
            ),
        )

    ET.indent(mxfile, space="  ")
    return ET.tostring(mxfile, encoding="utf-8", xml_declaration=True, short_empty_elements=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ir", required=True, help="Path to confirmed flow IR JSON")
    parser.add_argument("--confirmation", required=True, help="Path to confirmation JSON")
    parser.add_argument(
        "--presentation",
        help="Optional layout-only presentation JSON bound to the confirmed semantic hash",
    )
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
        presentation = load_json(args.presentation) if args.presentation else None
        payload = build_drawio_xml(data, confirmation, presentation=presentation)
        atomic_write_bytes(args.output, payload, overwrite=args.overwrite)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"GENERATED: {args.output} (v{data['revision']}, {len(data['nodes'])} nodes, "
        f"{len(data['edges'])} edges, semantic_sha256={semantic_sha256(data)}, "
        f"presentation={'yes' if presentation is not None else 'no'})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
