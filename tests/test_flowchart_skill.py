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

from build_drawio import build_drawio_xml, edge_cell_id, node_cell_id  # noqa: E402
from flow_ir import make_confirmation, semantic_sha256, validate_ir, verify_confirmation  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
