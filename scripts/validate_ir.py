#!/usr/bin/env python3
"""Validate a flow IR draft or its confirmation readiness."""

from __future__ import annotations

import argparse
import json
import sys

from flow_ir import load_json, semantic_sha256, validate_ir


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ir", help="Path to flow IR JSON")
    parser.add_argument(
        "--confirmation-ready",
        action="store_true",
        help="Treat unresolved decision branches and blocking questions as errors",
    )
    parser.add_argument("--json", action="store_true", help="Print a machine-readable report")
    args = parser.parse_args()

    try:
        data = load_json(args.ir)
        errors, warnings = validate_ir(data, confirm_ready=args.confirmation_ready)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    report = {
        "valid": not errors,
        "confirmation_ready": args.confirmation_ready and not errors,
        "revision": data.get("revision"),
        "semantic_sha256": semantic_sha256(data) if not errors else None,
        "node_count": len(data.get("nodes", [])) if isinstance(data.get("nodes"), list) else None,
        "edge_count": len(data.get("edges", [])) if isinstance(data.get("edges"), list) else None,
        "errors": errors,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in errors + warnings:
            print(f"{item['level'].upper()} [{item['code']}] {item['path']}: {item['message']}")
        status = "VALID" if not errors else "INVALID"
        print(
            f"{status}: v{report['revision']}, {report['node_count']} nodes, "
            f"{report['edge_count']} edges, {len(errors)} errors, {len(warnings)} warnings"
        )
        if report["semantic_sha256"]:
            print(f"semantic_sha256={report['semantic_sha256']}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
