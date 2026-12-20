"""Offline coverage for the representative collector deployment smoke."""

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

import collector_smoke


SOURCE_SHA = "a" * 40
GATEWAY_IMAGE = "aivision-collector-smoke:test"
BACKEND_IMAGE = "aivision-collector-smoke-backend:test"
FRONTEND_IMAGE = "aivision-collector-smoke-frontend:test"
FRONTEND_TEMPLATE = """server {
    listen ${FE_PORT};

    location = /api/public/otel/v1/traces {
        proxy_pass ${BE_UPSTREAM};
    }
}
"""
FRONTEND_TEMPLATE_503 = FRONTEND_TEMPLATE.replace(
    "proxy_pass ${BE_UPSTREAM};", "return 503;"
)


def component_ids():
    return {
        name: f"sha256:{index:064x}"
        for index, name in enumerate(collector_smoke.deploy_smoke.COMPONENTS, 1)
    }


def baseline_data():
    return {
        "schema_version": 1,
        "baseline_release": "v0.7.1",
        "database": "oceanbase/seekdb@sha256:" + "1" * 64,
        "services": {
            name: f"{repository}@sha256:{index:064x}"
            for index, (name, repository) in enumerate(
                collector_smoke.BASELINE_SERVICE_REPOS.items(), 2
            )
        },
    }


