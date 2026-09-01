#!/usr/bin/env python3
"""Regression tests for confirmation gating and Draw.io invariants."""

from __future__ import annotations

import copy
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from build_drawio import (  # noqa: E402
    build_drawio_xml,
    edge_cell_id,
    node_cell_id,
    presentation_group_fields,
    visual_cell_id,
)
from flow_ir import (  # noqa: E402
    label_tokens,
    make_confirmation,
    semantic_sha256,
    validate_ir,
    verify_confirmation,
)
from validate_drawio import validate_drawio  # noqa: E402


def source() -> dict:
    return {
        "id": "SRC1",
        "name": "审批 & 流程 <原稿>.pdf",
        "type": "pdf",
        "range": "p1-p3",
        "notes": "文本层",
    }


def branch_ir() -> dict:
    return {
        "schema_version": "1.0",
        "revision": 3,
        "title": "采购 <审批> & 归档",
        "scope": "从提交到结束",
        "direction": "LR",
        "sources": [source()],
        "lanes": [
            {"id": "L1", "label": "申请人"},
            {"id": "L2", "label": "审批人"},
        ],
        "nodes": [
            {"id": "N1", "kind": "start", "label": "开始", "lane": "L1", "source_refs": ["SRC1:p1"], "confidence": "high"},
            {"id": "N2", "kind": "process", "label": "提交 <材料> & \"签名\"\n第二行", "lane": "L1", "source_refs": ["SRC1:p1"], "confidence": "high"},
            {"id": "N3", "kind": "decision", "label": "金额 > 1 万？", "lane": "L2", "source_refs": ["SRC1:p2"], "confidence": "high"},
            {"id": "N4", "kind": "process", "label": "经理审批", "lane": "L2", "source_refs": ["SRC1:p2"], "confidence": "high"},
            {"id": "N5", "kind": "process", "label": "自动通过", "lane": "L2", "source_refs": ["SRC1:p2"], "confidence": "high"},
            {"id": "N6", "kind": "merge", "label": "汇合", "lane": "L2", "source_refs": ["SRC1:p3"], "confidence": "high"},
            {"id": "N7", "kind": "end", "label": "结束", "lane": "L2", "source_refs": ["SRC1:p3"], "confidence": "high"},
        ],
        "edges": [
            {"id": "E1", "from": "N1", "to": "N2", "label": "", "source_refs": ["SRC1:p1"], "confidence": "high"},
            {"id": "E2", "from": "N2", "to": "N3", "label": "", "source_refs": ["SRC1:p2"], "confidence": "high"},
            {"id": "E3", "from": "N3", "to": "N4", "label": "是 & 需审批", "source_refs": ["SRC1:p2"], "confidence": "high"},
            {"id": "E4", "from": "N3", "to": "N5", "label": "否 <自动>", "source_refs": ["SRC1:p2"], "confidence": "high"},
            {"id": "E5", "from": "N4", "to": "N6", "label": "通过", "source_refs": ["SRC1:p3"], "confidence": "high"},
            {"id": "E6", "from": "N5", "to": "N6", "label": "", "source_refs": ["SRC1:p3"], "confidence": "high"},
            {"id": "E7", "from": "N6", "to": "N7", "label": "", "source_refs": ["SRC1:p3"], "confidence": "high"},
        ],
        "assumptions": [
            {"id": "A1", "text": "同页箭头表示顺序", "affects_logic": True, "source_refs": ["SRC1:p2"]}
        ],
        "open_questions": [],
    }


def structured_presentation(data: dict) -> dict:
    node_boxes = []
    visuals = []
    for index, node in enumerate(data["nodes"]):
        y = 20 + index * 110
        node_boxes.append(
            {
                "node_id": node["id"],
                "box_kind": "layer",
                "x": 40,
                "y": y,
                "width": 900,
                "height": 90,
            }
        )
        body_index = 0
        for group in node["content_groups"]:
            for field, kind in presentation_group_fields(group):
                if group["kind"] == "heading":
                    x = 70 if field == "title" else 500
                    visual_y = y + 10
                    width = 400
                else:
                    if group["kind"] not in {"pill", "note"}:
                        raise AssertionError("structured_presentation helper only emits layer content")
                    x = 70 + body_index * 180
                    visual_y = y + 52
                    width = 160
                    body_index += 1
                suffix = "background" if field is None else field
                visuals.append(
                    {
                        "id": f"label_{node['id']}_{group['id']}_{suffix}",
                        "owner": node["id"],
                        "kind": kind,
                        "group": group["id"],
                        "field": field,
                        "x": x,
                        "y": visual_y,
                        "width": width,
                        "height": 24,
                    }
                )
    return {
        "schema_version": "1.0",
        "profile": "absolute-flat-v1",
        "semantic_sha256": semantic_sha256(data),
        "page": {"width": 1000, "height": 20 + len(data["nodes"]) * 110},
        "node_boxes": node_boxes,
        "visuals": visuals,
        "edge_anchors": [
            {
                "edge_id": edge["id"],
                "exit_x": 0.5,
                "exit_y": 1,
                "entry_x": 0.5,
                "entry_y": 0,
            }
            for edge in data["edges"]
        ],
    }


def presentation_ir() -> dict:
    data = branch_ir()
    data["lanes"] = []
    for node in data["nodes"]:
        node.pop("lane")
        tokens = label_tokens(node["label"])
        node["content_groups"] = [
            {
                "id": f"G_{node['id']}_HEADING",
                "kind": "heading",
                "title": tokens[0],
            },
            *[
                {
                    "id": f"G_{node['id']}_PILL_{index}",
                    "kind": "pill",
                    "text": token,
                }
                for index, token in enumerate(tokens[1:], start=1)
            ],
        ]
    return data


