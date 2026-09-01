#!/usr/bin/env python3
"""Statically validate Draw.io safety, structure, and equivalence to confirmed flow IR."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from build_drawio import (
    EDGE_STYLE,
    LANE_LR_STYLE,
    LANE_TB_STYLE,
    MAX_EDGE_WAYPOINTS,
    NODE_STYLES,
    PRESENTATION_STYLES,
    STRUCTURED_NODE_STYLES,
    default_edge_anchor,
    edge_route_points,
    edge_cell_id,
    lane_cell_id,
    node_cell_id,
    presented_node_order,
    presentation_groups_by_owner,
    presentation_maps,
    presentation_visual_value,
    structured_edge_style,
    validate_presentation,
    visual_cell_id,
)
from flow_ir import (
    INVALID_XML_CHAR_RE,
    MAX_LABEL_CHARS,
    issue,
    load_json,
    semantic_sha256,
    validate_ir,
    verify_confirmation,
)


MAX_DRAWIO_BYTES = 10 * 1024 * 1024
# Structured mode permits 250 nodes + 500 edges + 250 visuals + 2 base cells.
MAX_CELLS = 1_100
MAX_COORDINATE = 100_000.0
MAX_XML_ELEMENTS = 4_000

FORBIDDEN_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
XML_DECL_RE = re.compile(
    r"\A<\?xml\s+version=(['\"])1\.0\1\s+encoding=(['\"])utf-8\2\s*\?>",
    re.IGNORECASE,
)
FORBIDDEN_STYLE_TOKENS = (
    "html=1",
    "image=",
    "shape=image",
    "data:image",
    "link=",
    "gradientColor=",
    "shadow=1",
)
ALLOWED_STYLES = (
    set(NODE_STYLES.values())
    | set(STRUCTURED_NODE_STYLES.values())
    | set(PRESENTATION_STYLES.values())
    | {
        EDGE_STYLE,
        structured_edge_style(default_edge_anchor("LR")),
        structured_edge_style(default_edge_anchor("TB")),
        structured_edge_style(default_edge_anchor("LR", self_loop=True)),
        LANE_LR_STYLE,
        LANE_TB_STYLE,
    }
)
ALLOWED_ATTRIBUTES = {
    "mxfile": {"host", "compressed", "pages"},
    "diagram": {"id", "name"},
    "mxGraphModel": {
        "dx",
        "dy",
        "grid",
        "gridSize",
        "guides",
        "tooltips",
        "connect",
        "arrows",
        "fold",
        "page",
        "pageScale",
        "pageWidth",
        "pageHeight",
        "math",
        "shadow",
    },
    "root": set(),
    "mxCell": {
        "id",
        "value",
        "style",
        "vertex",
        "edge",
        "parent",
        "source",
        "target",
        "connectable",
    },
    "mxGeometry": {"as", "x", "y", "width", "height", "relative"},
    "Array": {"as"},
    "mxPoint": {"x", "y"},
}
MODEL_FIXED_ATTRIBUTES = {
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
    "math": "0",
    "shadow": "0",
}


def _base_report(path: str | Path, raw_bytes: int = 0) -> dict[str, Any]:
    return {
        "valid": False,
        "file": str(path),
        "bytes": raw_bytes,
        "cell_count": 0,
        "vertex_count": 0,
        "edge_count": 0,
        "visual_count": 0,
        "errors": [],
        "warnings": [],
    }


def _safe_xml_parse(path: str | Path) -> tuple[ET.Element, bytes, str]:
    source = Path(path)
    size = source.stat().st_size
    if size > MAX_DRAWIO_BYTES:
        raise ValueError(f"Draw.io file exceeds {MAX_DRAWIO_BYTES} bytes")
    raw = source.read_bytes()
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Draw.io XML must be UTF-8, without UTF-16/32 or legacy encodings") from exc
    if decoded.startswith("\ufeff"):
        raise ValueError("UTF-8 BOM is not allowed")
    if not XML_DECL_RE.match(decoded):
        raise ValueError("XML declaration must specify version 1.0 and UTF-8 encoding")
    if FORBIDDEN_DECL_RE.search(decoded):
        raise ValueError("DOCTYPE and ENTITY declarations are forbidden")
    if "<!--" in decoded or "<![CDATA[" in decoded:
        raise ValueError("XML comments and CDATA sections are forbidden")
    remainder = decoded[decoded.find("?>") + 2 :]
    if "<?" in remainder:
        raise ValueError("XML processing instructions are forbidden")
    if INVALID_XML_CHAR_RE.search(decoded):
        raise ValueError("XML contains forbidden control or non-XML characters")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid XML: {exc}") from exc
    for element in root.iter():
        for attribute, value in element.attrib.items():
            if INVALID_XML_CHAR_RE.search(value):
                raise ValueError(
                    f"XML attribute {element.tag}.{attribute} contains a forbidden decoded character"
                )
        if element.text and INVALID_XML_CHAR_RE.search(element.text):
            raise ValueError(f"XML element {element.tag} contains a forbidden decoded character")
        if element.tail and INVALID_XML_CHAR_RE.search(element.tail):
            raise ValueError(f"XML tail after {element.tag} contains a forbidden decoded character")
    return root, raw, decoded


def _finite_number(
    value: str | None,
    path: str,
    errors: list[dict[str, str]],
    *,
    nonnegative: bool = False,
    positive: bool = False,
) -> float | None:
    try:
        number = float(value) if value is not None else float("nan")
    except ValueError:
        number = float("nan")
    if not math.isfinite(number):
        errors.append(issue("error", path, "invalid_geometry", "必须是有限数值"))
        return None
    if abs(number) > MAX_COORDINATE:
        errors.append(issue("error", path, "geometry_out_of_range", "坐标或尺寸超出安全范围"))
    if positive and number <= 0:
        errors.append(issue("error", path, "non_positive_size", "数值必须大于 0"))
    elif nonnegative and number < 0:
        errors.append(issue("error", path, "negative_value", "数值不得小于 0"))
    return number


def _geometry_numbers(
    geometry: ET.Element, path: str, errors: list[dict[str, str]]
) -> tuple[float, float, float, float] | None:
    x = _finite_number(geometry.get("x"), f"{path}.x", errors, nonnegative=True)
    y = _finite_number(geometry.get("y"), f"{path}.y", errors, nonnegative=True)
    width = _finite_number(geometry.get("width"), f"{path}.width", errors, positive=True)
    height = _finite_number(geometry.get("height"), f"{path}.height", errors, positive=True)
    if None in (x, y, width, height):
        return None
    return float(x), float(y), float(width), float(height)


def _exact_attributes(
    element: ET.Element,
    expected_keys: set[str],
    path: str,
    errors: list[dict[str, str]],
) -> None:
    missing = expected_keys - set(element.attrib)
    extra = set(element.attrib) - expected_keys
    for key in sorted(missing):
        errors.append(issue("error", f"{path}.{key}", "missing_attribute", "缺少必填属性"))
    for key in sorted(extra):
        errors.append(issue("error", f"{path}.{key}", "unexpected_attribute", "包含禁止或未知属性"))


def _global_boxes(
    cells: dict[str, ET.Element], vertex_ids: set[str]
) -> dict[str, tuple[float, float, float, float]]:
    local: dict[str, tuple[float, float, float, float]] = {}
    for cell_id in vertex_ids:
        geometries = cells[cell_id].findall("mxGeometry")
        if len(geometries) != 1:
            continue
        try:
            values = tuple(float(geometries[0].get(key, "nan")) for key in ("x", "y", "width", "height"))
        except ValueError:
            continue
        if all(math.isfinite(value) for value in values):
            local[cell_id] = values  # type: ignore[assignment]

    cache: dict[str, tuple[float, float, float, float]] = {}

    def resolve(cell_id: str, visiting: set[str]) -> tuple[float, float, float, float] | None:
        if cell_id in cache:
            return cache[cell_id]
        if cell_id not in local or cell_id in visiting:
            return None
        visiting.add(cell_id)
        x, y, width, height = local[cell_id]
        parent = cells[cell_id].get("parent")
        if parent in vertex_ids:
            parent_box = resolve(parent, visiting)
            if parent_box:
                x += parent_box[0]
                y += parent_box[1]
        visiting.remove(cell_id)
        cache[cell_id] = (x, y, width, height)
        return cache[cell_id]

    for cell_id in vertex_ids:
        resolve(cell_id, set())
    return cache


def _overlap_warnings(
    business_node_ids: list[str], boxes: dict[str, tuple[float, float, float, float]]
) -> list[dict[str, str]]:
    warnings: list[dict[str, str]] = []
    for left_index, left_id in enumerate(business_node_ids):
        left = boxes.get(left_id)
        if not left:
            continue
        lx, ly, lw, lh = left
        for right_id in business_node_ids[left_index + 1 :]:
            right = boxes.get(right_id)
            if not right:
                continue
            rx, ry, rw, rh = right
            overlap_x = max(0.0, min(lx + lw, rx + rw) - max(lx, rx))
            overlap_y = max(0.0, min(ly + lh, ry + rh) - max(ly, ry))
            if overlap_x > 2 and overlap_y > 2:
                warnings.append(
                    issue(
                        "warning",
                        f"cell[{left_id}],cell[{right_id}]",
                        "node_overlap",
                        "业务节点发生几何重叠",
                    )
                )
    return warnings


def validate_drawio(
    drawio_path: str | Path,
    *,
    ir: dict[str, Any] | None = None,
    confirmation: dict[str, Any] | None = None,
    presentation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    report = _base_report(drawio_path)
    errors: list[dict[str, str]] = report["errors"]
    warnings: list[dict[str, str]] = report["warnings"]
    if presentation is not None:
        if ir is None or confirmation is None:
            raise ValueError("presentation validation requires both IR and confirmation")
        validate_presentation(ir, presentation)
        presentation_node_boxes, presentation_visuals, presentation_edge_anchors = presentation_maps(
            presentation
        )
        presentation_groups = presentation_groups_by_owner(ir)
    else:
        presentation_node_boxes = {}
        presentation_visuals = {}
        presentation_edge_anchors = {}
        presentation_groups = {}
    ir_edge_by_cell_id = {
        edge_cell_id(item["id"]): item for item in (ir or {}).get("edges", [])
    }
    root, raw, _decoded = _safe_xml_parse(drawio_path)
    report["bytes"] = len(raw)

    elements = list(root.iter())
    if len(elements) > MAX_XML_ELEMENTS:
        errors.append(issue("error", "xml", "too_many_elements", f"XML 元素不得超过 {MAX_XML_ELEMENTS} 个"))
    for index, element in enumerate(elements):
        path = f"xml[{index}]"
        if element.tag not in ALLOWED_ATTRIBUTES:
            errors.append(issue("error", path, "unexpected_element", f"禁止或未知元素：{element.tag}"))
            continue
        for attribute in sorted(set(element.attrib) - ALLOWED_ATTRIBUTES[element.tag]):
            errors.append(issue("error", f"{path}.{attribute}", "unexpected_attribute", "包含禁止或未知属性"))
        if element.text and element.text.strip():
            errors.append(issue("error", f"{path}.text", "unexpected_text", "元素正文中不得包含文本"))
        if element.tail and element.tail.strip():
            errors.append(issue("error", f"{path}.tail", "unexpected_text", "元素尾部不得包含文本"))

    if root.tag != "mxfile":
        errors.append(issue("error", "mxfile", "wrong_root", "XML 根节点必须是 mxfile"))
        return report
    _exact_attributes(root, {"host", "compressed", "pages"}, "mxfile", errors)
    if root.attrib != {"host": "app.diagrams.net", "compressed": "false", "pages": "1"}:
        errors.append(issue("error", "mxfile", "mxfile_mismatch", "mxfile 属性必须与生成器安全配置完全一致"))

    root_children = list(root)
    diagrams = [child for child in root_children if child.tag == "diagram"]
    if len(root_children) != 1 or len(diagrams) != 1:
        errors.append(issue("error", "mxfile.diagram", "diagram_count", "mxfile 必须且只能直接包含一个 diagram"))
        return report
    diagram = diagrams[0]
    _exact_attributes(diagram, {"id", "name"}, "diagram", errors)

    diagram_children = list(diagram)
    models = [child for child in diagram_children if child.tag == "mxGraphModel"]
    if len(diagram_children) != 1 or len(models) != 1:
        errors.append(issue("error", "diagram.mxGraphModel", "model_count", "diagram 必须且只能直接包含一个 mxGraphModel"))
        return report
    model = models[0]
    _exact_attributes(model, set(MODEL_FIXED_ATTRIBUTES) | {"pageWidth", "pageHeight"}, "mxGraphModel", errors)
    for key, expected in MODEL_FIXED_ATTRIBUTES.items():
        if model.get(key) != expected:
            errors.append(issue("error", f"mxGraphModel.{key}", "model_attribute_mismatch", f"必须为 {expected}"))
    _finite_number(model.get("pageWidth"), "mxGraphModel.pageWidth", errors, positive=True)
    _finite_number(model.get("pageHeight"), "mxGraphModel.pageHeight", errors, positive=True)

    model_children = list(model)
    graph_roots = [child for child in model_children if child.tag == "root"]
    if len(model_children) != 1 or len(graph_roots) != 1:
        errors.append(issue("error", "mxGraphModel.root", "graph_root_count", "mxGraphModel 必须且只能直接包含一个 root"))
        return report
    graph_root = graph_roots[0]
    _exact_attributes(graph_root, set(), "root", errors)

    graph_children = list(graph_root)
    cell_elements = [child for child in graph_children if child.tag == "mxCell"]
    if len(cell_elements) != len(graph_children):
        errors.append(issue("error", "root", "non_cell_root_child", "root 的直接子元素只能是 mxCell"))
    if len(cell_elements) > MAX_CELLS:
        errors.append(issue("error", "mxCell", "too_many_cells", f"不得超过 {MAX_CELLS} 个单元"))
    report["cell_count"] = len(cell_elements)

    cells: dict[str, ET.Element] = {}
    for index, cell in enumerate(cell_elements):
        cell_id = cell.get("id")
        if not cell_id:
            errors.append(issue("error", f"mxCell[{index}].id", "missing_id", "缺少 ID"))
            continue
        if cell_id in cells:
            errors.append(issue("error", f"mxCell[{index}].id", "duplicate_id", f"重复 ID：{cell_id}"))
        else:
            cells[cell_id] = cell

    if "0" not in cells:
        errors.append(issue("error", "cell[0]", "missing_root_cell", "缺少结构单元 id=0"))
    else:
        if cells["0"].attrib != {"id": "0"} or list(cells["0"]):
            errors.append(issue("error", "cell[0]", "invalid_root_cell", "id=0 只能包含 id 属性且不得有子元素"))
    if "1" not in cells:
        errors.append(issue("error", "cell[1]", "missing_layer_cell", "缺少结构单元 id=1"))
    else:
        if cells["1"].attrib != {"id": "1", "parent": "0"} or list(cells["1"]):
            errors.append(issue("error", "cell[1]", "invalid_layer_cell", "id=1 只能是 parent=0 的空默认层"))

    lane_ids: set[str] = set()
    node_ids: set[str] = set()
    edge_ids: set[str] = set()
    visual_ids: set[str] = set()
    vertex_ids: set[str] = set()

    # Classify IDs first so endpoint and parent checks are independent of XML order.
    for cell_id in cells:
        if cell_id.startswith("lane_"):
            lane_ids.add(cell_id)
            vertex_ids.add(cell_id)
        elif cell_id.startswith("node_"):
            node_ids.add(cell_id)
            vertex_ids.add(cell_id)
        elif cell_id.startswith("edge_"):
            edge_ids.add(cell_id)
        elif cell_id.startswith("visual_"):
            visual_ids.add(cell_id)
            vertex_ids.add(cell_id)
        elif cell_id not in {"0", "1"}:
            errors.append(
                issue(
                    "error",
                    f"cell[{cell_id}]",
                    "unknown_cell_prefix",
                    "单元 ID 前缀必须是 lane_、node_、edge_ 或 visual_",
                )
            )

    report["vertex_count"] = len(vertex_ids)
    report["edge_count"] = len(edge_ids)
    report["visual_count"] = len(visual_ids)

    for cell_id, cell in cells.items():
        if cell_id in {"0", "1"}:
            continue
        path = f"cell[{cell_id}]"
        style = cell.get("style", "")
        if style and not style.endswith(";"):
            errors.append(issue("error", f"{path}.style", "style_terminator", "样式必须以分号结束"))
        for token in FORBIDDEN_STYLE_TOKENS:
            if token.lower() in style.lower():
                errors.append(issue("error", f"{path}.style", "unsafe_style", f"禁止样式：{token}"))
        if "html=0;" not in style:
            errors.append(issue("error", f"{path}.style", "plain_text_required", "必须使用 html=0 纯文本标签"))
        style_is_allowlisted = style in ALLOWED_STYLES
        if presentation is not None and cell_id in edge_ids:
            anchor = presentation_edge_anchors.get(cell_id[len("edge_") :])
            style_is_allowlisted = bool(anchor) and style == structured_edge_style(anchor)
        if not style_is_allowlisted:
            errors.append(issue("error", f"{path}.style", "style_not_allowlisted", "样式不在生成器白名单中"))
        if len(cell.get("value", "")) > MAX_LABEL_CHARS:
            errors.append(issue("error", f"{path}.value", "label_too_long", "标签过长"))

        geometries = [child for child in list(cell) if child.tag == "mxGeometry"]
        if len(list(cell)) != 1 or len(geometries) != 1:
            errors.append(issue("error", f"{path}.geometry", "geometry_count", "每个业务单元必须且只能直接包含一个 mxGeometry"))
            geometry = geometries[0] if geometries else None
        else:
            geometry = geometries[0]

        if cell_id in lane_ids:
            _exact_attributes(cell, {"id", "value", "style", "vertex", "parent"}, path, errors)
            if cell.get("vertex") != "1" or cell.get("parent") != "1":
                errors.append(issue("error", path, "lane_type_mismatch", "泳道必须是 parent=1 的 vertex"))
            if style not in {LANE_LR_STYLE, LANE_TB_STYLE}:
                errors.append(issue("error", f"{path}.style", "lane_style_mismatch", "泳道样式不正确"))
        elif cell_id in node_ids:
            _exact_attributes(cell, {"id", "value", "style", "vertex", "parent"}, path, errors)
            if cell.get("vertex") != "1" or cell.get("parent") not in ({"1"} | lane_ids):
                errors.append(issue("error", path, "node_type_mismatch", "节点必须是默认层或现有泳道中的 vertex"))
            if presentation is None:
                if style not in set(NODE_STYLES.values()):
                    errors.append(issue("error", f"{path}.style", "node_style_mismatch", "节点样式不正确"))
            else:
                box = presentation_node_boxes.get(cell_id[len("node_") :])
                expected_style = STRUCTURED_NODE_STYLES.get(box["box_kind"]) if box else None
                if style != expected_style:
                    errors.append(
                        issue("error", f"{path}.style", "structured_node_style_mismatch", "结构化节点样式不正确")
                    )
        elif cell_id in visual_ids:
            _exact_attributes(
                cell,
                {"id", "value", "style", "vertex", "parent", "connectable"},
                path,
                errors,
            )
            if cell.get("vertex") != "1" or cell.get("parent") != "1" or cell.get("connectable") != "0":
                errors.append(
                    issue(
                        "error",
                        path,
                        "visual_type_mismatch",
                        "视觉单元必须是 parent=1、connectable=0 的 vertex",
                    )
                )
            visual = presentation_visuals.get(cell_id[len("visual_") :])
            if presentation is None or visual is None:
                errors.append(issue("error", path, "unexpected_visual", "视觉单元缺少受校验的 presentation 定义"))
            elif style != PRESENTATION_STYLES[visual["kind"]]:
                errors.append(issue("error", f"{path}.style", "visual_style_mismatch", "视觉单元样式不正确"))
        elif cell_id in edge_ids:
            _exact_attributes(cell, {"id", "value", "style", "edge", "parent", "source", "target"}, path, errors)
            if cell.get("edge") != "1" or cell.get("parent") != "1":
                errors.append(issue("error", path, "edge_type_mismatch", "连线必须是 parent=1 的 edge"))
            if cell.get("source") not in node_ids or cell.get("target") not in node_ids:
                errors.append(issue("error", path, "edge_endpoint_type", "连线端点必须引用业务节点"))
            if presentation is None:
                ir_edge = ir_edge_by_cell_id.get(cell_id)
                if ir is not None and ir_edge is not None:
                    expected_edge_style = structured_edge_style(
                        default_edge_anchor(
                            ir["direction"],
                            self_loop=ir_edge["from"] == ir_edge["to"],
                        )
                    )
                else:
                    expected_edge_style = style if style in ALLOWED_STYLES else None
            else:
                anchor = presentation_edge_anchors.get(cell_id[len("edge_") :])
                expected_edge_style = structured_edge_style(anchor) if anchor else None
            if style != expected_edge_style:
                errors.append(issue("error", f"{path}.style", "edge_style_mismatch", "连线样式不正确"))

        if geometry is None:
            continue
        geometry_path = f"{path}.geometry"
        if cell_id in vertex_ids:
            _exact_attributes(geometry, {"as", "x", "y", "width", "height"}, geometry_path, errors)
            if geometry.get("as") != "geometry":
                errors.append(issue("error", f"{geometry_path}.as", "geometry_role", "必须为 geometry"))
            if list(geometry):
                errors.append(issue("error", geometry_path, "unexpected_geometry_child", "vertex geometry 不得包含子元素"))
            _geometry_numbers(geometry, geometry_path, errors)
        elif cell_id in edge_ids:
            _exact_attributes(geometry, {"as", "relative"}, geometry_path, errors)
            if geometry.attrib != {"as": "geometry", "relative": "1"}:
                errors.append(issue("error", geometry_path, "edge_geometry_mismatch", "edge geometry 必须仅含 as=geometry 与 relative=1"))
            geometry_children = list(geometry)
            arrays = [child for child in geometry_children if child.tag == "Array"]
            if len(geometry_children) != 1 or len(arrays) != 1:
                errors.append(
                    issue(
                        "error",
                        geometry_path,
                        "fixed_route_required",
                        "每条连线必须且只能包含一个固定 points Array",
                    )
                )
            else:
                array = arrays[0]
                if array.attrib != {"as": "points"}:
                    errors.append(
                        issue(
                            "error",
                            f"{geometry_path}.Array",
                            "points_array_mismatch",
                            "Array 必须仅含 as=points",
                        )
                    )
                points = list(array)
                if not 2 <= len(points) <= MAX_EDGE_WAYPOINTS or any(
                    point.tag != "mxPoint" for point in points
                ):
                    errors.append(
                        issue(
                            "error",
                            f"{geometry_path}.Array",
                            "point_count",
                            f"固定连线必须包含 2-{MAX_EDGE_WAYPOINTS} 个 mxPoint",
                        )
                    )
                numeric_points: list[tuple[float, float]] = []
                for index, point in enumerate(points):
                    point_path = f"{geometry_path}.mxPoint[{index}]"
                    _exact_attributes(point, {"x", "y"}, point_path, errors)
                    if list(point):
                        errors.append(
                            issue(
                                "error",
                                point_path,
                                "unexpected_point_child",
                                "mxPoint 不得包含子元素",
                            )
                        )
                    _finite_number(point.get("x"), f"{point_path}.x", errors, nonnegative=True)
                    _finite_number(point.get("y"), f"{point_path}.y", errors, nonnegative=True)
                    try:
                        numeric_points.append((float(point.get("x", "nan")), float(point.get("y", "nan"))))
                    except ValueError:
                        pass
                if len(numeric_points) == len(points) and any(
                    abs(left[0] - right[0]) > 1e-6
                    and abs(left[1] - right[1]) > 1e-6
                    for left, right in zip(numeric_points, numeric_points[1:])
                ):
                    errors.append(
                        issue(
                            "error",
                            geometry_path,
                            "non_orthogonal_route",
                            "固定连线折点必须形成水平或垂直线段",
                        )
                    )

    # Parent references must resolve to the exact expected category.
    for node_id in node_ids:
        parent = cells[node_id].get("parent")
        if parent not in ({"1"} | lane_ids):
            errors.append(issue("error", f"cell[{node_id}].parent", "dangling_parent", "节点 parent 不存在"))

    boxes = _global_boxes(cells, vertex_ids)

    if ir is not None:
        ir_errors, ir_warnings = validate_ir(ir, confirm_ready=True)
        errors.extend(ir_errors)
        warnings.extend(ir_warnings)
        if confirmation is None:
            errors.append(issue("error", "confirmation", "confirmation_required", "提供 IR 时也必须提供确认记录"))
        else:
            errors.extend(verify_confirmation(ir, confirmation))

        expected_lane_ids = {lane_cell_id(item["id"]) for item in ir.get("lanes", [])}
        expected_node_ids = {node_cell_id(item["id"]) for item in ir.get("nodes", [])}
        expected_edge_ids = {edge_cell_id(item["id"]) for item in ir.get("edges", [])}
        expected_visual_ids = (
            {visual_cell_id(item["id"]) for item in presentation.get("visuals", [])}
            if presentation is not None
            else set()
        )
        expected_content = expected_lane_ids | expected_node_ids | expected_edge_ids | expected_visual_ids
        content_ids = set(cells) - {"0", "1"}
        for cell_id in sorted(expected_content - content_ids):
            errors.append(issue("error", f"cell[{cell_id}]", "missing_ir_cell", "缺少 IR 对应单元"))
        for cell_id in sorted(content_ids - expected_content):
            errors.append(issue("error", f"cell[{cell_id}]", "extra_business_cell", "存在 IR 中没有的业务单元"))

        if presentation is None:
            expected_cell_order = (
                ["0", "1"]
                + [lane_cell_id(item["id"]) for item in ir.get("lanes", [])]
                + [node_cell_id(item["id"]) for item in ir.get("nodes", [])]
                + [edge_cell_id(item["id"]) for item in ir.get("edges", [])]
            )
        else:
            expected_cell_order = (
                ["0", "1"]
                + [
                    node_cell_id(item["id"])
                    for item in presented_node_order(ir, presentation_node_boxes)
                ]
                + [visual_cell_id(item["id"]) for item in presentation.get("visuals", [])]
                + [edge_cell_id(item["id"]) for item in ir.get("edges", [])]
            )
        actual_cell_order = [cell.get("id") for cell in cell_elements]
        if actual_cell_order != expected_cell_order:
            errors.append(
                issue(
                    "error",
                    "root.mxCell",
                    "cell_order_mismatch",
                    "单元层级顺序与生成器规范不一致，背景可能遮挡文字或连线",
                )
            )

        expected_diagram_id = f"flow-{semantic_sha256(ir)[:12]}"
        if diagram.get("id") != expected_diagram_id or diagram.get("name") != ir.get("title", "")[:200]:
            errors.append(issue("error", "diagram", "diagram_metadata_mismatch", "diagram ID 或名称与 IR 不一致"))

        expected_lane_style = LANE_LR_STYLE if ir.get("direction") == "LR" else LANE_TB_STYLE
        for lane in ir.get("lanes", []):
            cell_id = lane_cell_id(lane["id"])
            cell = cells.get(cell_id)
            if cell is None:
                continue
            expected = {
                "id": cell_id,
                "value": lane["label"],
                "style": expected_lane_style,
                "vertex": "1",
                "parent": "1",
            }
            if cell.attrib != expected:
                errors.append(issue("error", f"cell[{cell_id}]", "lane_mismatch", "泳道属性与 IR/方向不一致"))

        for node in ir.get("nodes", []):
            cell_id = node_cell_id(node["id"])
            cell = cells.get(cell_id)
            if cell is None:
                continue
            if presentation is None:
                expected_parent = lane_cell_id(node["lane"]) if ir.get("lanes") else "1"
                expected_value = node["label"]
                expected_style = NODE_STYLES[node["kind"]]
            else:
                box = presentation_node_boxes[node["id"]]
                expected_parent = "1"
                expected_value = ""
                expected_style = STRUCTURED_NODE_STYLES[box["box_kind"]]
            expected = {
                "id": cell_id,
                "value": expected_value,
                "style": expected_style,
                "vertex": "1",
                "parent": expected_parent,
            }
            if cell.attrib != expected:
                errors.append(issue("error", f"cell[{cell_id}]", "node_mismatch", "节点类型、标签或泳道与 IR 不一致"))

        if presentation is None:
            route_boxes: dict[str, dict[str, Any]] = {}
            for node in ir.get("nodes", []):
                box = boxes.get(node_cell_id(node["id"]))
                if box is not None:
                    route_boxes[node["id"]] = {
                        "x": box[0],
                        "y": box[1],
                        "width": box[2],
                        "height": box[3],
                    }
            route_obstacle_ids = set(route_boxes)
        else:
            route_boxes = presentation_node_boxes
            route_obstacle_ids = {
                node_id
                for node_id, box in route_boxes.items()
                if box["box_kind"] != "context_frame"
            }
        try:
            route_page_width = float(model.get("pageWidth", "nan"))
            route_page_height = float(model.get("pageHeight", "nan"))
        except ValueError:
            route_page_width = route_page_height = float("nan")

        for edge in ir.get("edges", []):
            cell_id = edge_cell_id(edge["id"])
            cell = cells.get(cell_id)
            if cell is None:
                continue
            anchor = (
                default_edge_anchor(
                    ir["direction"], self_loop=edge["from"] == edge["to"]
                )
                if presentation is None
                else presentation_edge_anchors[edge["id"]]
            )
            expected = {
                "id": cell_id,
                "value": edge["label"],
                "style": structured_edge_style(anchor),
                "edge": "1",
                "parent": "1",
                "source": node_cell_id(edge["from"]),
                "target": node_cell_id(edge["to"]),
            }
            if cell.attrib != expected:
                errors.append(issue("error", f"cell[{cell_id}]", "edge_mismatch", "连线类型、标签或端点与 IR 不一致"))
            if (
                edge["from"] in route_boxes
                and edge["to"] in route_boxes
                and math.isfinite(route_page_width)
                and math.isfinite(route_page_height)
            ):
                try:
                    expected_points = edge_route_points(
                        edge,
                        route_boxes,
                        anchor,
                        page_width=route_page_width,
                        page_height=route_page_height,
                        obstacle_ids=route_obstacle_ids,
                    )
                except ValueError as exc:
                    errors.append(
                        issue(
                            "error",
                            f"cell[{cell_id}].geometry",
                            "edge_route_invalid",
                            str(exc),
                        )
                    )
                else:
                    actual_points = cell.findall("./mxGeometry/Array[@as='points']/mxPoint")
                    try:
                        actual_values = [
                            (float(item.get("x", "nan")), float(item.get("y", "nan")))
                            for item in actual_points
                        ]
                    except ValueError:
                        actual_values = []
                    if len(actual_values) != len(expected_points) or any(
                        abs(actual[0] - expected_point[0]) > 1e-6
                        or abs(actual[1] - expected_point[1]) > 1e-6
                        for actual, expected_point in zip(actual_values, expected_points)
                    ):
                        errors.append(
                            issue(
                                "error",
                                f"cell[{cell_id}].geometry",
                                "edge_route_mismatch",
                                "连线锚点或折点与生成器的固定路径不一致",
                            )
                        )

        if presentation is not None:
            page = presentation["page"]
            if model.get("pageWidth") != str(page["width"]) or model.get("pageHeight") != str(page["height"]):
                errors.append(
                    issue(
                        "error",
                        "mxGraphModel",
                        "presentation_page_mismatch",
                        "页面尺寸与 presentation 不一致",
                    )
                )

            for visual in presentation["visuals"]:
                cell_id = visual_cell_id(visual["id"])
                cell = cells.get(cell_id)
                if cell is None:
                    continue
                expected = {
                    "id": cell_id,
                    "value": presentation_visual_value(presentation_groups, visual),
                    "style": PRESENTATION_STYLES[visual["kind"]],
                    "vertex": "1",
                    "parent": "1",
                    "connectable": "0",
                }
                if cell.attrib != expected:
                    errors.append(
                        issue(
                            "error",
                            f"cell[{cell_id}]",
                            "visual_mismatch",
                            "视觉单元的文案、样式或类型与 presentation 不一致",
                        )
                    )
                geometries = cell.findall("mxGeometry")
                if len(geometries) == 1:
                    geometry = geometries[0]
                    expected_geometry = {
                        "as": "geometry",
                        "x": str(visual["x"]),
                        "y": str(visual["y"]),
                        "width": str(visual["width"]),
                        "height": str(visual["height"]),
                    }
                    if geometry.attrib != expected_geometry:
                        errors.append(
                            issue(
                                "error",
                                f"cell[{cell_id}].geometry",
                                "visual_geometry_mismatch",
                                "视觉单元坐标与 presentation 不一致",
                            )
                        )

            for node_box in presentation["node_boxes"]:
                cell_id = node_cell_id(node_box["node_id"])
                cell = cells.get(cell_id)
                if cell is None:
                    continue
                geometries = cell.findall("mxGeometry")
                if len(geometries) == 1:
                    expected_geometry = {
                        "as": "geometry",
                        "x": str(node_box["x"]),
                        "y": str(node_box["y"]),
                        "width": str(node_box["width"]),
                        "height": str(node_box["height"]),
                    }
                    if geometries[0].attrib != expected_geometry:
                        errors.append(
                            issue(
                                "error",
                                f"cell[{cell_id}].geometry",
                                "node_box_geometry_mismatch",
                                "业务节点容器坐标与 presentation 不一致",
                            )
                        )

        if presentation is None:
            warnings.extend(
                _overlap_warnings(
                    [node_cell_id(item["id"]) for item in ir.get("nodes", [])], boxes
                )
            )

    report["valid"] = not errors
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("drawio", help="Path to .drawio file")
    parser.add_argument("--ir", help="Path to flow IR JSON for equivalence validation")
    parser.add_argument("--confirmation", help="Path to confirmation JSON")
    parser.add_argument(
        "--presentation",
        help="Optional layout-only presentation JSON used by the structured generator",
    )
    parser.add_argument("--json", action="store_true", help="Print a machine-readable report")
    args = parser.parse_args()

    if bool(args.ir) != bool(args.confirmation):
        print("ERROR: --ir and --confirmation must be supplied together", file=sys.stderr)
        return 2
    if args.presentation and not args.ir:
        print("ERROR: --presentation requires --ir and --confirmation", file=sys.stderr)
        return 2
    try:
        ir = load_json(args.ir) if args.ir else None
        confirmation = load_json(args.confirmation) if args.confirmation else None
        presentation = load_json(args.presentation) if args.presentation else None
        report = validate_drawio(
            args.drawio,
            ir=ir,
            confirmation=confirmation,
            presentation=presentation,
        )
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["errors"] + report["warnings"]:
            print(f"{item['level'].upper()} [{item['code']}] {item['path']}: {item['message']}")
        status = "VALID" if report["valid"] else "INVALID"
        print(
            f"{status}: {report['file']}, {report['cell_count']} cells, "
            f"{report['vertex_count']} vertices, {report['edge_count']} edges, "
            f"{report['visual_count']} visuals, {len(report['errors'])} errors, "
            f"{len(report['warnings'])} warnings"
        )
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
