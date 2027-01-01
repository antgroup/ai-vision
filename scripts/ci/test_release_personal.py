"""Keep the base candidate and Personal Edition publication boundaries distinct."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_release_candidate as fixtures


class PersonalReleaseTests(unittest.TestCase):
    setUp = fixtures.CandidateTests.setUp
    assemble = fixtures.CandidateTests.assemble
    module = fixtures.CandidateTests.module
    api = fixtures.CandidateTests.api
    smoke_summary = fixtures.CandidateTests.smoke_summary

    def read_daily(self, acceptance):
        daily_path = Path(__file__).resolve().parents[2] / "deploy/all-in-one/daily.py"
        spec = importlib.util.spec_from_file_location("personal_daily", daily_path)
        daily = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(daily)
        path = self.directory.parent / "candidate-acceptance.json"
        path.write_text(json.dumps(acceptance))
        return daily.candidate(self.directory, path, expected_source=fixtures.SHA)

    def test_base_receipt_cannot_qualify_personal_publication(self):
        self.plan["personal_edition"] = True
        (self.directory / "release-plan.json").write_text(json.dumps(self.plan))
        self.assemble()
        module = self.module()
        receipts = {backend: module.smoke_identity(self.directory, backend) for backend in module.BACKENDS}
        candidate = dict(repository=fixtures.REPOSITORY, source_sha=fixtures.SHA, build_id="123.2")
        base = module.freeze(self.directory, receipts, base_only=True, **candidate)
        self.assertEqual(base["phase"], "base")
        module.verify_frozen(self.directory, base, base_only=True, **candidate)
        self.assertEqual(self.read_daily(base)[1], base)
        with self.assertRaises(ValueError):
            module.verify_frozen(self.directory, base, **candidate)

    def personal_assets(self, product, *, legacy_daily=False):
        from release_assets import PERSONAL_ARCHITECTURES, PERSONAL_ATTACHMENTS, personal_files, write_checksums
        from release_personal import expected_receipts

        module = self.module()
        source = {key: product[key] for key in ("source_repository", "source_sha", "release_tag", "build_id")}
        for name in PERSONAL_ATTACHMENTS:
            (self.directory / name).write_text("Public personal deployment helper\n")
        for arch in PERSONAL_ARCHITECTURES:
            name, archive, compact = personal_files(arch)
            for filename in (name, archive, compact):
                (self.directory / filename).write_text(filename)
        write_checksums(self.directory)
        initial = module.asset_inventory(self.directory, product)
        for arch in PERSONAL_ARCHITECTURES:
            name, archive, compact = personal_files(arch)
            cli = f"aiv-linux-{'x64' if arch == 'amd64' else 'arm64'}.tar.gz"
            meta = {
                "schema_version": 1 if legacy_daily else 2, "profile": "all-in-one", "platform": f"linux/{arch}",
                "release_tag": source["release_tag"], "base_release": source["release_tag"],
                "source_candidate": source, "image_id": f"sha256:{'a' * 64}",
                "image_tag": f"aiv-all-in-one:fixture-{arch}", "tar_sha256": "b" * 64,
                "archive": archive, "archive_sha256": initial[archive]["sha256"],
                "archive_bytes": initial[archive]["size"], "zstd_archive": compact,
                "zstd_archive_sha256": initial[compact]["sha256"], "zstd_archive_bytes": initial[compact]["size"],
                "agent_cli": {"archive": cli, "version": product["product_version"],
                              "archive_sha256": initial[cli]["sha256"], "archive_bytes": initial[cli]["size"],
                              "binary_sha256": "c" * 64},
            }
            (self.directory / name).write_text(json.dumps(meta))
        write_checksums(self.directory)
        return expected_receipts(self.directory, module.asset_inventory(self.directory, product), product,
                                 legacy_daily=legacy_daily)

    def test_final_receipt_requires_both_architectures_and_qualified_archive_bytes(self):
        from release_assets import PERSONAL_ATTACHMENTS, personal_files, write_checksums

        self.plan["personal_edition"] = True
        (self.directory / "release-plan.json").write_text(json.dumps(self.plan))
        self.assemble()
        product = json.loads((self.directory / "release-manifest.json").read_text())
        module = self.module()
        smokes = {backend: module.smoke_identity(self.directory, backend) for backend in module.BACKENDS}
        receipts = self.personal_assets(product)
        candidate = dict(repository=fixtures.REPOSITORY, source_sha=fixtures.SHA, build_id="123.2")
        qualified = module.freeze(self.directory, smokes, personal=receipts, **candidate)
        self.assertNotIn("personal_upgrades", qualified)
        module.verify_frozen(self.directory, qualified, **candidate)
        with self.subTest("offline preparation accepts the final qualified bundle"):
            self.assertEqual(self.read_daily(qualified), (product, qualified))
        with self.assertRaisesRegex(ValueError, "both exact native"):
            module.freeze(self.directory, smokes, personal={"amd64": receipts["amd64"]}, **candidate)
        (self.directory / personal_files("arm64")[2]).write_text("different bytes")
        write_checksums(self.directory)
        with self.assertRaisesRegex(ValueError, "candidate bytes or identity"):
            module.freeze(self.directory, smokes, personal=receipts, **candidate)
        (self.directory / personal_files("arm64")[2]).write_text(personal_files("arm64")[2])
        for name in sorted(PERSONAL_ATTACHMENTS):
            with self.subTest("helper changed after both native smokes", helper=name):
                path = self.directory / name
                original = path.read_bytes()
                path.write_bytes(b"substituted after qualification\n")
                write_checksums(self.directory)
                with self.assertRaisesRegex(ValueError, "both exact native"):
                    module.freeze(self.directory, smokes, personal=receipts, **candidate)
                path.write_bytes(original)

    def test_daily_recovery_uses_the_original_upgrade_requirement(self):
        from release_assets import write_checksums
        from release_personal import expected_upgrade_receipts
        from test_release import plan

        def api(path):
            response = fixtures.CandidateTests.daily_recovery_api(self, path)
            if "/jobs?" in path:
                jobs = response["jobs"]
                for arch in ("amd64", "arm64"):
                    jobs.append(dict(jobs[0], id=len(jobs) + 1, name=f"Personal Edition (linux/{arch})"))
                response["total_count"] = len(jobs)
            return response

        module = self.module()
        daily = plan(version="0.8.1", date="20261230", personal_edition=True)
        path = self.directory / "release-plan.json"
        path.write_text(json.dumps(daily))
        self.assemble()
        product = json.loads((self.directory / "release-manifest.json").read_text())
        smokes = {backend: module.smoke_identity(self.directory, backend) for backend in module.BACKENDS}
        personal = self.personal_assets(product)
        candidate = dict(repository=fixtures.REPOSITORY, source_sha=fixtures.SHA, build_id="123.2")
        recovery = dict(repository=fixtures.REPOSITORY, source_sha=None, candidate_run_id="123",
                        candidate_run_attempt="2", api_fn=api, allow_daily_recovery=True)
        frozen = module.freeze(self.directory, smokes, personal=personal,
                               personal_upgrades=expected_upgrade_receipts(personal), **candidate)
        module.verify_remote_candidate(self.directory, frozen, **recovery)
        del frozen["personal_upgrades"]
        with self.assertRaisesRegex(ValueError, "upgrade"):
            module.verify_remote_candidate(self.directory, frozen, **recovery)

        del daily["personal_upgrade"]
        path.write_text(json.dumps(daily))
        frozen["personal_edition"] = self.personal_assets(product, legacy_daily=True)
        with self.assertRaisesRegex(ValueError, "asset bytes"):
            module.verify_remote_candidate(self.directory, frozen, **recovery)

        frozen["assets"] = module.asset_inventory(self.directory, product)
        self.assertTrue(module.verify_remote_candidate(self.directory, frozen, **recovery)["publication_recovery"])
        with self.assertRaisesRegex(ValueError, "Personal Edition manifest"):
            module.freeze(self.directory, smokes, personal=frozen["personal_edition"], **candidate)

    def test_daily_recovery_keeps_the_current_manifest_after_the_upgrade_window(self):
        from test_release import plan

        def api(path):
            response = fixtures.CandidateTests.daily_recovery_api(self, path)
            if "/jobs?" in path:
                jobs = response["jobs"]
                for arch in ("amd64", "arm64"):
                    jobs.append(dict(jobs[0], id=len(jobs) + 1, name=f"Personal Edition (linux/{arch})"))
                response["total_count"] = len(jobs)
            return response

        module = self.module()
        daily = plan(version="0.8.3", date="20261230", personal_edition=True)
        self.assertNotIn("personal_upgrade", daily)
        (self.directory / "release-plan.json").write_text(json.dumps(daily))
        self.assemble()
        product = json.loads((self.directory / "release-manifest.json").read_text())
        smokes = {backend: module.smoke_identity(self.directory, backend) for backend in module.BACKENDS}
        personal = self.personal_assets(product)
        frozen = module.freeze(self.directory, smokes, personal=personal, repository=fixtures.REPOSITORY,
                               source_sha=fixtures.SHA, build_id="123.2")
        recovered = module.verify_remote_candidate(
            self.directory, frozen, repository=fixtures.REPOSITORY, source_sha=None, candidate_run_id="123",
            candidate_run_attempt="2", api_fn=api, allow_daily_recovery=True)
        self.assertTrue(recovered["publication_recovery"])

    def upgrade_candidate(self):
        import windows_release_cli as windows
        from release_personal import expected_upgrade_receipts
        from test_release import plan
        from test_windows_release_cli import pe_header

        module = self.module()
        self.plan = plan(version="0.8.2", event="push", ref="refs/tags/v0.8.2")
        (self.directory / "release-plan.json").write_text(json.dumps(self.plan))
        root = self.directory.parent
        (root / "aiv.exe").write_bytes(pe_header(0x8664))
        (root / "LICENSE").write_text("attribution\n")
        windows.pack(root / "aiv.exe", root / "LICENSE", self.directory / windows.ASSET)
        self.assemble()
        product = json.loads((self.directory / "release-manifest.json").read_text())
        smokes = {backend: module.smoke_identity(self.directory, backend) for backend in module.BACKENDS}
        proof = windows.receipt_identity(self.directory / windows.ASSET, source_sha=fixtures.SHA,
                                         build_id="123.2", product_version="0.8.2")
        candidate = dict(repository=fixtures.REPOSITORY, source_sha=fixtures.SHA, build_id="123.2")
        base = module.freeze(self.directory, smokes, base_only=True, windows_cli=proof, **candidate)
        module.verify_frozen(self.directory, base, base_only=True, **candidate)
        receipts = self.personal_assets(product)
        with self.assertRaisesRegex(ValueError, "upgrade"):
            module.freeze(self.directory, smokes, personal=receipts, windows_cli=proof, **candidate)

        upgrades = expected_upgrade_receipts(receipts)
        for backend, receipt in smokes.items():
            (root / f"smoke-{backend}.json").write_text(json.dumps(receipt))
        (root / windows.RECEIPT).write_text(json.dumps(proof))
        for arch in ("amd64", "arm64"):
            (root / f"personal-{arch}.json").write_text(json.dumps(receipts[arch]))
            directory = root / "upgrades" / arch
            directory.mkdir(parents=True)
            (directory / f"v0.8.1-{arch}.json").write_text(json.dumps(upgrades[arch]["v0.8.1"]))
        output = root / "candidate-acceptance.json"
        env = dict(GITHUB_REPOSITORY=fixtures.REPOSITORY, GITHUB_SHA=fixtures.SHA,
                   GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2")
        args = ["release_candidate.py", "freeze", "--directory", str(self.directory),
                "--receipts", str(root), "--personal-receipts", str(root), "--output", str(output)]
        with patch.dict(os.environ, env), patch("sys.argv", args):
            module.main()
        self.assertEqual(json.loads(output.read_text())["personal_upgrades"], upgrades)
        return output, candidate, env

    def test_v082_upgrade_receipts_bind_both_releases_and_all_checks(self):
        from release_personal import read_upgrade_receipts

        module = self.module()
        output, candidate, _ = self.upgrade_candidate()
        frozen = json.loads(output.read_text())
        module.verify_frozen(self.directory, frozen, **candidate)
        directory = output.parent / "upgrades"
        (directory / "arm64" / "v0.8.1-arm64.json").rename(directory / "amd64" / "v0.8.1-arm64.json")
        with self.assertRaisesRegex(ValueError, "upgrade"):
            read_upgrade_receipts(directory)
        for key, value in (("platform", "linux/amd64"), ("status", "failed")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "upgrade"):
                changed = copy.deepcopy(frozen)
                changed["personal_upgrades"]["arm64"]["v0.8.1"][key] = value
                module.verify_frozen(self.directory, changed, **candidate)
        for section, key, value in (
                ("source", "release_tag", "v0.8.0"), ("source", "image_id", "sha256:" + "0" * 64),
                ("source", "checksums_sha256", "0" * 64), ("source", "installer_sha256", "0" * 64),
                ("target", "build_id", "123.1"), ("target", "source_sha", "f" * 40),
                ("target", "image_id", "sha256:" + "1" * 64), ("target", "installer_sha256", "1" * 64),
                ("target", "manifest_sha256", "1" * 64), ("checks", "interruption", 1),
                ("checks", "reingest_after_recreation", False), ("checks", "raw_log", "PRIVATE"),
                ("checks", "import_failure", False), ("checks", "crash_recreation", False)):
            with self.subTest(section=section, key=key), self.assertRaisesRegex(ValueError, "upgrade"):
                changed = copy.deepcopy(frozen)
                changed["personal_upgrades"]["arm64"]["v0.8.1"][section][key] = value
                module.verify_frozen(self.directory, changed, **candidate)

    def test_formal_recovery_rechecks_v082_upgrades_against_the_original_attempt(self):
        import release_publish
        from release_assets import file_sha256
        from test_release import LIVE_REPOSITORY

        output, _, env = self.upgrade_candidate()
        journal = output.with_name("journal.json")
        identity = release_publish.formal_journal_identity(self.plan, fixtures.REPOSITORY, file_sha256(output))
        journal.write_text(json.dumps(dict(identity, release={}, previous_stable=None)))
        env.update(GITHUB_RUN_ID="456", GITHUB_RUN_ATTEMPT="1", GITHUB_REF="refs/tags/v0.8.2")
        args = ["release_publish.py", "publish", "--directory", str(self.directory), "--acceptance", str(output),
                "--recover-formal", "--formal-journal", str(journal)]
        with patch.dict(os.environ, env), patch("sys.argv", args), \
                patch("release_publish.api", return_value=LIVE_REPOSITORY), \
                patch("release_publish.public_registry.verify_public_images"), \
                patch("release_publish.publish_formal_journal") as publish:
            release_publish.main()
            publish.assert_called_once()
            self.assertTrue(publish.call_args.kwargs["recover"])
        frozen = json.loads(output.read_text())
        del frozen["personal_upgrades"]["amd64"]["v0.8.1"]
        output.write_text(json.dumps(frozen))
        with patch.dict(os.environ, env), patch("sys.argv", args), patch("release_publish.api") as api:
            with self.assertRaisesRegex(ValueError, "upgrade"):
                release_publish.main()
            api.assert_not_called()

    def test_personal_build_waits_for_sources_and_both_database_smokes(self):
        import yaml

        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/release-images.yml"
        jobs = yaml.safe_load(workflow.read_text())["jobs"]
        acceptance = jobs["acceptance"]
        self.assertCountEqual(acceptance["needs"], ["prepare", "assets", "artifact-smoke", "public-source-checks"])
        for prerequisite in acceptance["needs"]:
            self.assertIn(f"needs.{prerequisite}.result == 'success'", acceptance["if"])
        personal = jobs["personal"]
        self.assertCountEqual(personal["needs"], ["prepare", "acceptance"])
        self.assertTrue(any(step.get("uses") == "actions/download-artifact@v4" and step.get("with") == {
            "name": "release-base-acceptance-${{ github.run_attempt }}", "path": "base-acceptance",
        } for step in personal["steps"]))
        self.assertTrue({"acceptance", "personal"} <= set(jobs["personal-acceptance"]["needs"]))
        downloads = [step for step in jobs["personal-acceptance"]["steps"]
                     if step.get("uses") == "actions/download-artifact@v4"
                     and step["with"].get("name", "").startswith("personal-upgrades-")]
        self.assertCountEqual([step["with"] for step in downloads], [
            {"name": "personal-upgrades-${{ github.run_attempt }}-" + arch, "path": "receipts/upgrades/" + arch}
            for arch in ("amd64", "arm64")])
        upgrade, = [step for step in personal["steps"] if "upgrade_smoke.py" in step.get("run", "")]
        self.assertIn("--source-tag v0.8.1", upgrade["run"])
        self.assertIn('--acceptance "$RUNNER_TEMP/upgrades/v0.8.1-$PERSONAL_ARCH.json"', upgrade["run"])
        for step in [upgrade, *downloads]:
            self.assertEqual(step["if"], "needs.prepare.outputs.personal_upgrade == 'true'")
        for name in ("preflight", "publish-development", "publish-stable"):
            self.assertIn("personal-acceptance", jobs[name]["needs"])

    def test_upgrade_gate_covers_branch_rehearsals_and_the_next_release(self):
        from test_release import plan

        for version in ("0.8.1", "0.8.2"):
            with self.subTest(version=version):
                daily = plan(version=version, personal_edition=True)
                preview = plan(version=version, event="workflow_dispatch", release_preview=True)
                self.assertIs(daily["personal_upgrade"], True)
                self.assertIs(preview["personal_upgrade"], True)
                self.assertNotIn("personal_upgrade", plan(version=version))
