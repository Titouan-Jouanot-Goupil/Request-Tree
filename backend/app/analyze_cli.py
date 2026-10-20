"""Command-line analysis, for tests and quick checks without the web UI.

    python -m app.analyze_cli capture.har --target-match /api/orders
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import har
from .graph import DependencyGraph, build_view


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="analyze_cli")
    parser.add_argument("harfile")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--target", type=int, help="entry index to explain")
    group.add_argument("--target-match", help="substring of the target's URL (last match wins)")
    parser.add_argument("--json", action="store_true", help="dump the full graph payload")
    args = parser.parse_args(argv)

    raw = open(args.harfile, "rb").read()
    entries, meta = har.parse(raw)
    raw_entries = json.loads(raw.decode("utf-8-sig", "replace"))["log"]["entries"]

    started = time.time()
    graph = DependencyGraph(entries, raw_entries)
    elapsed = time.time() - started

    if args.target is not None:
        target = args.target
    else:
        matches = [i for i, e in enumerate(entries) if args.target_match in e.url]
        if not matches:
            print(f"no entry matching {args.target_match!r}", file=sys.stderr)
            return 1
        target = matches[-1]

    view = build_view(graph, target)
    if args.json:
        json.dump(view, sys.stdout, indent=2)
        return 0

    stats = view["stats"]
    print(f"{args.harfile}: {len(entries)} entries from {meta.get('creator')} "
          f"(analysed in {elapsed:.2f}s)")
    print(f"target #{target}  {entries[target].method} {entries[target].url}")
    print(f"ancestors={stats['ancestors']}  required={stats['required']}  "
          f"spine={stats['spineLength']}  root={view['rootLabel']}\n")
    for step in view["steps"]:
        print(f"  #{step['id']:<4} {step['method']:<5} {step['status']:<3} "
              f"{step['url'][:88]}  [{step['role']}]")
        for reason in step["reasons"]:
            print(f"        └─({reason['kind']}) {reason['why'][:80]}")
    off_spine = sorted(set(view["requiredSet"]) - set(view["spine"]))
    if off_spine:
        print(f"\n  also mandatory (off-spine): {off_spine}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
