#!/usr/bin/env python3
"""Shared validation, hashing, confirmation, and atomic-write helpers."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


MAX_JSON_BYTES = 5 * 1024 * 1024
MAX_SOURCES = 100
MAX_LANES = 50
MAX_NODES = 250
MAX_EDGES = 500
MAX_AUX_ITEMS = 250
MAX_LABEL_CHARS = 500
MAX_SHORT_TEXT_CHARS = 2_000

ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
INVALID_XML_CHAR_RE = re.compile(
    r"[\x7f-\x9f]|[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

NODE_KINDS = {
    "start",
    "process",
    "decision",
    "merge",
    "end",
    "subprocess",
    "document",
    "data",
}
CONFIDENCE_VALUES = {"high", "medium", "low"}
SOURCE_TYPES = {"image", "docx", "text", "markdown", "pdf", "xls", "xlsx", "csv", "tsv", "other"}

TOP_KEYS = {
    "schema_version",
    "revision",
    "title",
    "scope",
    "direction",
    "sources",
    "lanes",
    "nodes",
    "edges",
    "assumptions",
    "open_questions",
}
SOURCE_KEYS = {"id", "name", "type", "range", "notes"}
LANE_KEYS = {"id", "label"}
NODE_KEYS = {
    "id",
    "kind",
    "label",
    "lane",
    "content_groups",
    "source_refs",
    "confidence",
}
EDGE_KEYS = {"id", "from", "to", "label", "source_refs", "confidence"}
ASSUMPTION_KEYS = {"id", "text", "affects_logic", "source_refs"}
QUESTION_KEYS = {"id", "question", "blocking", "affected_ids", "source_refs"}
CONFIRMATION_KEYS = {
    "confirmation_version",
    "revision",
    "semantic_sha256",
    "confirmed_at",
    "confirmation_text",
}
CONTENT_GROUP_KINDS = {"heading", "pill", "card", "note"}


def issue(level: str, path: str, code: str, message: str) -> dict[str, str]:
    return {"level": level, "path": path, "code": code, "message": message}


def load_json(path: str | Path, *, max_bytes: int = MAX_JSON_BYTES) -> dict[str, Any]:
    source = Path(path)
    size = source.stat().st_size
    if size > max_bytes:
        raise ValueError(f"JSON file exceeds {max_bytes} bytes: {source}")
    try:
        value = json.loads(source.read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid UTF-8 JSON in {source}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"JSON root must be an object: {source}")
    return value


def _check_unknown(
    value: dict[str, Any], allowed: set[str], path: str, errors: list[dict[str, str]]
) -> None:
    for key in sorted(set(value) - allowed):
        errors.append(issue("error", f"{path}.{key}" if path else key, "unknown_field", "未知字段"))


def _string(
    value: Any,
    path: str,
    errors: list[dict[str, str]],
    *,
    allow_empty: bool = False,
    max_chars: int = MAX_SHORT_TEXT_CHARS,
) -> str | None:
    if not isinstance(value, str):
        errors.append(issue("error", path, "invalid_type", "必须是字符串"))
        return None
    if not allow_empty and not value.strip():
        errors.append(issue("error", path, "empty_string", "不得为空"))
    if len(value) > max_chars:
        errors.append(issue("error", path, "text_too_long", f"不得超过 {max_chars} 个字符"))
    if INVALID_XML_CHAR_RE.search(value):
        errors.append(issue("error", path, "control_character", "包含 XML 1.0 不允许的控制字符"))
    return value


def _identifier(value: Any, path: str, errors: list[dict[str, str]]) -> str | None:
    result = _string(value, path, errors, max_chars=64)
    if result is not None and not ID_RE.fullmatch(result):
        errors.append(
            issue(
                "error",
                path,
                "invalid_id",
                "ID 必须以 ASCII 字母开头，且只含字母、数字、下划线或连字符",
            )
        )
    return result


def _object_list(
    value: Any,
    path: str,
    errors: list[dict[str, str]],
    *,
    maximum: int,
    minimum: int = 0,
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        errors.append(issue("error", path, "invalid_type", "必须是数组"))
        return []
    if len(value) < minimum:
        errors.append(issue("error", path, "too_few_items", f"至少需要 {minimum} 项"))
    if len(value) > maximum:
        errors.append(issue("error", path, "too_many_items", f"不得超过 {maximum} 项"))
    result: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            errors.append(issue("error", f"{path}[{index}]", "invalid_type", "必须是对象"))
            result.append({})
        else:
            result.append(item)
    return result


def _string_list(
    value: Any,
    path: str,
    errors: list[dict[str, str]],
    *,
    max_items: int = 100,
) -> list[str]:
    if not isinstance(value, list):
        errors.append(issue("error", path, "invalid_type", "必须是字符串数组"))
        return []
    if len(value) > max_items:
        errors.append(issue("error", path, "too_many_items", f"不得超过 {max_items} 项"))
    result: list[str] = []
    for index, item in enumerate(value):
        text = _string(item, f"{path}[{index}]", errors, max_chars=MAX_SHORT_TEXT_CHARS)
        if text is not None:
            result.append(text)
    return result


def _duplicate_ids(
    items: Iterable[dict[str, Any]], path: str, errors: list[dict[str, str]]
) -> set[str]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for index, item in enumerate(items):
        item_id = item.get("id")
        if isinstance(item_id, str):
            if item_id in seen:
                duplicates.add(item_id)
                errors.append(
                    issue("error", f"{path}[{index}].id", "duplicate_id", f"重复 ID：{item_id}")
                )
            seen.add(item_id)
    return duplicates


def _source_ref_valid(ref: str, source_ids: set[str]) -> bool:
    return any(ref == source_id or ref.startswith(f"{source_id}:") for source_id in source_ids)


def label_tokens(label: str) -> list[str]:
    """Split a composite node label into the ordered text fields shown to the user."""

    lines = label.splitlines() or [""]
    first = lines[0]
    groups: list[list[str]] = []
    if "（" in first and first.endswith("）"):
        heading, detail = first.split("（", 1)
        groups.append([heading, detail[:-1]])
    elif " L" in first and " · " in first:
        split_at = first.find(" L")
        groups.append([first[:split_at], first[split_at + 1 :]])
    else:
        groups.append([first])
    groups.extend(line.split("｜") for line in lines[1:])
    return [token.strip() for group in groups for token in group if token.strip()]


def content_group_texts(group: dict[str, Any]) -> list[str]:
    """Return a content group's visible fields in their confirmed reading order."""

    kind = group.get("kind")
    if kind in {"heading", "card"}:
        values = [group.get("title")]
        if group.get("subtitle") is not None:
            values.append(group.get("subtitle"))
        return [value for value in values if isinstance(value, str)]
    if kind in {"pill", "note"}:
        value = group.get("text")
        return [value] if isinstance(value, str) else []
    return []


