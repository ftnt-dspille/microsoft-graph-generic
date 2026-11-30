#!/usr/bin/env python3
"""Write the user inputs the live harness needs into scratch/seed.json.

The live.yaml placeholders ${seed:test_user_upn}, ${seed:missing_user_upn} and ${seed:test_user_name_prefix}
resolve from that file. The values are tenant user names, so they come from a local JSON file that is never
tracked (the same file tools/capture_graph_generic.py reads): LIVE_PARAMS, default
~/PycharmProjects/Miscellaneous/fortisoar/scratch/live-params/microsoft-graph-generic-v2.json.

Each run also writes scratch_user_upn: a new, unique UPN in the test user's domain, used by the scratch user
that the enrichment branch creates and deletes. Nothing is created in the tenant or on the box by this script.

    make seed                      # or: python3 tools/seed_graph_generic.py [--params PATH]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SEED = REPO / "scratch" / "seed.json"
DEFAULT_PARAMS = (
    Path.home()
    / "PycharmProjects"
    / "Miscellaneous"
    / "fortisoar"
    / "scratch"
    / "live-params"
    / "microsoft-graph-generic-v2.json"
)
KEYS = ("test_user_upn", "missing_user_upn", "test_user_name_prefix")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--params", default=os.environ.get("LIVE_PARAMS", str(DEFAULT_PARAMS)))
    args = ap.parse_args(argv)
    path = Path(args.params).expanduser()
    if not path.is_file():
        print(f"seed: no params file at {path} (set LIVE_PARAMS or pass --params)", file=sys.stderr)
        return 1
    values = json.loads(path.read_text(encoding="utf-8"))
    missing = [k for k in KEYS if not values.get(k)]
    if missing:
        print("seed: the params file has no value for: " + ", ".join(missing), file=sys.stderr)
        return 1
    SEED.parent.mkdir(parents=True, exist_ok=True)
    seed = json.loads(SEED.read_text(encoding="utf-8")) if SEED.is_file() else {}
    seed.update({k: values[k] for k in KEYS})
    domain = values["test_user_upn"].split("@")[-1]
    seed["scratch_user_upn"] = f"soc-scratch-nomgr-{uuid.uuid4().hex[:10]}@{domain}"
    SEED.write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
    print(f"seed: wrote {len(KEYS)} keys and scratch_user_upn to {SEED}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
