# SPDX-License-Identifier: GPL-3.0-or-later
"""``python -m beatwash.catalog --check``: check fixture profiles for mistakes."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="beatwash.catalog", description="Fixture catalog tools.")
    ap.add_argument("--check", action="store_true",
                    help="check Beatwash's own profiles (fails on any problem) and summarise the imported library")
    ap.add_argument("--all", action="store_true", help="with --check, list every imported fixture with a problem")
    args = ap.parse_args(argv)
    if not args.check:
        ap.print_help()
        return 0
    from .check import check_library, own_profiles, problems
    bad = 0
    print("Beatwash's own profiles:")
    for key, path in own_profiles():
        errs = problems(key, json.loads(path.read_text(encoding="utf-8")))
        print(f"  {'FAIL' if errs else 'ok  '} {key}")
        for e in errs:
            print(f"         {e}")
        bad += bool(errs)
    lib = check_library()
    print(f"\nImported library (Open Fixture Library and QLC+): {len(lib)} fixtures with a problem")
    if args.all:
        for cid, errs in lib:
            print(f"  {cid}")
            for e in errs:
                print(f"         {e}")
    else:
        kinds = Counter(_kind(e) for _, errs in lib for e in errs)
        for what, n in kinds.most_common():
            print(f"  {n:5d}  {what}")
        print("  (--all lists them)")
    return 1 if bad else 0


def _kind(err: str) -> str:
    for words, what in (("won't fit", "too many channels"), ("name says", "channel count differs from the mode name"),
                        ("are both", "two channels doing one job"), ("fine channel", "fine channel without its coarse one"),
                        ("overlapping DMX", "overlapping DMX ranges"), ("but no", "colour mix missing a colour"),
                        ("modes are called", "duplicate mode names"), ("can't be aimed", "mover without pan/tilt range"),
                        ("has no channels", "empty mode"), ("aren't defined", "undefined channels"),
                        ("doesn't load", "doesn't load")):
        if words in err:
            return what
    return "other"


if __name__ == "__main__":
    sys.exit(main())