def card_ir() -> dict:
    return {
        "schema_version": "1.0",
        "revision": 1,
        "title": "侧栏卡片",
        "scope": "验证卡片内容绑定与层叠顺序",
        "direction": "TB",
        "sources": [source()],
        "lanes": [],
        "nodes": [
            {
                "id": "N_BAND",
                "kind": "subprocess",
                "label": "辅助带（说明）\n卡片一｜SUBTITLE ONE\n卡片二｜SUBTITLE TWO",
                "content_groups": [
                    {
                        "id": "G_HEAD",
                        "kind": "heading",
                        "title": "辅助带",
                        "subtitle": "说明",
                    },
                    {
                        "id": "G_CARD_1",
                        "kind": "card",
                        "title": "卡片一",
                        "subtitle": "SUBTITLE ONE",
                    },
                    {
                        "id": "G_CARD_2",
                        "kind": "card",
                        "title": "卡片二",
                        "subtitle": "SUBTITLE TWO",
                    },
                ],
                "source_refs": ["SRC1:p1"],
                "confidence": "high",
            }
        ],
        "edges": [],
        "assumptions": [],
        "open_questions": [],
    }


def card_presentation(data: dict) -> dict:
    visuals = [
        {
            "id": "band_heading_title",
            "owner": "N_BAND",
            "kind": "title",
            "group": "G_HEAD",
            "field": "title",
            "x": 40,
            "y": 35,
            "width": 180,
            "height": 30,
        },
        {
            "id": "band_heading_subtitle",
            "owner": "N_BAND",
            "kind": "subtitle",
            "group": "G_HEAD",
            "field": "subtitle",
            "x": 230,
            "y": 35,
            "width": 160,
            "height": 30,
        },
    ]
    for index, (group_id, top) in enumerate((("G_CARD_1", 90), ("G_CARD_2", 220)), start=1):
        visuals.extend(
            [
                {
                    "id": f"band_card_{index}_background",
                    "owner": "N_BAND",
                    "kind": "card",
                    "group": group_id,
                    "field": None,
                    "x": 40,
                    "y": top,
                    "width": 360,
                    "height": 100,
                },
                {
                    "id": f"band_card_{index}_title",
                    "owner": "N_BAND",
                    "kind": "card_title",
                    "group": group_id,
                    "field": "title",
                    "x": 55,
                    "y": top + 15,
                    "width": 250,
                    "height": 24,
                },
                {
                    "id": f"band_card_{index}_subtitle",
                    "owner": "N_BAND",
                    "kind": "card_subtitle",
                    "group": group_id,
                    "field": "subtitle",
                    "x": 55,
                    "y": top + 50,
                    "width": 300,
                    "height": 20,
                },
            ]
        )
    return {
        "schema_version": "1.0",
        "profile": "absolute-flat-v1",
        "semantic_sha256": semantic_sha256(data),
        "page": {"width": 440, "height": 400},
        "node_boxes": [
            {
                "node_id": "N_BAND",
                "box_kind": "left_band",
                "x": 20,
                "y": 20,
                "width": 400,
                "height": 360,
            }
        ],
        "visuals": visuals,
        "edge_anchors": [],
    }


def context_frame_ir() -> dict:
    return {
        "schema_version": "1.0",
        "revision": 1,
        "title": "上下文框内流程",
        "scope": "验证大背景框、可连接步骤胶囊及其确定性层叠顺序",
        "direction": "LR",
        "sources": [source()],
        "lanes": [],
        # Put the context last deliberately; the structured generator must still
        # emit it first so its background cannot cover the two process nodes.
        "nodes": [
            {
                "id": "N_STEP_A",
                "kind": "process",
                "label": "创建项目",
                "content_groups": [
                    {"id": "G_STEP_A", "kind": "heading", "title": "创建项目"}
                ],
                "source_refs": ["SRC1:p1"],
                "confidence": "high",
            },
            {
                "id": "N_STEP_B",
                "kind": "process",
                "label": "上传资料",
                "content_groups": [
                    {"id": "G_STEP_B", "kind": "heading", "title": "上传资料"}
                ],
                "source_refs": ["SRC1:p1"],
                "confidence": "high",
            },
            {
                "id": "N_CONTEXT",
                "kind": "subprocess",
                "label": "核心任务（CORE USER JOB）\n可看见 · 可修改 · 可追溯",
                "content_groups": [
                    {
                        "id": "G_CONTEXT_HEAD",
                        "kind": "heading",
                        "title": "核心任务",
                        "subtitle": "CORE USER JOB",
                    },
                    {
                        "id": "G_CONTEXT_NOTE",
                        "kind": "note",
                        "text": "可看见 · 可修改 · 可追溯",
                    },
                ],
                "source_refs": ["SRC1:p1"],
                "confidence": "high",
            },
        ],
        "edges": [
            {
                "id": "E_STEP_A_B",
                "from": "N_STEP_A",
                "to": "N_STEP_B",
                "label": "",
                "source_refs": ["SRC1:p1"],
                "confidence": "high",
            }
        ],
        "assumptions": [],
        "open_questions": [],
    }


def context_frame_presentation(data: dict) -> dict:
    return {
        "schema_version": "1.0",
        "profile": "absolute-flat-v1",
        "semantic_sha256": semantic_sha256(data),
        "page": {"width": 800, "height": 420},
        "node_boxes": [
            {
                "node_id": "N_STEP_A",
                "box_kind": "pill_node",
                "x": 100,
                "y": 180,
                "width": 160,
                "height": 56,
            },
            {
                "node_id": "N_STEP_B",
                "box_kind": "pill_node",
                "x": 350,
                "y": 180,
                "width": 160,
                "height": 56,
            },
            {
                "node_id": "N_CONTEXT",
                "box_kind": "context_frame",
                "x": 20,
                "y": 20,
                "width": 760,
                "height": 380,
            },
        ],
        "visuals": [
            {
                "id": "context_title",
                "owner": "N_CONTEXT",
                "kind": "title",
                "group": "G_CONTEXT_HEAD",
                "field": "title",
                "x": 60,
                "y": 50,
                "width": 300,
                "height": 34,
            },
            {
                "id": "context_subtitle",
                "owner": "N_CONTEXT",
                "kind": "subtitle",
                "group": "G_CONTEXT_HEAD",
                "field": "subtitle",
                "x": 380,
                "y": 50,
                "width": 220,
                "height": 24,
            },
            {
                "id": "context_note",
                "owner": "N_CONTEXT",
                "kind": "note",
                "group": "G_CONTEXT_NOTE",
                "field": "text",
                "x": 60,
                "y": 330,
                "width": 500,
                "height": 24,
            },
            {
                "id": "step_a_title",
                "owner": "N_STEP_A",
                "kind": "step_title",
                "group": "G_STEP_A",
                "field": "title",
                "x": 100,
                "y": 180,
                "width": 160,
                "height": 56,
            },
            {
                "id": "step_b_title",
                "owner": "N_STEP_B",
                "kind": "step_title",
                "group": "G_STEP_B",
                "field": "title",
                "x": 350,
                "y": 180,
                "width": 160,
                "height": 56,
            },
        ],
        "edge_anchors": [
            {
                "edge_id": "E_STEP_A_B",
                "exit_x": 1,
                "exit_y": 0.5,
                "entry_x": 0,
                "entry_y": 0.5,
            }
        ],
    }


