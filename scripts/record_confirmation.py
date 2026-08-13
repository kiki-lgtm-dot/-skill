#!/usr/bin/env python3
"""Create a cryptographically bound confirmation record for the current flow IR."""

from __future__ import annotations

import argparse
import sys

from flow_ir import atomic_write_json, load_json, make_confirmation


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ir", required=True, help="Path to flow IR JSON")
    parser.add_argument("--confirmation-text", required=True, help="Exact user confirmation")
    parser.add_argument("--output", required=True, help="Output confirmation JSON path")
    parser.add_argument("--overwrite", action="store_true", help="Replace an existing confirmation file")
    args = parser.parse_args()

    try:
        data = load_json(args.ir)
        confirmation = make_confirmation(data, args.confirmation_text)
        atomic_write_json(args.output, confirmation, overwrite=args.overwrite)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"CONFIRMED: v{confirmation['revision']} semantic_sha256="
        f"{confirmation['semantic_sha256']} -> {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
