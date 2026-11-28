"""Coverage gate: every operation in info.json needs its input and output models, a mock that
validates against the output model (live capture, or synthetic and listed in fixtures/registry.py),
an error mock, and at least one offline test that calls it.

Status-class error mocks (401, 403, 404, 429) are required once for the connector, so the
auth, permission, missing-object and throttling paths are all covered by data, not guesses.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from fixtures.registry import SYNTHETIC_OPS, SYNTHETIC_STATUS  # noqa: E402
from typed import OPERATION_MODELS  # noqa: E402

INFO = json.loads((REPO / "info.json").read_text())
OPS = [o["operation"] for o in INFO["operations"]]
LIVE = REPO / "fixtures" / "live"
SYNTH = REPO / "fixtures" / "synthetic"
REQUIRED_STATUS = ("400", "401", "403", "404", "429")


def _test_text() -> str:
    return "\n".join(p.read_text() for p in (REPO / "tests").glob("test_*.py")
                     if p.name != "test_operation_coverage.py")


def _mock_path(op: str) -> Path | None:
    if op in SYNTHETIC_OPS:
        return SYNTH / (op + ".json")
    return LIVE / (op + ".json")


def test_every_operation_has_input_and_output_models():
    missing = [op for op in OPS if op not in OPERATION_MODELS]
    assert not missing, "no input/output model pair for: " + ", ".join(missing)


def test_input_models_match_the_declared_parameters():
    problems = []
    for op in INFO["operations"]:
        name = op["operation"]
        declared = {p["name"] for p in op.get("parameters", [])}
        model_in, _ = OPERATION_MODELS[name]
        fields = set(model_in.model_fields)
        if declared != fields:
            problems.append("%s: info.json %s vs model %s" % (name, sorted(declared), sorted(fields)))
    assert not problems, "\n".join(problems)


def test_every_operation_has_a_mock_that_validates():
    problems = []
    for op in OPS:
        path = _mock_path(op)
        if not path.exists():
            problems.append(op + ": no mock at " + str(path.relative_to(REPO)))
            continue
        data = json.loads(path.read_text())  # success mocks are the raw payload, returned verbatim
        try:
            OPERATION_MODELS[op][1].model_validate(data)
        except Exception as error:
            problems.append("%s: mock does not validate (%s)" % (op, str(error).splitlines()[0][:120]))
    assert not problems, "\n".join(problems)


def test_every_operation_has_an_error_mock():
    problems = []
    for op in OPS:
        path = LIVE / "errors" / (op + ".json")
        if not path.exists():
            problems.append(op + ": no fixtures/live/errors/%s.json" % op)
            continue
        data = json.loads(path.read_text())
        if not isinstance(data.get("error"), str) or not data["error"]:
            problems.append(op + ": error mock has no error text")
        if data.get("source") not in ("live", "synthetic"):
            problems.append(op + ": error mock must say source live or synthetic")
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("code", REQUIRED_STATUS)
def test_status_class_error_mocks_exist(code):
    live = LIVE / "status" / (code + ".json")
    synth = SYNTH / "status" / (code + ".json")
    assert live.exists() or synth.exists(), "no status mock for HTTP %s" % code
    if code in SYNTHETIC_STATUS:
        assert synth.exists() and not live.exists(), "HTTP %s is synthetic: keep it in fixtures/synthetic" % code
    else:
        assert live.exists(), "HTTP %s was captured live: the live capture belongs in fixtures/live/status" % code


def test_synthetic_entries_are_explained():
    assert all(reason.strip() for reason in list(SYNTHETIC_OPS.values()) + list(SYNTHETIC_STATUS.values()))
    assert set(SYNTHETIC_OPS) <= set(OPS)


def test_every_operation_is_called_by_an_offline_test():
    text = _test_text()
    untested = [op for op in OPS
                if not re.search(r"\b%s\b" % re.escape(op), text)]
    assert not untested, "no offline test calls: " + ", ".join(untested)


def test_mocks_carry_no_tenant_identifiers():
    bad = []
    for path in list(LIVE.rglob("*.json")) + list(SYNTH.rglob("*.json")):
        text = path.read_text()
        for match in re.findall(r"[a-z0-9-]+\.onmicrosoft\.com|[a-z0-9-]+\.sharepoint\.com", text):
            if match not in ("contoso.sharepoint.com",):
                bad.append("%s: %s" % (path.name, match))
    assert not bad, "tenant host not sanitised: " + ", ".join(bad)


def test_release_notes_cover_the_declared_version():
    notes = (REPO / "release_notes.md").read_text()
    assert ("## %s" % INFO["version"]) in notes, "release_notes.md has no section for %s" % INFO["version"]
