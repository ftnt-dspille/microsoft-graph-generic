#!/usr/bin/env python3
"""Compile playbooks/playbooks.yaml to playbooks/playbooks.json (FortiSOAR import envelope).

Uses the fsrpb CLI on the reference catalog copy in .cache/ (warm it from the
lab box with: fsrpb warmup --db .cache/fsr_reference.db --label <alias>, with
PYFSR_INSTANCE set to the box alias). Validates first; refuses to write the JSON on any error.

Usage: python3 playbooks/build.py [--db PATH]
The connector steps use the default configuration, and the build pins them to info.json's version, so the
compiled JSON names no box. pyfsr must be importable (PYTHONPATH=<a pyfsr checkout>/src).
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
YAML = ROOT / "playbooks" / "playbooks.yaml"
JSON = ROOT / "playbooks" / "playbooks.json"
DEFAULT_DB = ROOT / ".cache" / "fsr_reference.db"


def fsrpb():
    exe = shutil.which("fsrpb")
    if not exe:
        sys.exit("fsrpb not on PATH (install fsr-playbook-framework into a venv and put it on PATH)")
    return exe


def pin(info):
    """This connector's steps: info.json's version and no configuration id (the compiler writes the box's)."""
    try:
        from pyfsr.connector_live import pin_own_connector, strip_box_config_ids
    except ImportError as exc:
        sys.exit("pyfsr.connector_live not importable ({0}); point PYTHONPATH at a pyfsr checkout".format(exc))
    data = json.loads(JSON.read_text())
    strip_box_config_ids(data)
    pin_own_connector(data, info["name"], info["version"])
    JSON.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def main(argv):
    db = Path(argv[argv.index("--db") + 1]) if "--db" in argv else DEFAULT_DB
    if not db.exists():
        sys.exit("catalog copy missing: {0}\nwarm it: PYFSR_INSTANCE=<alias> fsrpb warmup --db {0} --label <alias>".format(db))
    base = [fsrpb(), "--db", str(db)]
    check = subprocess.run(base + ["validate", str(YAML)], capture_output=True, text=True)
    if check.returncode != 0 or "error" in check.stdout.lower():
        sys.stderr.write(check.stdout + check.stderr)
        sys.exit("validate failed; playbooks.json not written")
    subprocess.run(base + ["compile", str(YAML), "-o", str(JSON)], check=True)
    pin(json.loads((ROOT / "info.json").read_text()))
    print("wrote", JSON)


if __name__ == "__main__":
    main(sys.argv[1:])