class CollectorSmokeTests(unittest.TestCase):
    def test_checked_in_baseline_is_digest_pinned_and_not_newer_than_version(self):
        baseline = collector_smoke.load_baseline()
        self.assertEqual(baseline["schema_version"], 1)
        self.assertEqual(
            set(baseline["services"]), set(collector_smoke.BASELINE_SERVICE_REPOS)
        )
        self.assertTrue(baseline["database"].startswith("oceanbase/seekdb@sha256:"))

    def test_baseline_rejects_invalid_schema_version_and_mutable_images(self):
        cases = []
        missing_fields = baseline_data()
        missing_fields.pop("services")
        cases.append(missing_fields)
        boolean_schema = baseline_data()
        boolean_schema["schema_version"] = True
        cases.append(boolean_schema)
        untagged_release = baseline_data()
        untagged_release["baseline_release"] = "0.7.1"
        cases.append(untagged_release)
        future_release = baseline_data()
        future_release["baseline_release"] = "v9.0.0"
        cases.append(future_release)
        mutable_database = baseline_data()
        mutable_database["database"] = "oceanbase/seekdb:latest"
        cases.append(mutable_database)
        wrong_database = baseline_data()
        wrong_database["database"] = "example/seekdb@sha256:" + "1" * 64
        cases.append(wrong_database)
        missing_service = baseline_data()
        missing_service["services"].pop("agentlens")
        cases.append(missing_service)
        extra_service = baseline_data()
        extra_service["services"]["extra"] = (
            "ghcr.io/antgroup/ai-vision/extra@sha256:" + "2" * 64
        )
        cases.append(extra_service)
        mutable_service = baseline_data()
        mutable_service["services"]["frontend"] = (
            "ghcr.io/antgroup/ai-vision/frontend:dev"
        )
        cases.append(mutable_service)
        wrong_service = baseline_data()
        wrong_service["services"]["agentlens"] = (
            "ghcr.io/antgroup/ai-vision/backend@sha256:" + "3" * 64
        )
        cases.append(wrong_service)
        stale_local_service = baseline_data()
        stale_local_service["services"]["backend"] = (
            "ghcr.io/antgroup/ai-vision/backend@sha256:" + "4" * 64
        )
        cases.append(stale_local_service)
        for index, data in enumerate(cases):
            with self.subTest(case=index), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                baseline = root / "baseline.json"
                version = root / "VERSION"
                baseline.write_text(json.dumps(data), encoding="utf-8")
                version.write_text("0.7.1\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    collector_smoke.load_baseline(baseline, version_path=version)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / "baseline.json"
            version = root / "VERSION"
            baseline.write_text("{", encoding="utf-8")
            version.write_text("0.7.1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                collector_smoke.load_baseline(baseline, version_path=version)
            baseline.write_text(json.dumps(baseline_data()), encoding="utf-8")
            version.write_text("not-a-version\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                collector_smoke.load_baseline(baseline, version_path=version)

    def test_baseline_accepts_an_older_release_than_the_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / "baseline.json"
            version = root / "VERSION"
            baseline.write_text(json.dumps(baseline_data()), encoding="utf-8")
            version.write_text("0.8.0-daily.1\n", encoding="utf-8")
            self.assertEqual(
                collector_smoke.load_baseline(baseline, version_path=version)[
                    "baseline_release"
                ],
                "v0.7.1",
            )

    def test_docker_server_platform_normalizes_uname_architecture(self):
        cases = (
            ("linux/x86_64", "linux/amd64"),
            ("linux/amd64", "linux/amd64"),
            ("linux/aarch64", "linux/arm64"),
            ("darwin/arm64", "darwin/arm64"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw), patch.object(
                collector_smoke.subprocess,
                "check_output",
                return_value=raw + "\n",
            ) as check_output:
                self.assertEqual(collector_smoke.docker_server_platform(), expected)
            check_output.assert_called_once_with(
                ["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"],
                text=True,
                timeout=30,
            )

    def test_inspect_image_normalizes_platform_and_rejects_bad_metadata(self):
        image_id = component_ids()["ingest-gateway"]
        output = subprocess.CompletedProcess(
            ["docker"], 0, f'{image_id}\tlinux/x86_64\t{{"revision":"{SOURCE_SHA}"}}\n'
        )
        with patch.object(collector_smoke.subprocess, "run", return_value=output):
            measured = collector_smoke.inspect_image("example/image@sha256:" + "1" * 64)
        self.assertEqual(measured["id"], image_id)
        self.assertEqual(measured["platform"], "linux/amd64")
        self.assertEqual(measured["labels"], {"revision": SOURCE_SHA})
        invalid = subprocess.CompletedProcess(
            ["docker"], 0, f"{image_id}\tlinux/amd64\t[]\n"
        )
        with patch.object(collector_smoke.subprocess, "run", return_value=invalid), \
             self.assertRaisesRegex(RuntimeError, "invalid labels"):
            collector_smoke.inspect_image("example/image")

    def test_ensure_image_pulls_missing_or_incompatible_local_images(self):
        ids = component_ids()
        amd64 = {"id": ids["ingest-gateway"], "platform": "linux/amd64", "labels": {}}
        arm64 = {"id": ids["backend"], "platform": "linux/arm64", "labels": {}}
        cases = (
            (RuntimeError("missing image"), 1),
            (arm64, 1),
            (amd64, 0),
        )
        for first, pulls in cases:
            with self.subTest(first=first), patch.object(
                collector_smoke,
                "inspect_image",
                side_effect=[first, amd64] if pulls else [amd64],
            ), patch.object(collector_smoke.subprocess, "run") as run:
                self.assertEqual(collector_smoke.ensure_image("example/image"), amd64["id"])
            self.assertEqual(run.call_count, pulls)
            if pulls:
                run.assert_called_once_with(
                    ["docker", "pull", "--platform", "linux/amd64", "example/image"],
                    text=True,
                    timeout=900,
                    check=True,
                )
        with patch.object(collector_smoke, "inspect_image", side_effect=[arm64, arm64]), \
             patch.object(collector_smoke.subprocess, "run"), \
             self.assertRaisesRegex(RuntimeError, "linux/arm64"):
            collector_smoke.ensure_image("example/image")

    def test_resolve_local_image_builds_current_gateway_and_backend(self):
        measured = {
            "id": component_ids()["ingest-gateway"],
            "platform": "linux/amd64",
            "labels": {collector_smoke.REVISION_LABEL: SOURCE_SHA},
        }
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            with patch.object(collector_smoke, "inspect_image", return_value=measured), \
                 patch.object(collector_smoke.subprocess, "run") as run:
                self.assertEqual(
                    collector_smoke.resolve_local_image(
                        repo, GATEWAY_IMAGE, SOURCE_SHA, component="gateway"
                    ),
                    measured["id"],
                )
            run.assert_called_once_with(
                [
                    "docker",
                    "build",
                    "--platform",
                    "linux/amd64",
                    "--label",
                    f"{collector_smoke.REVISION_LABEL}={SOURCE_SHA}",
                    "-t",
                    GATEWAY_IMAGE,
                    "antcollector",
                ],
                cwd=repo,
                timeout=900,
                check=True,
            )
            backend_measured = dict(measured, id=component_ids()["backend"])
            with patch.object(
                collector_smoke, "inspect_image", return_value=backend_measured
            ), patch.object(collector_smoke.subprocess, "run") as run:
                self.assertEqual(
                    collector_smoke.resolve_local_image(
                        repo, BACKEND_IMAGE, SOURCE_SHA, component="backend"
                    ),
                    backend_measured["id"],
                )
            run.assert_called_once_with(
                [
                    "docker",
                    "build",
                    "--platform",
                    "linux/amd64",
                    "--label",
                    f"{collector_smoke.REVISION_LABEL}={SOURCE_SHA}",
                    "-f",
                    "ai-vision/aivision-py-be/Dockerfile",
                    "-t",
                    BACKEND_IMAGE,
                    "ai-vision",
                ],
                cwd=repo,
                timeout=900,
                check=True,
            )
            with patch.object(collector_smoke, "inspect_image", return_value=measured), \
                 patch.object(collector_smoke, "build_local_image") as build:
                self.assertEqual(
                    collector_smoke.resolve_local_image(
                        repo,
                        GATEWAY_IMAGE,
                        SOURCE_SHA,
                        component="gateway",
                        reuse_image=True,
                    ),
                    measured["id"],
                )
            build.assert_not_called()
        wrong_platform = dict(measured, platform="linux/arm64")
        with patch.object(collector_smoke, "inspect_image", return_value=wrong_platform), \
             patch.object(collector_smoke, "build_local_image"), \
             self.assertRaisesRegex(RuntimeError, "gateway image has platform"):
            collector_smoke.resolve_local_image(
                Path("."), GATEWAY_IMAGE, SOURCE_SHA, component="gateway"
            )
        wrong_revision = dict(measured, labels={collector_smoke.REVISION_LABEL: "b" * 40})
        with patch.object(collector_smoke, "inspect_image", return_value=wrong_revision), \
             patch.object(collector_smoke, "build_local_image"), \
             self.assertRaisesRegex(RuntimeError, "revision does not match"):
            collector_smoke.resolve_local_image(
                Path("."), GATEWAY_IMAGE, SOURCE_SHA, component="gateway"
            )

    def test_frontend_image_layers_current_template_onto_pinned_base(self):
        base_reference = baseline_data()["services"]["frontend"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            runtime = root / "runtime"
            runtime.mkdir()
            template = repo / collector_smoke.FRONTEND_TEMPLATE_RELATIVE
            template.parent.mkdir(parents=True)
            observed = []

            def fake_build(command, **kwargs):
                context = Path(command[-1])
                dockerfile = Path(command[command.index("-f") + 1])
                observed.append(
                    (
                        list(command),
                        dockerfile.read_text(encoding="utf-8"),
                        (context / "nginx.conf.template").read_text(
                            encoding="utf-8"
                        ),
                        context,
                        dockerfile,
                    )
                )
                return subprocess.CompletedProcess(command, 0)

            with patch.object(
                collector_smoke.subprocess, "run", side_effect=fake_build
            ):
                for content in (FRONTEND_TEMPLATE, FRONTEND_TEMPLATE_503):
                    template.write_text(content, encoding="utf-8")
                    collector_smoke.build_frontend_image(
                        repo,
                        FRONTEND_IMAGE,
                        base_reference,
                        SOURCE_SHA,
                        runtime_base=runtime,
                    )
            self.assertEqual(len(observed), 2)
            for (
                command,
                dockerfile,
                copied_template,
                context,
                dockerfile_path,
            ), expected_template in zip(
                observed, (FRONTEND_TEMPLATE, FRONTEND_TEMPLATE_503)
            ):
                self.assertEqual(copied_template, expected_template)
                self.assertEqual(
                    dockerfile,
                    f"FROM {base_reference}\n"
                    "COPY nginx.conf.template "
                    "/etc/nginx/templates/default.conf.template\n",
                )
                self.assertEqual(
                    command,
                    [
                        "docker",
                        "build",
                        "--platform",
                        "linux/amd64",
                        "--label",
                        f"{collector_smoke.REVISION_LABEL}={SOURCE_SHA}",
                        "-f",
                        str(dockerfile_path),
                        "-t",
                        FRONTEND_IMAGE,
                        str(context),
                    ],
                )
                self.assertTrue(context.is_relative_to(runtime.resolve()))
                self.assertEqual(dockerfile_path.parent, context)
                self.assertEqual(dockerfile_path.name, "Dockerfile")
            self.assertNotEqual(observed[0][2], observed[1][2])
            self.assertIn("return 503;", observed[1][2])
            template.unlink()
            with patch.object(collector_smoke.subprocess, "run") as run, \
                 self.assertRaisesRegex(
                     RuntimeError, "current frontend nginx template is missing"
                 ):
                collector_smoke.build_frontend_image(
                    repo,
                    FRONTEND_IMAGE,
                    base_reference,
                    SOURCE_SHA,
                    runtime_base=runtime,
                )
            run.assert_not_called()
            template.mkdir()
            with patch.object(collector_smoke.subprocess, "run") as run, \
                 self.assertRaisesRegex(
                     RuntimeError, "current frontend nginx template is missing"
                 ):
                collector_smoke.build_frontend_image(
                    repo,
                    FRONTEND_IMAGE,
                    base_reference,
                    SOURCE_SHA,
                    runtime_base=runtime,
                )
            run.assert_not_called()

    def test_resolve_frontend_image_validates_the_layered_image(self):
        measured = {
            "id": "sha256:" + "f" * 64,
            "platform": "linux/amd64",
            "labels": {collector_smoke.REVISION_LABEL: SOURCE_SHA},
        }
        base_reference = baseline_data()["services"]["frontend"]
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            runtime = repo / "runtime"
            runtime.mkdir()
            with patch.object(
                collector_smoke, "build_frontend_image"
            ) as build, patch.object(
                collector_smoke, "inspect_image", return_value=measured
            ):
                self.assertEqual(
                    collector_smoke.resolve_frontend_image(
                        repo,
                        FRONTEND_IMAGE,
                        base_reference,
                        SOURCE_SHA,
                        runtime_base=runtime,
                    ),
                    measured["id"],
                )
            build.assert_called_once_with(
                repo,
                FRONTEND_IMAGE,
                base_reference,
                SOURCE_SHA,
                runtime_base=runtime,
            )

    def test_run_smoke_passes_distinct_template_variants_to_the_harness(self):
        repo, runtime, out, baseline_path, baseline = self.smoke_fixture()
        ids = component_ids()
        template_file = repo / collector_smoke.FRONTEND_TEMPLATE_RELATIVE
        built = {}
        contexts = []
        deployed = []

        def fake_build(command, **kwargs):
            context = Path(command[-1])
            image = command[command.index("-t") + 1]
            content = (context / "nginx.conf.template").read_bytes()
            contexts.append(content)
            built[image] = {
                "id": "sha256:" + hashlib.sha256(content).hexdigest(),
                "platform": "linux/amd64",
                "labels": {collector_smoke.REVISION_LABEL: SOURCE_SHA},
            }
            return subprocess.CompletedProcess(command, 0)

        def fake_main(argv, *, local_images):
            deployed.append(local_images)
            out_dir = Path(argv[argv.index("--out") + 1])
            (out_dir / "summary.json").write_text(
                json.dumps({"status": "passed"}), encoding="utf-8"
            )
            return 0

        def ensure(reference):
            return {
                baseline["database"]: ids["database"],
                baseline["services"]["signoz"]: ids["data-backend"],
                baseline["services"]["agentlens"]: ids["diagnosis"],
                baseline["services"]["frontend"]: ids["frontend"],
            }[reference]

        for index, content in enumerate((FRONTEND_TEMPLATE, FRONTEND_TEMPLATE_503)):
            template_file.write_text(content, encoding="utf-8")
            run_out = out if index == 0 else out.parent / "evidence-503"
            with patch.object(
                collector_smoke, "docker_server_platform", return_value="linux/amd64"
            ), patch.object(
                collector_smoke, "git_commit", return_value=SOURCE_SHA
            ), patch.object(
                collector_smoke,
                "resolve_local_image",
                side_effect=[ids["ingest-gateway"], ids["backend"]],
            ), patch.object(
                collector_smoke, "ensure_image", side_effect=ensure
            ), patch.object(
                collector_smoke, "inspect_image", side_effect=lambda image: built[image]
            ), patch.object(
                collector_smoke.subprocess, "run", side_effect=fake_build
            ), patch.object(
                collector_smoke, "build_cli"
            ), patch.object(
                collector_smoke.deploy_smoke, "main", side_effect=fake_main
            ):
                self.assertEqual(
                    collector_smoke.run_smoke(
                        repo,
                        GATEWAY_IMAGE,
                        BACKEND_IMAGE,
                        run_out,
                        runtime,
                        baseline_path,
                        frontend_image=FRONTEND_IMAGE,
                    ),
                    0,
                )
        self.assertEqual(
            contexts,
            [FRONTEND_TEMPLATE.encode(), FRONTEND_TEMPLATE_503.encode()],
        )
        first_refs, first_ids = deployed[0]
        second_refs, second_ids = deployed[1]
        self.assertEqual(first_refs["frontend"], FRONTEND_IMAGE)
        self.assertEqual(second_refs["frontend"], FRONTEND_IMAGE)
        self.assertEqual(
            first_ids["frontend"],
            "sha256:" + hashlib.sha256(FRONTEND_TEMPLATE.encode()).hexdigest(),
        )
        self.assertEqual(
            second_ids["frontend"],
            "sha256:" + hashlib.sha256(FRONTEND_TEMPLATE_503.encode()).hexdigest(),
        )
        self.assertNotEqual(first_ids["frontend"], second_ids["frontend"])
        self.assertNotEqual(first_ids["frontend"], ids["frontend"])
        self.assertNotEqual(second_ids["frontend"], ids["frontend"])

    def test_run_smoke_prepares_local_images_and_records_evidence(self):
        repo, runtime, out, baseline_path, baseline = self.smoke_fixture()
        ids = component_ids()
        gateway_id = ids["ingest-gateway"]
        backend_id = ids["backend"]
        frontend_id = "sha256:" + "f" * 64
        template_sha256 = hashlib.sha256(
            FRONTEND_TEMPLATE.encode("utf-8")
        ).hexdigest()
        expected_ensure = iter([
            ids["database"],
            ids["data-backend"],
            ids["diagnosis"],
            ids["frontend"],
        ])
        ensured = []
        captured = {}

        def ensure(reference):
            ensured.append(reference)
            return next(expected_ensure)

        def fake_main(argv, *, local_images):
            captured["argv"] = list(argv)
            captured["local_images"] = local_images
            out_dir = Path(argv[argv.index("--out") + 1])
            (out_dir / "summary.json").write_text(
                json.dumps({"status": "passed"}), encoding="utf-8"
            )
            return 0

        with patch.object(
            collector_smoke, "docker_server_platform", return_value="linux/amd64"
        ), patch.object(
            collector_smoke, "git_commit", return_value=SOURCE_SHA
        ) as git_commit, patch.object(
            collector_smoke,
            "resolve_local_image",
            side_effect=[gateway_id, backend_id],
        ) as resolve, patch.object(
            collector_smoke,
            "resolve_frontend_image",
            return_value=frontend_id,
        ) as resolve_frontend, patch.object(
            collector_smoke, "ensure_image", side_effect=ensure
        ), patch.object(
            collector_smoke, "build_cli"
        ) as build_cli, patch.object(
            collector_smoke.deploy_smoke, "main", side_effect=fake_main
        ) as deploy_main:
            status = collector_smoke.run_smoke(
                repo,
                GATEWAY_IMAGE,
                BACKEND_IMAGE,
                out,
                runtime,
                baseline_path,
                frontend_image=FRONTEND_IMAGE,
            )
        self.assertEqual(status, 0)
        git_commit.assert_called_once_with(repo.resolve())
        self.assertEqual(
            resolve.call_args_list,
            [
                call(
                    repo.resolve(),
                    GATEWAY_IMAGE,
                    SOURCE_SHA,
                    component="gateway",
                    reuse_image=False,
                ),
                call(
                    repo.resolve(),
                    BACKEND_IMAGE,
                    SOURCE_SHA,
                    component="backend",
                    reuse_image=False,
                ),
            ],
        )
        resolve_frontend.assert_called_once_with(
            repo.resolve(),
            FRONTEND_IMAGE,
            baseline["services"]["frontend"],
            SOURCE_SHA,
            runtime_base=runtime.resolve(),
        )
        self.assertEqual(ensured, [
            baseline["database"],
            baseline["services"]["signoz"],
            baseline["services"]["agentlens"],
            baseline["services"]["frontend"],
        ])
        build_cli.assert_called_once()
        self.assertEqual(build_cli.call_args.args[0], repo.resolve())
        self.assertEqual(build_cli.call_args.args[1].name, "aiv")
        deploy_main.assert_called_once()
        self.assertEqual(captured["argv"][0], "--out")
        self.assertEqual(captured["argv"][1], str(out.resolve()))
        self.assertIn("--backend", captured["argv"])
        self.assertIn("--require-backend-otlp", captured["argv"])
        self.assertIn("--verify-ingest-identity", captured["argv"])
        self.assertEqual(captured["argv"][-1], "seekdb")
        refs, expected_ids = captured["local_images"]
        self.assertEqual(refs, {
            "database": baseline["database"],
            "signoz": baseline["services"]["signoz"],
            "gateway": GATEWAY_IMAGE,
            "backend": BACKEND_IMAGE,
            "agentlens": baseline["services"]["agentlens"],
            "frontend": FRONTEND_IMAGE,
        })
        self.assertEqual(expected_ids, {
            "database": ids["database"],
            "data-backend": ids["data-backend"],
            "ingest-gateway": gateway_id,
            "backend": backend_id,
            "diagnosis": ids["diagnosis"],
            "frontend": frontend_id,
        })
        self.assertNotEqual(expected_ids["frontend"], ids["frontend"])
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["collector"], {
            "gateway_image": GATEWAY_IMAGE,
            "gateway_image_id": gateway_id,
            "backend_image": BACKEND_IMAGE,
            "backend_image_id": backend_id,
            "frontend_image": FRONTEND_IMAGE,
            "frontend_image_id": frontend_id,
            "frontend_template_sha256": template_sha256,
            "platform": "linux/amd64",
            "source_sha": SOURCE_SHA,
            "reuse_existing_image": False,
            "baseline_release": baseline["baseline_release"],
            "baseline_database": baseline["database"],
            "baseline_services": baseline["services"],
        })
        self.assertNotIn("collector_smoke_error", summary)

    def test_non_amd64_docker_fails_before_deploy_and_writes_evidence(self):
        repo, runtime, out, baseline_path, _ = self.smoke_fixture()
        with patch.object(
            collector_smoke, "docker_server_platform", return_value="linux/arm64"
        ), patch.object(collector_smoke, "git_commit") as git_commit:
            status = collector_smoke.run_smoke(
                repo, GATEWAY_IMAGE, BACKEND_IMAGE, out, runtime, baseline_path
            )
        self.assertEqual(status, 1)
        git_commit.assert_not_called()
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "failed")
        self.assertIn("requires a native linux/amd64 Docker server", summary["collector_smoke_error"])
        self.assertIn("got linux/arm64", summary["collector_smoke_error"])
        self.assertIsNone(summary["collector"]["gateway_image_id"])
        self.assertIsNone(summary["collector"]["backend_image_id"])
        self.assertIsNone(summary["collector"]["frontend_image"])
        self.assertIsNone(summary["collector"]["frontend_image_id"])
        self.assertIsNone(summary["collector"]["frontend_template_sha256"])
        self.assertNotIn("baseline_release", summary["collector"])

    def test_failure_after_image_validation_still_records_evidence(self):
        repo, runtime, out, baseline_path, baseline = self.smoke_fixture()
        template_sha256 = hashlib.sha256(
            FRONTEND_TEMPLATE.encode("utf-8")
        ).hexdigest()
        with patch.object(
            collector_smoke, "docker_server_platform", return_value="linux/amd64"
        ), patch.object(
            collector_smoke, "git_commit", return_value=SOURCE_SHA
        ), patch.object(
            collector_smoke,
            "resolve_local_image",
            side_effect=RuntimeError("gateway image revision does not match"),
        ), patch.object(collector_smoke.deploy_smoke, "main") as deploy_main:
            status = collector_smoke.run_smoke(
                repo, GATEWAY_IMAGE, BACKEND_IMAGE, out, runtime, baseline_path
            )
        self.assertEqual(status, 1)
        deploy_main.assert_not_called()
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "failed")
        self.assertIn("revision does not match", summary["collector_smoke_error"])
        self.assertEqual(summary["collector"]["baseline_release"], baseline["baseline_release"])
        self.assertEqual(summary["collector"]["baseline_services"], baseline["services"])
        self.assertEqual(summary["collector"]["source_sha"], SOURCE_SHA)
        self.assertEqual(
            summary["collector"]["frontend_image"],
            f"aivision-collector-smoke-frontend:{SOURCE_SHA}",
        )
        self.assertEqual(
            summary["collector"]["frontend_template_sha256"], template_sha256
        )
        self.assertIsNone(summary["collector"]["gateway_image_id"])
        self.assertIsNone(summary["collector"]["backend_image_id"])
        self.assertIsNone(summary["collector"]["frontend_image_id"])

    def test_write_evidence_recovers_from_a_corrupt_deployment_summary(self):
        baseline = baseline_data()
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            (out / "summary.json").write_text("{", encoding="utf-8")
            status = collector_smoke.write_evidence(
                out,
                GATEWAY_IMAGE,
                None,
                BACKEND_IMAGE,
                None,
                SOURCE_SHA,
                baseline,
                1,
                reuse_image=True,
                error="deployment harness exited with status 2",
            )
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(status, 1)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(
            summary["collector_smoke_error"],
            "deployment harness exited with status 2",
        )
        self.assertTrue(summary["collector"]["reuse_existing_image"])
        self.assertEqual(summary["collector"]["baseline_release"], baseline["baseline_release"])
        self.assertEqual(summary["collector"]["backend_image"], BACKEND_IMAGE)

    def smoke_fixture(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        repo = root / "repo"
        repo.mkdir()
        (repo / "VERSION").write_text("0.7.1\n", encoding="utf-8")
        template = repo / collector_smoke.FRONTEND_TEMPLATE_RELATIVE
        template.parent.mkdir(parents=True)
        template.write_text(FRONTEND_TEMPLATE, encoding="utf-8")
        baseline = baseline_data()
        baseline_path = root / "baseline.json"
        baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
        runtime = root / "runtime"
        runtime.mkdir()
        out = root / "evidence"
        return repo, runtime, out, baseline_path, baseline


if __name__ == "__main__":
    unittest.main()
