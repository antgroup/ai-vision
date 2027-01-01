"""Regression checks for upgrade evidence without installing Docker images."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sample_trace import DemoError
import upgrade_faults
import upgrade_smoke as smoke


class UpgradeSmokeTests(unittest.TestCase):
    def setUp(self):
        self.data = smoke.PersonalData.__new__(smoke.PersonalData)
        self.data.web, self.data.otlp = 5174, 4318
        self.data.email, self.data.password, self.data.user_id = "user@example.invalid", "password", "account"
        self.data.scope, self.data.space = "/spaces/space", "space"
        self.data.description = "Upgrade project"
        self.data.key = "original-key"
        self.data.agent = {"name": "Personal app", "agent_product": "langfuse", "agent_uuid": "agent", "status": 1,
                           "metadata": {"framework": "LlamaIndex", "owner": "Personal app"}}
        self.data.price = {"uuid": "rule", "rates": {"input": "1.5", "output": "2"}}
        self.data.demo = {**self.data.agent, "trace_id": "demo", "span_count": 1}
        self.data.task, self.data.record = {}, "diagnosis"
        self.data.traces = []
        self.rows = {
            "/spaces": {"items": [{"space_id": "space", "type": 1, "description": self.data.description}]},
            "/spaces/space/agents": [self.data.agent.copy()],
            "/spaces/space/model-pricing": {"rules": [self.data.price]},
        }
        self.traces = {"demo": {"span_id": "a" * 16}}
        self.client = self.start_patch("Platform").return_value
        self.client.origin = "http://127.0.0.1:5174"
        self.client.login.return_value = {"user_uuid": "account"}
        self.client.api.side_effect = self.api
        self.start_patch("read_diagnosis").return_value = "diagnosis"
        self.request = self.start_patch("memory_request")
        self.request.side_effect = self.ingest

    def start_patch(self, name):
        patcher = patch.object(smoke, name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def api(self, path, *, params=None):
        if path in self.rows:
            return self.rows[path]
        trace_id = path.split("/")[-2]
        if trace_id not in self.traces:
            raise DemoError("Lost a persisted Trace.")
        return {
            "traceId": trace_id, "meta": {"complete": True, "expectedSpanCount": 1},
            "spans": [{"trace_id": trace_id, **self.traces[trace_id]}],
        }

    def ingest(self, client, path, *, body, origin, headers):
        if path == "/openapi/v1/ingest-tokens":
            self.assertEqual(origin, client.origin)
            self.assertEqual(headers, {"Authorization": "Bearer original-key"})
            self.assertEqual(body, {"agent_uuid": "agent"})
            return 200, {"code": 0, "data": {"token": "token", "space_id": "space",
                                             "agent_uuid": "agent", "agent_product": "langfuse"}}
        self.assertEqual((path, origin), ("/v1/traces", "http://127.0.0.1:4318"))
        self.assertEqual(headers, {"Authorization": "Bearer token"})
        span, = body["resourceSpans"][0]["scopeSpans"][0]["spans"]
        self.traces[span["traceId"]] = {"span_id": span["spanId"], "name": span["name"], "status": span["status"]}
        return 200, {}

    def test_failed_trace_must_read_back_error_status_and_operation(self):
        trace = self.data.ingest(self.client, "upgrade.failure", 2)
        span = self.traces[trace["trace_id"]]
        for change in ({"status": {"code": 1}}, {"name": "upgrade.success"}):
            with self.subTest(change=change), patch.dict(span, change):
                with self.assertRaisesRegex(smoke.QualificationError, "operation or status"):
                    self.data.read()

    def test_crash_recreation_requires_all_three_traces(self):
        self.data.ingest(self.client, "upgrade.success")
        self.data.ingest(self.client, "upgrade.failure", 2)

        def docker(*args, **kwargs):
            if args[0] == "kill":
                self.assertEqual(args, ("kill", "--signal", "KILL", "upgraded"))
                self.assertEqual(self.data.traces[-1]["operation"], "upgrade.post-cutover")
                del self.traces[self.data.traces[-1]["trace_id"]]

        def inspect(kind, resource, field, missing_ok=False):
            if not missing_ok:
                return {".Id": "original", ".State.Running": False, ".State.Status": "exited",
                        ".State.ExitCode": 137 if resource == "upgraded" else 0,
                        ".Labels": {smoke.RELEASE: "v0.8.1"}}[field]

        for func in ("install", "fail_upgrade", "verify_telemetry", "settings_checksum"):
            self.start_patch(func)
        self.start_patch("two_free_ports").return_value = (5174, 4318)
        self.start_patch("PersonalData").return_value = self.data
        self.start_patch("verify_running").side_effect = ["original", "original", "upgraded", "recreated"]
        self.start_patch("inspect").side_effect = inspect
        self.start_patch("docker").side_effect = docker
        with self.assertRaisesRegex(DemoError, "Lost a persisted Trace"), redirect_stdout(StringIO()):
            smoke.qualify_instance(smoke.INSTALLER.parent, smoke.INSTALLER.parent,
                                   {"release_tag": "v0.8.1"}, {}, interrupt_cutover=True)

    def test_receipt_contains_migration_evidence_without_secrets(self):
        self.data.ingest(self.client, "upgrade.success")
        self.data.ingest(self.client, "upgrade.failure", 2)
        self.data.ingest(self.client)
        third = self.data.ingest(self.client, "upgrade.post-cutover")
        inventory = {name: {"tables": {"t": {"rows": 5}}, "views": []}
                     for name in ("aivision", "signoz", "agentlens")}
        report = {
            "engines": {"source": {"pylibseekdb": "1.4.0.post2", "version": "1.4.0"},
                        "target": {"pylibseekdb": "1.4.1.post3", "version": "1.4.1"}},
            "schema_match": True, "databases": {"before": inventory, "after": inventory},
            "retained_volume": "smoke-data", "retained_container": "smoke-before-upgrade",
            "active_volume": smoke.AIO["upgraded_volume"]("smoke"), "cutover_at": "2026-12-31T00:00:00Z",
            "timings_ms": dict.fromkeys(("quiesce", "copy", "export", "import", "validate",
                                         "check", "cutover", "total"), 5),
        }
        with TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), redirect_stdout(StringIO()):
            path = Path(tmp) / "aiv-smoke-migration-123.json"
            path.write_text(json.dumps(report))
            path.chmod(0o600)
            evidence = smoke.migration_evidence("smoke", self.data, third)
        with patch.object(sys, "path", [str(smoke.INSTALLER.parents[2] / "scripts/ci"), *sys.path]):
            from release_personal import UPGRADE_SOURCES, expected_upgrade_receipts

        tag, platform = "v0.8.1", "linux/amd64"
        source = UPGRADE_SOURCES[tag]
        before = {"release_tag": tag, "image_id": "sha256:" + smoke.AIO["UPGRADE_SOURCES"][tag][platform],
                  "source_sha": source["source_sha"], "installer_sha256": source["installer_sha256"]}
        after = {"release_tag": "v0.8.1-daily.20261231", "image_id": "new", "source_sha": "a" * 40,
                 "build_id": "123.2", "manifest_sha256": "b" * 64, "installer_sha256": smoke.digest_file(smoke.INSTALLER)}
        self.start_patch("ensure_native")
        self.start_patch("artifact").side_effect = [
            (dict(before, platform=platform), before), (dict(after, platform=platform), after),
        ]
        self.start_patch("qualify_instance").side_effect = [evidence, None]
        refused = subprocess.CompletedProcess([], 1, stderr="The manifest does not describe the selected release.")
        with patch.object(subprocess, "run", return_value=refused):
            receipt = smoke.qualify(smoke.INSTALLER.parent, smoke.INSTALLER.parent, "amd64")
        self.assertEqual(receipt["migration"]["traces"], [*self.data.traces[:2], third])
        self.assertEqual(receipt["migration"]["databases"]["after"], inventory)
        self.assertTrue(receipt["checks"]["crash_recreation"])
        for secret in (self.data.email, self.data.password, self.data.key, "token"):
            self.assertNotIn(secret, json.dumps(receipt))
        target = dict(after, platform=platform, helpers_sha256={smoke.INSTALLER.name: after["installer_sha256"]})
        with patch.object(smoke, "digest_file", return_value=smoke.SOURCE_SUMS[tag]):
            proof = smoke.acceptance_receipt(receipt, smoke.INSTALLER.parent)
        self.assertEqual(proof, expected_upgrade_receipts({"amd64": target})["amd64"][tag])

    def test_source_installer_must_refuse_the_target_bundle_before_docker(self):
        source = {"release_tag": "v0.8.1", "image_id": "sha256:" + smoke.AIO["UPGRADE_SOURCES"]["v0.8.1"]["linux/amd64"]}
        target = {"release_tag": smoke.AIO["UPGRADE_TARGET"], "image_id": "new",
                  "installer_sha256": smoke.digest_file(smoke.INSTALLER)}
        self.start_patch("artifact").side_effect = [(source, source), (target, target)]
        native = self.start_patch("ensure_native")
        source_dir, target_dir = Path("/source"), Path("/target")
        with patch.object(smoke, "file_at", side_effect=lambda folder, name: smoke.INSTALLER), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="{}")) as run:
            with self.assertRaisesRegex(smoke.QualificationError, "source installer accepted"):
                smoke.qualify(source_dir, target_dir, "amd64")
        self.assertEqual(run.call_args.args[0][2:], ["--resolve-cli", "--from-dir", str(target_dir)])
        native.assert_not_called()

    def test_recreation_cannot_pass_with_only_the_new_trace(self):
        self.data.ingest(self.client)
        self.data.ingest(self.data.read())
        self.data.read()
        self.assertEqual(len(self.traces), 3)
        del self.traces[self.data.traces[0]["trace_id"]]
        with self.assertRaisesRegex(DemoError, "Lost a persisted Trace"):
            self.data.read()

    def test_misdirected_credential_never_reaches_the_gateway(self):
        self.request.side_effect = None
        self.request.return_value = 200, {"code": 0, "data": {
            "token": "token", "space_id": "other", "agent_product": "langfuse", "agent_uuid": "agent",
        }}
        with self.assertRaisesRegex(smoke.QualificationError, "SpaceKey"):
            self.data.ingest(self.client)
        self.assertEqual(self.request.call_count, 1)

    def test_account_login_alone_cannot_hide_lost_configuration(self):
        self.rows["/spaces/space/model-pricing"]["rules"] = [{"uuid": "rule", "rates": {}}]
        with self.assertRaisesRegex(smoke.QualificationError, "pricing"):
            self.data.read()

    def test_agent_identity_alone_cannot_hide_reset_configuration(self):
        self.data.read()
        self.rows["/spaces/space/agents"][0]["metadata"] = {"framework": "LangChain"}
        with self.assertRaisesRegex(smoke.QualificationError, "Agent configuration"):
            self.data.read()

    def test_reuse_of_the_source_volume_fails_before_data_checks(self):
        with patch("smoke.inspect", side_effect=[
            {"Running": True, "Health": {"Status": "healthy"}}, "target-image",
            [{"Type": "volume", "Name": "smoke-data", "Destination": "/data"}],
        ]), patch("smoke.verify_image", return_value="target-image"):
            with self.assertRaisesRegex(smoke.QualificationError, "volume"):
                smoke.verify_running("smoke", {}, 5174, 4318, volume=smoke.AIO["upgraded_volume"]("smoke"))

    def test_existing_receipt_blocks_installation(self):
        with TemporaryDirectory() as tmp, patch.object(smoke, "qualify") as qualify:
            path = Path(tmp) / "result.json"
            path.write_text("prior run")
            with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                smoke.main(["--source-dir", tmp, "--target-dir", tmp, "--architecture", "amd64",
                            "--receipt", str(path)])
            qualify.assert_not_called()
            self.assertEqual(path.read_text(), "prior run")

    def test_historical_installer_download_requires_the_pinned_inventory(self):
        calls = []

        def download(folder, tag, filename):
            calls.append(filename)
            (folder / filename).write_bytes(b"untrusted")

        with TemporaryDirectory() as tmp, patch.dict(smoke.AIO, download=download):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                smoke.fetch_source(Path(tmp), "v0.8.1", "amd64")
        self.assertEqual(calls, ["SHA256SUMS"])


class RecoveryEvidenceTests(unittest.TestCase):
    def test_fault_probe_depends_on_latest_core_migration(self):
        migrations = Path(__file__).resolve().parents[2] / "ai-vision/aivision-py-be/apps/core/migrations"
        leaf = max(path.stem for path in migrations.glob("[0-9][0-9][0-9][0-9]_*.py"))
        self.assertIn(f'dependencies = [("core", "{leaf}")]', upgrade_faults.MIGRATION)

    @unittest.skipUnless(os.name == "posix", "The Linux upgrade probe uses a private process group")
    def test_cutover_interruptions_straddle_only_the_commit_rename(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            engine = root / "docker"
            engine.write_text('#!/bin/sh\nset -eu\ntest "$1" = rename\necho "$3" > "$STATE"\n')
            engine.chmod(0o700)
            installer = root / "installer"
            installer.write_text("""#!/bin/sh
