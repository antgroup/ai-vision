"""Run the host drill in a private directory with simulated aiv and Docker."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


DRILL = Path(__file__).resolve().parents[1] / "scripts" / "docker_upgrade_drill.sh"
CLI = """#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path

if sys.argv[1] == "--version":
    print("aiv 0.8.1")
    sys.exit(0)
mode = os.environ["SCENARIO"]
state = Path("stack/state/upgrade-state.json")
target = Path(sys.argv[sys.argv.index("--cli-target") + 1])
dry = "--dry-run" in sys.argv
starts = {s: "new-start" for s in ("data-backend", "ingest-gateway", "frontend", "backend", "diagnosis")}
report = dict(dryRun=dry, changed=not dry, targetVersion="0.8.1", currentVersion="0.8.1",
              databaseImageId="db", databaseVolumes=["data"], services=dict(starts),
              serviceStartedAt=starts)
if dry:
    if not state.exists():
        report["currentVersion"] = "0.7.1"
        report["serviceStartedAt"] = dict.fromkeys(starts, "old-start")
    elif mode == "restart":
        starts["frontend"] = "restarted"
else:
    with open("calls", "a") as log:
        print("retry" if state.exists() else "upgrade", file=log)
    if not state.exists():
        if mode == "preflight":
            sys.exit("preflight error")
        if mode == "no-fault":
            sys.exit(0)
        if not target.is_dir():
            sys.exit("missing fault injection")
        report["stage"] = "applying" if mode == "wrong-stage" else "cli_replace"
        if mode == "missing-service":
            del starts["diagnosis"]
        state.write_text(json.dumps(report))
        sys.exit(f"aiv: replace permanent host CLI at {target} (services were NOT restarted): failure")
    if mode != "recast":
        report["resumedStage"] = "cli_replace"
    if mode != "wrong-binary":
        shutil.copy(__file__, target)
    state.write_text(json.dumps({"stage": "completed"}))
print(json.dumps(report))
"""


@unittest.skipUnless(shutil.which("jq"), "the host drill requires jq")
class DockerUpgradeDrillTest(unittest.TestCase):
    def run_drill(self, scenario, expected_calls):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "stack/state").mkdir(parents=True)
            (root / "bundle").mkdir()
            (root / "bin").mkdir(mode=0o750)
            target = root / "bin/aiv"
            for path, content in (
                (root / "docker", "#!/bin/sh\nexit 0\n"),
                (root / "uname", "#!/bin/sh\necho Linux\n"),
                (root / "bundle/aiv", CLI),
                (target, "#!/bin/sh\necho old\n"),
            ):
                path.write_text(content)
                path.chmod(0o700)
            original_mode = target.parent.stat().st_mode
            result = subprocess.run(
                ["bash", str(DRILL), str(root / "bundle"), str(target), "stack", tmp],
                cwd=root, text=True, capture_output=True, timeout=15,
                env={**os.environ, "SCENARIO": scenario, "PATH": tmp + os.pathsep + os.environ["PATH"]},
            )
            self.assertEqual((root / "calls").read_text().splitlines(), expected_calls, result.stderr)
            self.assertEqual(target.parent.stat().st_mode, original_mode)
            self.assertEqual(result.returncode == 0, scenario == "success", result.stderr)

    def test_rejects_unexpected_first_outcome_without_retry(self):
        for scenario in ("preflight", "no-fault", "wrong-stage", "missing-service"):
            with self.subTest(scenario=scenario):
                self.run_drill(scenario, ["upgrade"])

    def test_requires_cli_only_retry_and_live_readback(self):
        for scenario in ("recast", "wrong-binary", "restart", "success"):
            with self.subTest(scenario=scenario):
                self.run_drill(scenario, ["upgrade", "retry"])