def validate_ir(
    data: dict[str, Any], *, confirm_ready: bool = False
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return (errors, warnings) without mutating the IR."""

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    _check_unknown(data, TOP_KEYS, "", errors)

    required_top = TOP_KEYS
    for key in sorted(required_top - set(data)):
        errors.append(issue("error", key, "missing_field", "缺少必填字段"))

    if data.get("schema_version") != "1.0":
        errors.append(issue("error", "schema_version", "unsupported_version", "必须为 1.0"))
    revision = data.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        errors.append(issue("error", "revision", "invalid_revision", "必须是从 1 开始的整数"))
    _string(data.get("title"), "title", errors, max_chars=200)
    _string(data.get("scope"), "scope", errors, max_chars=MAX_SHORT_TEXT_CHARS)
    if data.get("direction") not in {"LR", "TB"}:
        errors.append(issue("error", "direction", "invalid_enum", "只允许 LR 或 TB"))

    sources = _object_list(data.get("sources"), "sources", errors, maximum=MAX_SOURCES, minimum=1)
    lanes = _object_list(data.get("lanes"), "lanes", errors, maximum=MAX_LANES)
    nodes = _object_list(data.get("nodes"), "nodes", errors, maximum=MAX_NODES, minimum=1)
    edges = _object_list(data.get("edges"), "edges", errors, maximum=MAX_EDGES)
    assumptions = _object_list(
        data.get("assumptions"), "assumptions", errors, maximum=MAX_AUX_ITEMS
    )
    questions = _object_list(
        data.get("open_questions"), "open_questions", errors, maximum=MAX_AUX_ITEMS
    )

    for collection, path in (
        (sources, "sources"),
        (lanes, "lanes"),
        (nodes, "nodes"),
        (edges, "edges"),
        (assumptions, "assumptions"),
        (questions, "open_questions"),
    ):
        _duplicate_ids(collection, path, errors)

    source_ids: set[str] = set()
    for index, source in enumerate(sources):
        path = f"sources[{index}]"
        _check_unknown(source, SOURCE_KEYS, path, errors)
        for key in sorted(SOURCE_KEYS - set(source)):
            errors.append(issue("error", f"{path}.{key}", "missing_field", "缺少必填字段"))
        source_id = _identifier(source.get("id"), f"{path}.id", errors)
        if source_id:
            source_ids.add(source_id)
        _string(source.get("name"), f"{path}.name", errors, max_chars=500)
        if source.get("type") not in SOURCE_TYPES:
            errors.append(issue("error", f"{path}.type", "invalid_enum", "不支持的来源类型"))
        _string(source.get("range"), f"{path}.range", errors, max_chars=1_000)
        _string(source.get("notes"), f"{path}.notes", errors, allow_empty=True)

    lane_ids: set[str] = set()
    for index, lane in enumerate(lanes):
        path = f"lanes[{index}]"
        _check_unknown(lane, LANE_KEYS, path, errors)
        for key in sorted(LANE_KEYS - set(lane)):
            errors.append(issue("error", f"{path}.{key}", "missing_field", "缺少必填字段"))
        lane_id = _identifier(lane.get("id"), f"{path}.id", errors)
        if lane_id:
            lane_ids.add(lane_id)
        _string(lane.get("label"), f"{path}.label", errors, max_chars=200)

    node_ids: set[str] = set()
    for index, node in enumerate(nodes):
        path = f"nodes[{index}]"
        _check_unknown(node, NODE_KEYS, path, errors)
        required = {"id", "kind", "label", "source_refs", "confidence"}
        for key in sorted(required - set(node)):
            errors.append(issue("error", f"{path}.{key}", "missing_field", "缺少必填字段"))
        node_id = _identifier(node.get("id"), f"{path}.id", errors)
        if node_id:
            node_ids.add(node_id)
        if node.get("kind") not in NODE_KINDS:
            errors.append(issue("error", f"{path}.kind", "invalid_enum", "不支持的节点类型"))
        _string(node.get("label"), f"{path}.label", errors, max_chars=MAX_LABEL_CHARS)
        if "content_groups" in node:
            groups = _object_list(
                node.get("content_groups"),
                f"{path}.content_groups",
                errors,
                maximum=MAX_AUX_ITEMS,
                minimum=1,
            )
            _duplicate_ids(groups, f"{path}.content_groups", errors)
            visible_texts: list[str] = []
            heading_count = 0
            for group_index, group in enumerate(groups):
                group_path = f"{path}.content_groups[{group_index}]"
                kind = group.get("kind")
                if kind in {"heading", "card"}:
                    allowed = {"id", "kind", "title", "subtitle"}
                    required = {"id", "kind", "title"}
                elif kind in {"pill", "note"}:
                    allowed = {"id", "kind", "text"}
                    required = allowed
                else:
                    allowed = {"id", "kind"}
                    required = allowed
                _check_unknown(group, allowed, group_path, errors)
                for key in sorted(required - set(group)):
                    errors.append(
                        issue("error", f"{group_path}.{key}", "missing_field", "缺少必填字段")
                    )
                _identifier(group.get("id"), f"{group_path}.id", errors)
                if kind not in CONTENT_GROUP_KINDS:
                    errors.append(
                        issue(
                            "error",
                            f"{group_path}.kind",
                            "invalid_enum",
                            "只允许 heading、pill、card 或 note",
                        )
                    )
                if kind == "heading":
                    heading_count += 1
                if kind in {"heading", "card"}:
                    _string(group.get("title"), f"{group_path}.title", errors, max_chars=MAX_LABEL_CHARS)
                    if "subtitle" in group:
                        _string(
                            group.get("subtitle"),
                            f"{group_path}.subtitle",
                            errors,
                            max_chars=MAX_LABEL_CHARS,
                        )
                elif kind in {"pill", "note"}:
                    _string(group.get("text"), f"{group_path}.text", errors, max_chars=MAX_LABEL_CHARS)
                visible_texts.extend(content_group_texts(group))

            if heading_count != 1 or not groups or groups[0].get("kind") != "heading":
                errors.append(
                    issue(
                        "error",
                        f"{path}.content_groups",
                        "invalid_content_heading",
                        "必须且只能有一个 heading，并且它必须是第一组",
                    )
                )
            label = node.get("label")
            if isinstance(label, str) and visible_texts != label_tokens(label):
                errors.append(
                    issue(
                        "error",
                        f"{path}.content_groups",
                        "content_label_mismatch",
                        "结构化分组必须按顺序无损覆盖节点 label 的全部文本片段",
                    )
                )
        if node.get("confidence") not in CONFIDENCE_VALUES:
            errors.append(issue("error", f"{path}.confidence", "invalid_enum", "只允许 high、medium 或 low"))
        refs = _string_list(node.get("source_refs"), f"{path}.source_refs", errors)
        if not refs:
            warnings.append(issue("warning", f"{path}.source_refs", "missing_trace", "节点没有来源定位"))
        for ref_index, ref in enumerate(refs):
            if not _source_ref_valid(ref, source_ids):
                errors.append(
                    issue(
                        "error",
                        f"{path}.source_refs[{ref_index}]",
                        "unknown_source_ref",
                        f"来源引用无法匹配 sources：{ref}",
                    )
                )
        lane = node.get("lane")
        if lanes:
            if not isinstance(lane, str) or lane not in lane_ids:
                errors.append(issue("error", f"{path}.lane", "unknown_lane", "必须引用现有泳道"))
        elif lane not in (None, ""):
            errors.append(issue("error", f"{path}.lane", "unexpected_lane", "没有定义泳道，节点不得引用泳道"))

    edge_ids: set[str] = set()
    for index, edge in enumerate(edges):
        path = f"edges[{index}]"
        _check_unknown(edge, EDGE_KEYS, path, errors)
        for key in sorted(EDGE_KEYS - set(edge)):
            errors.append(issue("error", f"{path}.{key}", "missing_field", "缺少必填字段"))
        edge_id = _identifier(edge.get("id"), f"{path}.id", errors)
        if edge_id:
            edge_ids.add(edge_id)
        source = _identifier(edge.get("from"), f"{path}.from", errors)
        target = _identifier(edge.get("to"), f"{path}.to", errors)
        if source and source not in node_ids:
            errors.append(issue("error", f"{path}.from", "dangling_edge", f"未知节点：{source}"))
        if target and target not in node_ids:
            errors.append(issue("error", f"{path}.to", "dangling_edge", f"未知节点：{target}"))
        _string(edge.get("label"), f"{path}.label", errors, allow_empty=True, max_chars=200)
        if edge.get("confidence") not in CONFIDENCE_VALUES:
            errors.append(issue("error", f"{path}.confidence", "invalid_enum", "只允许 high、medium 或 low"))
        refs = _string_list(edge.get("source_refs"), f"{path}.source_refs", errors)
        if not refs:
            warnings.append(issue("warning", f"{path}.source_refs", "missing_trace", "连线没有来源定位"))
        for ref_index, ref in enumerate(refs):
            if not _source_ref_valid(ref, source_ids):
                errors.append(
                    issue(
                        "error",
                        f"{path}.source_refs[{ref_index}]",
                        "unknown_source_ref",
                        f"来源引用无法匹配 sources：{ref}",
                    )
                )

    assumption_ids: set[str] = set()
    for index, assumption in enumerate(assumptions):
        path = f"assumptions[{index}]"
        _check_unknown(assumption, ASSUMPTION_KEYS, path, errors)
        for key in sorted(ASSUMPTION_KEYS - set(assumption)):
            errors.append(issue("error", f"{path}.{key}", "missing_field", "缺少必填字段"))
        assumption_id = _identifier(assumption.get("id"), f"{path}.id", errors)
        if assumption_id:
            assumption_ids.add(assumption_id)
        _string(assumption.get("text"), f"{path}.text", errors)
        if not isinstance(assumption.get("affects_logic"), bool):
            errors.append(issue("error", f"{path}.affects_logic", "invalid_type", "必须是布尔值"))
        refs = _string_list(assumption.get("source_refs"), f"{path}.source_refs", errors)
        for ref_index, ref in enumerate(refs):
            if not _source_ref_valid(ref, source_ids):
                errors.append(
                    issue(
                        "error",
                        f"{path}.source_refs[{ref_index}]",
                        "unknown_source_ref",
                        f"来源引用无法匹配 sources：{ref}",
                    )
                )

    question_ids: set[str] = set()
    affected_valid = node_ids | edge_ids
    for index, question in enumerate(questions):
        path = f"open_questions[{index}]"
        _check_unknown(question, QUESTION_KEYS, path, errors)
        for key in sorted(QUESTION_KEYS - set(question)):
            errors.append(issue("error", f"{path}.{key}", "missing_field", "缺少必填字段"))
        question_id = _identifier(question.get("id"), f"{path}.id", errors)
        if question_id:
            question_ids.add(question_id)
        _string(question.get("question"), f"{path}.question", errors)
        blocking = question.get("blocking")
        if not isinstance(blocking, bool):
            errors.append(issue("error", f"{path}.blocking", "invalid_type", "必须是布尔值"))
        elif blocking and confirm_ready:
            errors.append(issue("error", f"{path}.blocking", "blocking_question", "阻塞问题未解决，不能确认"))
        affected = _string_list(question.get("affected_ids"), f"{path}.affected_ids", errors)
        for affected_index, item_id in enumerate(affected):
            if item_id not in affected_valid:
                errors.append(
                    issue(
                        "error",
                        f"{path}.affected_ids[{affected_index}]",
                        "unknown_affected_id",
                        f"未知节点或连线：{item_id}",
                    )
                )
        refs = _string_list(question.get("source_refs"), f"{path}.source_refs", errors)
        for ref_index, ref in enumerate(refs):
            if not _source_ref_valid(ref, source_ids):
                errors.append(
                    issue(
                        "error",
                        f"{path}.source_refs[{ref_index}]",
                        "unknown_source_ref",
                        f"来源引用无法匹配 sources：{ref}",
                    )
                )

    # Avoid ambiguous IDs in user-facing tables even though XML IDs are prefixed.
    id_groups = {
        "sources": source_ids,
        "lanes": lane_ids,
        "nodes": node_ids,
        "edges": edge_ids,
        "assumptions": assumption_ids,
        "open_questions": question_ids,
    }
    group_names = list(id_groups)
    for left_index, left_name in enumerate(group_names):
        for right_name in group_names[left_index + 1 :]:
            for duplicate in sorted(id_groups[left_name] & id_groups[right_name]):
                errors.append(
                    issue(
                        "error",
                        duplicate,
                        "cross_category_duplicate_id",
                        f"ID 同时出现在 {left_name} 和 {right_name}",
                    )
                )

    # Topology diagnostics; only incomplete decision semantics become hard errors at confirmation.
    incoming = {node_id: 0 for node_id in node_ids}
    outgoing: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in node_ids}
    for edge in edges:
        source, target = edge.get("from"), edge.get("to")
        if source in outgoing and target in incoming:
            outgoing[source].append(edge)
            incoming[target] += 1

    for index, node in enumerate(nodes):
        node_id = node.get("id")
        kind = node.get("kind")
        if node_id not in incoming:
            continue
        if kind == "decision":
            labels = [edge.get("label") for edge in outgoing[node_id]]
            invalid = len(labels) < 2 or any(not isinstance(label, str) or not label.strip() for label in labels)
            normalized = [label.strip() for label in labels if isinstance(label, str)]
            if len(set(normalized)) != len(normalized):
                invalid = True
            if invalid:
                target = errors if confirm_ready else warnings
                target.append(
                    issue(
                        "error" if confirm_ready else "warning",
                        f"nodes[{index}]",
                        "incomplete_decision",
                        "判断节点需要至少两个带非空且不重复标签的出口",
                    )
                )
        if kind == "merge" and (incoming[node_id] < 2 or len(outgoing[node_id]) > 1):
            warnings.append(
                issue(
                    "warning",
                    f"nodes[{index}]",
                    "unusual_merge",
                    "汇合节点通常至少两条入边且至多一条出边，请核对",
                )
            )
        if kind == "start" and incoming[node_id] > 0:
            warnings.append(issue("warning", f"nodes[{index}]", "start_has_incoming", "开始节点存在入边"))
        if kind == "end" and outgoing[node_id]:
            warnings.append(issue("warning", f"nodes[{index}]", "end_has_outgoing", "结束节点存在出边"))
        if not incoming[node_id] and not outgoing[node_id] and len(nodes) > 1:
            warnings.append(issue("warning", f"nodes[{index}]", "isolated_node", "节点没有任何连线"))

    starts = [node.get("id") for node in nodes if node.get("kind") == "start" and node.get("id") in node_ids]
    ends = [node.get("id") for node in nodes if node.get("kind") == "end" and node.get("id") in node_ids]
    if not starts:
        warnings.append(issue("warning", "nodes", "missing_start", "没有 start 节点"))
    if not ends:
        warnings.append(issue("warning", "nodes", "missing_end", "没有 end 节点"))
    if len(starts) > 1:
        warnings.append(issue("warning", "nodes", "multiple_starts", "存在多个 start 节点，请确认范围"))
    if len(ends) > 1:
        warnings.append(issue("warning", "nodes", "multiple_ends", "存在多个 end 节点，请确认范围"))

    if starts:
        reachable: set[str] = set()
        stack = list(starts)
        while stack:
            current = stack.pop()
            if current in reachable:
                continue
            reachable.add(current)
            stack.extend(
                edge.get("to")
                for edge in outgoing.get(current, [])
                if edge.get("to") in node_ids
            )
        for index, node in enumerate(nodes):
            node_id = node.get("id")
            if node_id in node_ids and node_id not in reachable:
                warnings.append(
                    issue(
                        "warning",
                        f"nodes[{index}]",
                        "unreachable_from_start",
                        "从任何 start 节点均不可达",
                    )
                )

    return errors, warnings


def semantic_projection(data: dict[str, Any]) -> dict[str, Any]:
    """Return the exact semantic fields covered by user confirmation."""

    def sorted_by_id(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(items, key=lambda item: item.get("id", ""))

    lanes = [
        {"id": item["id"], "label": item["label"]}
        for item in sorted_by_id(data.get("lanes", []))
    ]
    nodes = []
    for item in sorted_by_id(data.get("nodes", [])):
        projected = {"id": item["id"], "kind": item["kind"], "label": item["label"]}
        if item.get("lane"):
            projected["lane"] = item["lane"]
        if "content_groups" in item:
            projected["content_groups"] = [
                {
                    key: group[key]
                    for key in ("id", "kind", "title", "subtitle", "text")
                    if key in group
                }
                for group in item["content_groups"]
            ]
        nodes.append(projected)
    edges = [
        {
            "id": item["id"],
            "from": item["from"],
            "to": item["to"],
            "label": item["label"],
        }
        for item in sorted_by_id(data.get("edges", []))
    ]
    assumptions = [
        {"id": item["id"], "text": item["text"], "affects_logic": True}
        for item in sorted_by_id(data.get("assumptions", []))
        if item.get("affects_logic") is True
    ]
    projection = {
        "semantic_schema_version": "1.0",
        "title": data.get("title"),
        "scope": data.get("scope"),
        "lanes": lanes,
        "nodes": nodes,
        "edges": edges,
        "assumptions": assumptions,
    }

    def normalize(value: Any) -> Any:
        if isinstance(value, str):
            return unicodedata.normalize("NFC", value)
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in value.items()}
        return value

    return normalize(projection)


def semantic_sha256(data: dict[str, Any]) -> str:
    payload = json.dumps(
        semantic_projection(data),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def expected_confirmation_text(data: dict[str, Any]) -> str:
    return f"确认 v{data.get('revision')} 逻辑无误"


def make_confirmation(data: dict[str, Any], confirmation_text: str) -> dict[str, Any]:
    errors, _warnings = validate_ir(data, confirm_ready=True)
    if errors:
        rendered = "; ".join(f"{item['path']}: {item['message']}" for item in errors[:8])
        raise ValueError(f"IR is not confirmation-ready: {rendered}")
    expected = expected_confirmation_text(data)
    if confirmation_text != expected:
        raise ValueError(f"Confirmation text must exactly equal: {expected}")
    return {
        "confirmation_version": "1.0",
        "revision": data["revision"],
        "semantic_sha256": semantic_sha256(data),
        "confirmed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "confirmation_text": confirmation_text,
    }


def verify_confirmation(
    data: dict[str, Any], confirmation: dict[str, Any]
) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    _check_unknown(confirmation, CONFIRMATION_KEYS, "confirmation", errors)
    for key in sorted(CONFIRMATION_KEYS - set(confirmation)):
        errors.append(issue("error", f"confirmation.{key}", "missing_field", "缺少确认字段"))
    if confirmation.get("confirmation_version") != "1.0":
        errors.append(issue("error", "confirmation.confirmation_version", "unsupported_version", "必须为 1.0"))
    confirmation_revision = confirmation.get("revision")
    data_revision = data.get("revision")
    if (
        isinstance(confirmation_revision, bool)
        or not isinstance(confirmation_revision, int)
        or isinstance(data_revision, bool)
        or not isinstance(data_revision, int)
        or confirmation_revision != data_revision
    ):
        errors.append(issue("error", "confirmation.revision", "revision_mismatch", "确认版本与当前 IR 不一致"))
    actual_hash = confirmation.get("semantic_sha256")
    if not isinstance(actual_hash, str) or not SHA256_RE.fullmatch(actual_hash):
        errors.append(issue("error", "confirmation.semantic_sha256", "invalid_hash", "不是有效 SHA-256"))
    elif actual_hash != semantic_sha256(data):
        errors.append(issue("error", "confirmation.semantic_sha256", "hash_mismatch", "确认语义与当前 IR 不一致"))
    expected_text = expected_confirmation_text(data)
    if confirmation.get("confirmation_text") != expected_text:
        errors.append(issue("error", "confirmation.confirmation_text", "text_mismatch", f"必须为：{expected_text}"))
    confirmed_at = confirmation.get("confirmed_at")
    timestamp_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")
    if not isinstance(confirmed_at, str) or not timestamp_re.fullmatch(confirmed_at):
        errors.append(issue("error", "confirmation.confirmed_at", "invalid_timestamp", "必须是 UTC ISO-8601 时间"))
    else:
        try:
            parsed = datetime.fromisoformat(confirmed_at[:-1] + "+00:00")
            if not math.isfinite(parsed.timestamp()):
                raise ValueError
        except (ValueError, OverflowError):
            errors.append(issue("error", "confirmation.confirmed_at", "invalid_timestamp", "无法解析时间"))
    return errors


def atomic_write_bytes(path: str | Path, payload: bytes, *, overwrite: bool = False) -> None:
    target = Path(path)
    if target.exists() and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing file without --overwrite: {target}")
    if not target.parent.is_dir():
        raise FileNotFoundError(f"Output directory does not exist: {target.parent}")
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def atomic_write_json(path: str | Path, value: dict[str, Any], *, overwrite: bool = False) -> None:
    payload = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    atomic_write_bytes(path, payload, overwrite=overwrite)