class FlowchartSkillTests(unittest.TestCase):
    def _validate_mutated_xml(self, data: dict, confirmation: dict, root: ET.Element) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "mutated.drawio"
            drawio.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
            return validate_drawio(drawio, ir=data, confirmation=confirmation)

    def test_special_characters_round_trip_and_equivalence(self) -> None:
        data = branch_ir()
        errors, _warnings = validate_ir(data, confirm_ready=True)
        self.assertEqual(errors, [])
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        payload = build_drawio_xml(data, confirmation)
        root = ET.fromstring(payload)
        values = {cell.get("id"): cell.get("value") for cell in root.findall("./diagram/mxGraphModel/root/mxCell")}
        self.assertEqual(values[node_cell_id("N2")], '提交 <材料> & "签名"\n第二行')
        self.assertEqual(values[edge_cell_id("E3")], "是 & 需审批")
        self.assertNotIn(b"<!DOCTYPE", payload.upper())
        self.assertNotIn(b"html=1", payload.lower())

        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "flow.drawio"
            drawio.write_bytes(payload)
            report = validate_drawio(drawio, ir=data, confirmation=confirmation)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["errors"], [])

    def test_semantic_mutation_invalidates_confirmation_but_visual_change_does_not(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")

        visual = copy.deepcopy(data)
        visual["direction"] = "TB"
        self.assertEqual(semantic_sha256(visual), semantic_sha256(data))
        self.assertEqual(verify_confirmation(visual, confirmation), [])

        semantic = copy.deepcopy(data)
        semantic["nodes"][1]["label"] = "修改后的提交"
        mismatches = verify_confirmation(semantic, confirmation)
        self.assertTrue(any(item["code"] == "hash_mismatch" for item in mismatches))
        with self.assertRaises(ValueError):
            build_drawio_xml(semantic, confirmation)

    def test_unicode_normalization_does_not_change_semantic_hash(self) -> None:
        data = branch_ir()
        data["nodes"][1]["label"] = "Café"
        nfc_hash = semantic_sha256(data)
        data["nodes"][1]["label"] = unicodedata.normalize("NFD", "Café")
        self.assertEqual(semantic_sha256(data), nfc_hash)

    def test_confirmation_types_and_timestamp_are_strict(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        for bad_revision in (True, 3.0, "3"):
            mutated = copy.deepcopy(confirmation)
            mutated["revision"] = bad_revision
            with self.subTest(revision=bad_revision):
                self.assertTrue(verify_confirmation(data, mutated))
        for bad_time in ("2024-01-01Z", "2024-01-01 00:00:00Z", True):
            mutated = copy.deepcopy(confirmation)
            mutated["confirmed_at"] = bad_time
            with self.subTest(confirmed_at=bad_time):
                self.assertTrue(verify_confirmation(data, mutated))

    def test_blocking_question_and_ambiguous_confirmation_are_rejected(self) -> None:
        data = branch_ir()
        data["open_questions"] = [
            {
                "id": "Q1",
                "question": "驳回后去哪里？",
                "blocking": True,
                "affected_ids": ["N4"],
                "source_refs": ["SRC1:p2"],
            }
        ]
        with self.assertRaises(ValueError):
            make_confirmation(data, "确认 v3 逻辑无误")

        data["open_questions"] = []
        for ambiguous in ("确认", "好的", "确认 v2 逻辑无误", "确认 v3 逻辑无误，请改颜色"):
            with self.subTest(ambiguous=ambiguous), self.assertRaises(ValueError):
                make_confirmation(data, ambiguous)

    def test_invalid_edge_and_unknown_field_are_rejected(self) -> None:
        data = branch_ir()
        data["edges"][0]["to"] = "MISSING"
        data["nodes"][0]["unexpected"] = True
        errors, _warnings = validate_ir(data, confirm_ready=True)
        codes = {item["code"] for item in errors}
        self.assertIn("dangling_edge", codes)
        self.assertIn("unknown_field", codes)

    def test_all_invalid_xml_characters_are_rejected(self) -> None:
        for bad_character in ("\x00", "\x7f", "\ufffe", "\ud800"):
            data = branch_ir()
            data["nodes"][0]["label"] += bad_character
            errors, _warnings = validate_ir(data, confirm_ready=True)
            with self.subTest(codepoint=hex(ord(bad_character))):
                self.assertTrue(any(item["code"] == "control_character" for item in errors))

    def test_cli_requires_explicit_confirmed_flag_and_leaves_no_output(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        with tempfile.TemporaryDirectory() as directory:
            ir_path = Path(directory) / "ir.json"
            confirmation_path = Path(directory) / "confirmation.json"
            output_path = Path(directory) / "should-not-exist.drawio"
            ir_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            confirmation_path.write_text(json.dumps(confirmation), encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(SCRIPTS / "build_drawio.py"),
                    "--ir",
                    str(ir_path),
                    "--confirmation",
                    str(confirmation_path),
                    "--output",
                    str(output_path),
                ],
                capture_output=True,
                text=True,
                check=False,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(output_path.exists())

    def test_self_loop_is_preserved_with_a_control_point(self) -> None:
        data = branch_ir()
        data["revision"] = 4
        data["edges"].insert(
            -1,
            {"id": "E8", "from": "N4", "to": "N4", "label": "重试", "source_refs": ["SRC1:p2"], "confidence": "high"},
        )
        confirmation = make_confirmation(data, "确认 v4 逻辑无误")
        root = ET.fromstring(build_drawio_xml(data, confirmation))
        loop = root.find(f"./diagram/mxGraphModel/root/mxCell[@id='{edge_cell_id('E8')}']")
        self.assertIsNotNone(loop)
        self.assertEqual(loop.get("source"), node_cell_id("N4"))
        self.assertEqual(loop.get("target"), node_cell_id("N4"))
        self.assertIsNotNone(loop.find("./mxGeometry/Array/mxPoint"))

    def test_first_rank_self_loop_without_lanes_validates(self) -> None:
        data = {
            "schema_version": "1.0",
            "revision": 1,
            "title": "单节点循环",
            "scope": "重试直到完成",
            "direction": "LR",
            "sources": [source()],
            "lanes": [],
            "nodes": [
                {
                    "id": "N1",
                    "kind": "process",
                    "label": "重试",
                    "source_refs": ["SRC1:p1"],
                    "confidence": "high",
                }
            ],
            "edges": [
                {
                    "id": "E1",
                    "from": "N1",
                    "to": "N1",
                    "label": "未完成",
                    "source_refs": ["SRC1:p1"],
                    "confidence": "high",
                }
            ],
            "assumptions": [],
            "open_questions": [],
        }
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "self-loop.drawio"
            drawio.write_bytes(build_drawio_xml(data, confirmation))
            report = validate_drawio(drawio, ir=data, confirmation=confirmation)
        self.assertTrue(report["valid"], report)

    def test_generated_xml_tampering_is_detected(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        root = ET.fromstring(build_drawio_xml(data, confirmation))
        graph_root = root.find("./diagram/mxGraphModel/root")
        extra = ET.SubElement(
            graph_root,
            "mxCell",
            {
                "id": "node_extra",
                "value": "未确认节点",
                "style": "rounded=1;whiteSpace=wrap;html=0;",
                "vertex": "1",
                "parent": "1",
            },
        )
        ET.SubElement(extra, "mxGeometry", {"x": "0", "y": "0", "width": "100", "height": "50", "as": "geometry"})
        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "tampered.drawio"
            drawio.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
            report = validate_drawio(drawio, ir=data, confirmation=confirmation)
        self.assertFalse(report["valid"])
        self.assertTrue(any(item["code"] == "extra_business_cell" for item in report["errors"]))

    def test_xml_attribute_and_style_injection_is_detected(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        root = ET.fromstring(build_drawio_xml(data, confirmation))
        node = root.find(f"./diagram/mxGraphModel/root/mxCell[@id='{node_cell_id('N2')}']")
        node.set("link", "https://example.invalid")
        node.set("style", node.get("style") + "opacity=50;")
        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "injected.drawio"
            drawio.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
            report = validate_drawio(drawio, ir=data, confirmation=confirmation)
        codes = {item["code"] for item in report["errors"]}
        self.assertIn("unexpected_attribute", codes)
        self.assertIn("style_not_allowlisted", codes)

    def test_edge_cannot_be_retyped_as_vertex(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        root = ET.fromstring(build_drawio_xml(data, confirmation))
        edge = root.find(f"./diagram/mxGraphModel/root/mxCell[@id='{edge_cell_id('E1')}']")
        edge.attrib.pop("edge")
        edge.set("vertex", "1")
        edge.set("style", root.find(f"./diagram/mxGraphModel/root/mxCell[@id='{node_cell_id('N2')}']").get("style"))
        geometry = edge.find("mxGeometry")
        geometry.attrib = {"as": "geometry", "x": "10", "y": "10", "width": "100", "height": "50"}
        report = self._validate_mutated_xml(data, confirmation, root)
        self.assertFalse(report["valid"])
        self.assertTrue(any(item["code"] in {"edge_type_mismatch", "edge_mismatch"} for item in report["errors"]))

    def test_structural_cells_and_off_path_cells_cannot_hide_content(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        structural_root = ET.fromstring(build_drawio_xml(data, confirmation))
        layer = structural_root.find("./diagram/mxGraphModel/root/mxCell[@id='1']")
        layer.set("style", "shape=image;html=1;image=https://example.invalid/x.png;")
        layer.set("vertex", "1")
        ET.SubElement(layer, "mxGeometry", {"as": "geometry", "x": "1", "y": "1", "width": "1", "height": "1"})
        structural_report = self._validate_mutated_xml(data, confirmation, structural_root)
        self.assertFalse(structural_report["valid"])
        self.assertTrue(any(item["code"] == "invalid_layer_cell" for item in structural_report["errors"]))

        off_path_root = ET.fromstring(build_drawio_xml(data, confirmation))
        diagram = off_path_root.find("./diagram")
        ET.SubElement(diagram, "mxCell", {"id": "node_hidden"})
        off_path_report = self._validate_mutated_xml(data, confirmation, off_path_root)
        self.assertFalse(off_path_report["valid"])
        self.assertTrue(any(item["code"] == "model_count" for item in off_path_report["errors"]))

    def test_utf16_doctype_is_rejected(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        text = build_drawio_xml(data, confirmation).decode("utf-8")
        text = text.replace("encoding='utf-8'", "encoding='utf-16'")
        text = text.replace("?>", "?><!DOCTYPE mxfile [<!ENTITY x 'x'>]>", 1)
        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "utf16.drawio"
            drawio.write_bytes(text.encode("utf-16"))
            with self.assertRaises(ValueError):
                validate_drawio(drawio, ir=data, confirmation=confirmation)

    def test_duplicate_geometry_and_nonfinite_control_point_are_rejected(self) -> None:
        data = branch_ir()
        data["revision"] = 4
        data["edges"].insert(
            -1,
            {"id": "E8", "from": "N4", "to": "N4", "label": "重试", "source_refs": ["SRC1:p2"], "confidence": "high"},
        )
        confirmation = make_confirmation(data, "确认 v4 逻辑无误")
        root = ET.fromstring(build_drawio_xml(data, confirmation))
        node = root.find(f"./diagram/mxGraphModel/root/mxCell[@id='{node_cell_id('N2')}']")
        ET.SubElement(node, "mxGeometry", {"as": "geometry", "x": "0", "y": "0", "width": "1", "height": "1"})
        point = root.find(f"./diagram/mxGraphModel/root/mxCell[@id='{edge_cell_id('E8')}']/mxGeometry/Array/mxPoint")
        point.set("x", "NaN")
        report = self._validate_mutated_xml(data, confirmation, root)
        codes = {item["code"] for item in report["errors"]}
        self.assertFalse(report["valid"])
        self.assertIn("geometry_count", codes)
        self.assertIn("invalid_geometry", codes)

    def test_malformed_xml_returns_stable_cli_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "empty.drawio"
            drawio.write_text("<?xml version='1.0' encoding='utf-8'?><mxfile host='app.diagrams.net' compressed='false' pages='1'/>", encoding="utf-8")
            report = validate_drawio(drawio)
            self.assertFalse(report["valid"])
            self.assertEqual(report["cell_count"], 0)
            result = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / "validate_drawio.py"), str(drawio)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_structured_presentation_is_bound_to_confirmed_ir_and_validates(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)
        payload = build_drawio_xml(data, confirmation, presentation=presentation)
        root = ET.fromstring(payload)
        node = root.find(f"./diagram/mxGraphModel/root/mxCell[@id='{node_cell_id('N2')}']")
        visual = root.find(
            "./diagram/mxGraphModel/root/"
            f"mxCell[@id='{visual_cell_id('label_N2_G_N2_HEADING_title')}']"
        )
        self.assertEqual(node.get("value"), "")
        self.assertEqual(visual.get("value"), data["nodes"][1]["content_groups"][0]["title"])
        self.assertEqual(visual.get("connectable"), "0")

        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "structured.drawio"
            drawio.write_bytes(payload)
            report = validate_drawio(
                drawio,
                ir=data,
                confirmation=confirmation,
                presentation=presentation,
            )
        self.assertTrue(report["valid"], report)
        self.assertEqual(
            report["visual_count"],
            sum(
                len(presentation_group_fields(group))
                for node in data["nodes"]
                for group in node["content_groups"]
            ),
        )

    def test_structured_presentation_tampering_and_hash_mismatch_are_rejected(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)
        payload = build_drawio_xml(data, confirmation, presentation=presentation)
        root = ET.fromstring(payload)
        visual = root.find(
            "./diagram/mxGraphModel/root/"
            f"mxCell[@id='{visual_cell_id('label_N2_G_N2_HEADING_title')}']"
        )
        visual.set("value", "被篡改的展示文本")
        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "tampered-structured.drawio"
            drawio.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
            report = validate_drawio(
                drawio,
                ir=data,
                confirmation=confirmation,
                presentation=presentation,
            )
        self.assertFalse(report["valid"])
        self.assertTrue(any(item["code"] == "visual_mismatch" for item in report["errors"]))

        mismatched = copy.deepcopy(presentation)
        mismatched["semantic_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            build_drawio_xml(data, confirmation, presentation=mismatched)

    def test_presentation_rejects_free_text_instead_of_a_content_group_reference(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)

        extra_value = copy.deepcopy(presentation)
        extra_value["visuals"][0]["value"] = "未确认的自由文案"
        with self.assertRaisesRegex(ValueError, "visual fields"):
            build_drawio_xml(data, confirmation, presentation=extra_value)

        free_text_field = copy.deepcopy(presentation)
        free_text_field["visuals"][0]["field"] = "未确认的自由文案"
        with self.assertRaisesRegex(
            ValueError,
            "field must be null, title, subtitle, or text",
        ):
            build_drawio_xml(data, confirmation, presentation=free_text_field)

    def test_presentation_rejects_array_field_with_value_error(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)
        presentation["visuals"][0]["field"] = ["title"]

        with self.assertRaisesRegex(ValueError, "field must be null, title, subtitle, or text"):
            build_drawio_xml(data, confirmation, presentation=presentation)

    def test_presentation_content_group_fields_must_each_be_rendered_exactly_once(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)

        duplicate = copy.deepcopy(presentation)
        duplicate_visual = copy.deepcopy(
            next(
                item
                for item in duplicate["visuals"]
                if item["id"] == "label_N2_G_N2_HEADING_title"
            )
        )
        duplicate_visual["id"] += "_duplicate"
        duplicate["visuals"].append(duplicate_visual)
        with self.assertRaisesRegex(ValueError, "exactly once"):
            build_drawio_xml(data, confirmation, presentation=duplicate)

        missing = copy.deepcopy(presentation)
        missing["visuals"] = [
            item
            for item in missing["visuals"]
            if item["id"] != "label_N2_G_N2_PILL_1_text"
        ]
        with self.assertRaisesRegex(ValueError, "content-group field exactly once"):
            build_drawio_xml(data, confirmation, presentation=missing)

    def test_presentation_rejects_overlapping_content_for_the_same_owner(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)
        first = next(
            item for item in presentation["visuals"] if item["id"] == "label_N2_G_N2_HEADING_title"
        )
        second = next(
            item for item in presentation["visuals"] if item["id"] == "label_N2_G_N2_PILL_1_text"
        )
        second["x"] = first["x"]
        second["y"] = first["y"]

        with self.assertRaisesRegex(ValueError, "content visuals overlap for N2"):
            build_drawio_xml(data, confirmation, presentation=presentation)

    def test_presentation_rejects_content_cells_below_the_minimum_size(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)

        for field, value in (("width", 39), ("height", 17)):
            with self.subTest(field=field):
                too_small = copy.deepcopy(presentation)
                too_small["visuals"][0][field] = value
                with self.assertRaisesRegex(ValueError, "too small to be readable"):
                    build_drawio_xml(data, confirmation, presentation=too_small)

    def test_numeric_character_reference_to_xml_control_character_is_rejected(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)
        payload = build_drawio_xml(data, confirmation, presentation=presentation)
        confirmed_text = data["nodes"][0]["content_groups"][0]["title"].encode("utf-8")
        tampered = payload.replace(b'value="' + confirmed_text + b'"', b'value="&#x7F;"', 1)
        self.assertNotEqual(tampered, payload)

        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "numeric-control.drawio"
            drawio.write_bytes(tampered)
            with self.assertRaisesRegex(ValueError, "forbidden decoded character"):
                validate_drawio(
                    drawio,
                    ir=data,
                    confirmation=confirmation,
                    presentation=presentation,
                )

    def test_structured_presentation_preserves_and_validates_a_self_loop(self) -> None:
        data = presentation_ir()
        data["revision"] = 4
        data["edges"].insert(
            -1,
            {
                "id": "E8",
                "from": "N4",
                "to": "N4",
                "label": "重试",
                "source_refs": ["SRC1:p2"],
                "confidence": "high",
            },
        )
        confirmation = make_confirmation(data, "确认 v4 逻辑无误")
        presentation = structured_presentation(data)
        payload = build_drawio_xml(data, confirmation, presentation=presentation)
        root = ET.fromstring(payload)
        loop = root.find(f"./diagram/mxGraphModel/root/mxCell[@id='{edge_cell_id('E8')}']")
        self.assertIsNotNone(loop)
        self.assertEqual(loop.get("source"), node_cell_id("N4"))
        self.assertEqual(loop.get("target"), node_cell_id("N4"))
        self.assertIsNotNone(loop.find("./mxGeometry/Array/mxPoint"))

        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "structured-self-loop.drawio"
            drawio.write_bytes(payload)
            report = validate_drawio(
                drawio,
                ir=data,
                confirmation=confirmation,
                presentation=presentation,
            )
        self.assertTrue(report["valid"], report)

    def test_structured_self_loop_at_maximum_page_width_still_validates(self) -> None:
        data = presentation_ir()
        data["revision"] = 4
        data["edges"].insert(
            -1,
            {
                "id": "E8",
                "from": "N4",
                "to": "N4",
                "label": "重试",
                "source_refs": ["SRC1:p2"],
                "confidence": "high",
            },
        )
        confirmation = make_confirmation(data, "确认 v4 逻辑无误")
        presentation = structured_presentation(data)
        presentation["page"]["width"] = 100_000
        node_box = next(
            item for item in presentation["node_boxes"] if item["node_id"] == "N4"
        )
        old_x = node_box["x"]
        node_box["x"] = 100_000 - node_box["width"]
        shift_x = node_box["x"] - old_x
        for visual in presentation["visuals"]:
            if visual["owner"] == "N4":
                visual["x"] += shift_x

        payload = build_drawio_xml(data, confirmation, presentation=presentation)
        root = ET.fromstring(payload)
        point = root.find(
            f"./diagram/mxGraphModel/root/mxCell[@id='{edge_cell_id('E8')}']/"
            "mxGeometry/Array/mxPoint"
        )
        self.assertLessEqual(float(point.get("x")), 100_000)

        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "structured-self-loop-max-width.drawio"
            drawio.write_bytes(payload)
            report = validate_drawio(
                drawio,
                ir=data,
                confirmation=confirmation,
                presentation=presentation,
            )
        self.assertTrue(report["valid"], report)

    def test_presentation_rejects_subtitles_swapped_between_confirmed_cards(self) -> None:
        data = card_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = card_presentation(data)
        first = next(
            item for item in presentation["visuals"] if item["id"] == "band_card_1_subtitle"
        )
        second = next(
            item for item in presentation["visuals"] if item["id"] == "band_card_2_subtitle"
        )
        first["group"], second["group"] = second["group"], first["group"]

        with self.assertRaisesRegex(ValueError, "their own confirmed card"):
            build_drawio_xml(data, confirmation, presentation=presentation)

    def test_presentation_rejects_heading_positioned_after_body_cards(self) -> None:
        data = card_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = card_presentation(data)
        for visual_id in ("band_heading_title", "band_heading_subtitle"):
            visual = next(item for item in presentation["visuals"] if item["id"] == visual_id)
            visual["y"] = 340

        with self.assertRaisesRegex(ValueError, "heading must be visibly before the body"):
            build_drawio_xml(data, confirmation, presentation=presentation)

    def test_presentation_rejects_heading_subtitle_after_body_cards(self) -> None:
        data = card_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = card_presentation(data)
        subtitle = next(
            item for item in presentation["visuals"] if item["id"] == "band_heading_subtitle"
        )
        subtitle["y"] = 340

        with self.assertRaisesRegex(ValueError, "heading must be visibly before the body"):
            build_drawio_xml(data, confirmation, presentation=presentation)

    def test_presentation_rejects_card_subtitle_above_its_title(self) -> None:
        data = card_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = card_presentation(data)
        title = next(
            item for item in presentation["visuals"] if item["id"] == "band_card_1_title"
        )
        subtitle = next(
            item for item in presentation["visuals"] if item["id"] == "band_card_1_subtitle"
        )
        title["y"] = 140
        subtitle["y"] = 105

        with self.assertRaisesRegex(ValueError, "card title must precede its subtitle"):
            build_drawio_xml(data, confirmation, presentation=presentation)

    def test_validator_rejects_card_background_after_its_text_in_xml(self) -> None:
        data = card_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = card_presentation(data)
        root = ET.fromstring(build_drawio_xml(data, confirmation, presentation=presentation))
        graph_root = root.find("./diagram/mxGraphModel/root")
        background = graph_root.find(
            f"./mxCell[@id='{visual_cell_id('band_card_1_background')}']"
        )
        title = graph_root.find(f"./mxCell[@id='{visual_cell_id('band_card_1_title')}']")
        graph_root.remove(background)
        graph_root.insert(list(graph_root).index(title) + 1, background)

        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "wrong-z-order.drawio"
            drawio.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
            report = validate_drawio(
                drawio,
                ir=data,
                confirmation=confirmation,
                presentation=presentation,
            )
        self.assertFalse(report["valid"])
        self.assertTrue(any("order" in item["code"] for item in report["errors"]), report)

    def test_context_frame_with_connected_pill_nodes_builds_and_validates(self) -> None:
        data = context_frame_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = context_frame_presentation(data)
        payload = build_drawio_xml(data, confirmation, presentation=presentation)
        root = ET.fromstring(payload)
        cells = root.findall("./diagram/mxGraphModel/root/mxCell")
        cell_ids = [cell.get("id") for cell in cells]
        self.assertEqual(
            cell_ids[:5],
            [
                "0",
                "1",
                node_cell_id("N_CONTEXT"),
                node_cell_id("N_STEP_A"),
                node_cell_id("N_STEP_B"),
            ],
        )
        step_title = root.find(
            "./diagram/mxGraphModel/root/"
            f"mxCell[@id='{visual_cell_id('step_a_title')}']"
        )
        self.assertEqual(step_title.get("value"), "创建项目")
        self.assertEqual(step_title.get("connectable"), "0")
        edge = root.find(
            "./diagram/mxGraphModel/root/"
            f"mxCell[@id='{edge_cell_id('E_STEP_A_B')}']"
        )
        self.assertEqual(edge.get("source"), node_cell_id("N_STEP_A"))
        self.assertEqual(edge.get("target"), node_cell_id("N_STEP_B"))

        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "context-frame.drawio"
            drawio.write_bytes(payload)
            report = validate_drawio(
                drawio,
                ir=data,
                confirmation=confirmation,
                presentation=presentation,
            )
        self.assertTrue(report["valid"], report)

    def test_context_frame_rejects_partial_or_non_pill_overlap(self) -> None:
        data = context_frame_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")

        partial = context_frame_presentation(data)
        step_a = next(
            item for item in partial["node_boxes"] if item["node_id"] == "N_STEP_A"
        )
        step_a["x"] = 15
        with self.assertRaisesRegex(ValueError, "may not partially overlap"):
            build_drawio_xml(data, confirmation, presentation=partial)

        wrong_kind = context_frame_presentation(data)
        step_a = next(
            item for item in wrong_kind["node_boxes"] if item["node_id"] == "N_STEP_A"
        )
        step_a["box_kind"] = "layer"
        with self.assertRaisesRegex(ValueError, "only pill_node"):
            build_drawio_xml(data, confirmation, presentation=wrong_kind)

    def test_context_frame_rejects_content_covering_a_child(self) -> None:
        data = context_frame_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = context_frame_presentation(data)
        note = next(
            item for item in presentation["visuals"] if item["id"] == "context_note"
        )
        note.update({"x": 110, "y": 190, "width": 100, "height": 24})
        with self.assertRaisesRegex(ValueError, "may not cover"):
            build_drawio_xml(data, confirmation, presentation=presentation)

    def test_context_frame_and_pill_node_enforce_ir_node_kinds_and_incidence(self) -> None:
        base = context_frame_ir()

        wrong_pill_owner = copy.deepcopy(base)
        wrong_pill_owner["nodes"][0]["kind"] = "subprocess"
        wrong_pill_presentation = context_frame_presentation(wrong_pill_owner)
        with self.assertRaisesRegex(ValueError, "pill_node may only own an IR process"):
            build_drawio_xml(
                wrong_pill_owner,
                make_confirmation(wrong_pill_owner, "确认 v1 逻辑无误"),
                presentation=wrong_pill_presentation,
            )

        incident_context = copy.deepcopy(base)
        incident_context["edges"].append(
            {
                "id": "E_CONTEXT_STEP",
                "from": "N_CONTEXT",
                "to": "N_STEP_A",
                "label": "",
                "source_refs": ["SRC1:p1"],
                "confidence": "high",
            }
        )
        incident_presentation = context_frame_presentation(incident_context)
        incident_presentation["edge_anchors"].append(
            {
                "edge_id": "E_CONTEXT_STEP",
                "exit_x": 0.5,
                "exit_y": 0.5,
                "entry_x": 0,
                "entry_y": 0.5,
            }
        )
        with self.assertRaisesRegex(ValueError, "isolated context node"):
            build_drawio_xml(
                incident_context,
                make_confirmation(incident_context, "确认 v1 逻辑无误"),
                presentation=incident_presentation,
            )

    def test_pill_node_requires_one_title_only_heading_and_step_title(self) -> None:
        data = context_frame_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")

        wrong_visual = context_frame_presentation(data)
        title = next(
            item for item in wrong_visual["visuals"] if item["id"] == "step_a_title"
        )
        title["kind"] = "title"
        with self.assertRaisesRegex(ValueError, "kind/field"):
            build_drawio_xml(data, confirmation, presentation=wrong_visual)

        extra_field_data = copy.deepcopy(data)
        extra_field_data["nodes"][0]["label"] = "创建项目（补充）"
        extra_field_data["nodes"][0]["content_groups"][0]["subtitle"] = "补充"
        extra_field_presentation = context_frame_presentation(extra_field_data)
        with self.assertRaisesRegex(ValueError, "one title-only heading"):
            build_drawio_xml(
                extra_field_data,
                make_confirmation(extra_field_data, "确认 v1 逻辑无误"),
                presentation=extra_field_presentation,
            )

    def test_context_frame_keeps_confirmed_heading_order(self) -> None:
        data = context_frame_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = context_frame_presentation(data)
        subtitle = next(
            item for item in presentation["visuals"] if item["id"] == "context_subtitle"
        )
        subtitle["y"] = 40
        with self.assertRaisesRegex(ValueError, "title must precede its subtitle"):
            build_drawio_xml(data, confirmation, presentation=presentation)

    def test_validator_rejects_context_frame_after_foreground_nodes(self) -> None:
        data = context_frame_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = context_frame_presentation(data)
        root = ET.fromstring(build_drawio_xml(data, confirmation, presentation=presentation))
        graph_root = root.find("./diagram/mxGraphModel/root")
        context = graph_root.find(f"./mxCell[@id='{node_cell_id('N_CONTEXT')}']")
        step_b = graph_root.find(f"./mxCell[@id='{node_cell_id('N_STEP_B')}']")
        graph_root.remove(context)
        graph_root.insert(list(graph_root).index(step_b) + 1, context)

        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "wrong-context-order.drawio"
            drawio.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
            report = validate_drawio(
                drawio,
                ir=data,
                confirmation=confirmation,
                presentation=presentation,
            )
        self.assertFalse(report["valid"])
        self.assertTrue(
            any(item["code"] == "cell_order_mismatch" for item in report["errors"]),
            report,
        )

    def test_context_frame_layout_changes_do_not_change_confirmation_hash(self) -> None:
        data = context_frame_ir()
        confirmation = make_confirmation(data, "确认 v1 逻辑无误")
        presentation = context_frame_presentation(data)
        before = semantic_sha256(data)
        presentation["node_boxes"][0]["y"] += 1
        presentation["visuals"][3]["y"] += 1
        self.assertEqual(semantic_sha256(data), before)
        self.assertEqual(verify_confirmation(data, confirmation), [])

    def test_every_edge_uses_an_import_stable_fixed_route(self) -> None:
        data = branch_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        root = ET.fromstring(build_drawio_xml(data, confirmation))
        for edge in data["edges"]:
            cell = root.find(
                f"./diagram/mxGraphModel/root/mxCell[@id='{edge_cell_id(edge['id'])}']"
            )
            self.assertIn("noEdgeStyle=1;", cell.get("style"))
            self.assertNotIn("edgeStyle=orthogonalEdgeStyle", cell.get("style"))
            points = cell.findall("./mxGeometry/Array[@as='points']/mxPoint")
            self.assertGreaterEqual(len(points), 2, edge["id"])
            for left, right in zip(points, points[1:]):
                self.assertTrue(
                    left.get("x") == right.get("x") or left.get("y") == right.get("y"),
                    (edge["id"], left.attrib, right.attrib),
                )

    def test_structured_edges_are_fixed_and_waypoint_tampering_is_rejected(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)
        root = ET.fromstring(
            build_drawio_xml(data, confirmation, presentation=presentation)
        )
        edge = root.find(
            f"./diagram/mxGraphModel/root/mxCell[@id='{edge_cell_id('E1')}']"
        )
        points = edge.findall("./mxGeometry/Array[@as='points']/mxPoint")
        self.assertGreaterEqual(len(points), 2)
        points[0].set("x", str(float(points[0].get("x")) + 17))
        with tempfile.TemporaryDirectory() as directory:
            drawio = Path(directory) / "tampered-route.drawio"
            drawio.write_bytes(
                ET.tostring(root, encoding="utf-8", xml_declaration=True)
            )
            report = validate_drawio(
                drawio,
                ir=data,
                confirmation=confirmation,
                presentation=presentation,
            )
        self.assertFalse(report["valid"])
        self.assertTrue(
            any(item["code"] == "edge_route_mismatch" for item in report["errors"]),
            report,
        )

    def test_presentation_accepts_safe_explicit_waypoints_and_rejects_diagonal_routes(self) -> None:
        data = presentation_ir()
        confirmation = make_confirmation(data, "确认 v3 逻辑无误")
        presentation = structured_presentation(data)
        presentation["edge_anchors"][0]["waypoints"] = [
            {"x": 510, "y": 110},
            {"x": 510, "y": 130},
        ]
        payload = build_drawio_xml(data, confirmation, presentation=presentation)
        root = ET.fromstring(payload)
        points = root.findall(
            f"./diagram/mxGraphModel/root/mxCell[@id='{edge_cell_id('E1')}']"
            "/mxGeometry/Array[@as='points']/mxPoint"
        )
        self.assertEqual(
            [(float(item.get("x")), float(item.get("y"))) for item in points],
            [(510.0, 110.0), (510.0, 130.0)],
        )

        diagonal = copy.deepcopy(presentation)
        diagonal["edge_anchors"][0]["waypoints"] = [
            {"x": 510, "y": 110},
            {"x": 520, "y": 120},
        ]
        with self.assertRaisesRegex(ValueError, "orthogonal"):
            build_drawio_xml(data, confirmation, presentation=diagonal)

    def test_random_graph_invariants(self) -> None:
        rng = random.Random(20260813)
        for case in range(100):
            count = rng.randint(1, 30)
            data = {
                "schema_version": "1.0",
                "revision": 1,
                "title": f"随机流程 {case}",
                "scope": "性质测试",
                "direction": rng.choice(["LR", "TB"]),
                "sources": [source()],
                "lanes": [],
                "nodes": [],
                "edges": [],
                "assumptions": [],
                "open_questions": [],
            }
            for index in range(count):
                kind = "process"
                if index == 0:
                    kind = "start"
                elif index == count - 1 and count > 1:
                    kind = "end"
                data["nodes"].append(
                    {
                        "id": f"N{index + 1}",
                        "kind": kind,
                        "label": f"节点 {index + 1} & <值>",
                        "source_refs": ["SRC1:p1"],
                        "confidence": "high",
                    }
                )
            edge_pairs = [(index, index + 1) for index in range(max(0, count - 1))]
            extra_count = rng.randint(0, min(20, count * 2))
            edge_pairs.extend((rng.randrange(count), rng.randrange(count)) for _ in range(extra_count))
            for index, (left, right) in enumerate(edge_pairs):
                data["edges"].append(
                    {
                        "id": f"E{index + 1}",
                        "from": f"N{left + 1}",
                        "to": f"N{right + 1}",
                        "label": "回路" if left >= right else "",
                        "source_refs": ["SRC1:p1"],
                        "confidence": "high",
                    }
                )
            confirmation = make_confirmation(data, "确认 v1 逻辑无误")
            payload = build_drawio_xml(data, confirmation)
            root = ET.fromstring(payload)
            cells = root.findall("./diagram/mxGraphModel/root/mxCell")
            self.assertEqual(len(cells), 2 + count + len(edge_pairs))
            self.assertEqual(len({cell.get("id") for cell in cells}), len(cells))
            with tempfile.TemporaryDirectory() as directory:
                drawio = Path(directory) / f"random-{case}.drawio"
                drawio.write_bytes(payload)
                report = validate_drawio(drawio, ir=data, confirmation=confirmation)
            self.assertTrue(report["valid"], report)


if __name__ == "__main__":
    unittest.main()