set -eu
case "$*" in
    *--recover-upgrade) test -z "${FAULT:-}"; cp "$STATE" "$STATE.recovered" ;;
    *--upgrade)
        docker rename old smoke-upgrading
        docker rename old smoke-before-upgrade
        exit 1 ;;
esac
""")
            state = root / "state"
            env = {**os.environ, "STATE": str(state), "PATH": str(root) + os.pathsep + os.environ["PATH"]}

            def inspect(kind, resource, key):
                self.assertEqual(kind, "container")
                return {
                    (state.read_text().strip(), ".Id"): "old",
                    ("old", ".State.Running"): False,
                    ("smoke", ".State.Status"): "created",
                    ("smoke", ".Config.Labels"): {smoke.OWNER: "smoke"},
                    ("smoke", ".Id"): "new",
                }[resource, key]

            for fault, marker in (("before_cutover", "smoke-upgrading"), ("after_cutover", "smoke-before-upgrade")):
                with self.subTest(fault=fault), patch.object(upgrade_faults, "inspect", side_effect=inspect), \
                        patch.object(upgrade_faults.shutil, "which", return_value=str(engine)):
                    upgrade_faults.fail_upgrade(["sh", str(installer)], root, "smoke", "old", fault, env)
                    self.assertEqual((root / "state.recovered").read_text().strip(), marker)

    def test_unrelated_installer_error_does_not_count_as_a_refusal(self):
        failed = subprocess.CompletedProcess([], 1, stderr="Failed to load image.")
        with patch.object(subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(smoke.QualificationError, "shared_volume"):
                upgrade_faults.fail_upgrade(["installer"], ".", "smoke", "original", "shared_volume", {})

    def test_an_unrelated_crash_cannot_substitute_for_the_injected_migration(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            report = home / "aiv-smoke-upgrade-report.json"
            report.write_text(json.dumps({"state": "exited", "oom_killed": False, "exit_code": 1,
                                          "events": ["RuntimeError"]}))
            report.chmod(0o600)
            message = f"Upgrade diagnostics saved to {report}."
            with self.assertRaisesRegex(smoke.QualificationError, "Django migration"):
                upgrade_faults.verify_diagnostics(home, "smoke", message, "migration_failure")
            (home / "probe-ran").touch()
            upgrade_faults.verify_diagnostics(home, "smoke", message, "migration_failure")
            report.chmod(0o644)
            with self.assertRaisesRegex(smoke.QualificationError, "private"):
                upgrade_faults.verify_diagnostics(home, "smoke", message, "migration_failure")

    def test_host_overrides_cannot_replace_installed_telemetry(self):
        with patch.object(smoke, "inspect", return_value=["AIVISION_NATIVE_TRACE_MAX_WINDOWS=42"]):
            for expected in ({}, smoke.TELEMETRY):
                with self.assertRaisesRegex(smoke.QualificationError, "telemetry"):
                    smoke.verify_telemetry("smoke", expected)


if __name__ == "__main__":
    unittest.main()
