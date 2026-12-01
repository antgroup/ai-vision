"""Exercise upstream selection, per-platform provenance and the generated lock PR."""
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

import yaml

import signoz_dependency as sync


ROOT = Path(__file__).resolve().parents[2]
SHA = "e" * 40
RUN = dict(id=90, run_attempt=2, status="completed", conclusion="success",
           event="workflow_dispatch", head_sha=SHA, path=sync.WORKFLOW,
           repository={"full_name": sync.REPOSITORY}, head_repository={"full_name": sync.REPOSITORY})
URL = f"{sync.RUN_URL}/90/attempts/2"


def registry_fixture(*, arm_source=SHA, arm_builder=URL, arm_subject=None, arm_proof=True):
    objects, rows = {}, []

    def store(kind, value):
        data = json.dumps(value).encode()
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        objects[kind, digest] = data
        return dict(digest=digest, size=len(data))

    for arch in ("amd64", "arm64"):
        src = SHA if arch == "amd64" else arm_source
        config = store("blobs", {"architecture": arch, "os": "linux", "config": {"Labels": {
            "org.opencontainers.image.revision": src,
            "org.opencontainers.image.source": f"https://github.com/{sync.REPOSITORY}"}}})
        image = store("manifests", {"config": config})
        rows.append(dict(image, platform={"architecture": arch, "os": "linux"}))
        if arch == "arm64" and not arm_proof:
            continue
        subject = image["digest"][7:] if arch != "arm64" or arm_subject is None else arm_subject
        layer = store("blobs", {"subject": [{"digest": {"sha256": subject}}], "predicateType": sync.SLSA,
            "predicate": {"runDetails": {"builder": {"id": URL if arch == "amd64" else arm_builder}},
                          "buildDefinition": {"internalParameters": {
                              "github_workflow_sha": SHA, "github_event_name": RUN["event"],
                              "github_ref": "refs/heads/main",
                              "github_workflow_ref": f"{sync.REPOSITORY}/{sync.WORKFLOW}@refs/heads/main"}}}})
        proof = store("manifests", {"layers": [dict(layer, annotations={"in-toto.io/predicate-type": sync.SLSA})]})
        rows.append(dict(proof, platform={"os": "unknown", "architecture": "unknown"}, annotations={
            "vnd.docker.reference.type": "attestation-manifest", "vnd.docker.reference.digest": image["digest"]}))
    index = store("manifests", {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
                                "manifests": rows})["digest"]
    objects["manifests", "sha-" + SHA[:7]] = objects["manifests", index]
    return index, objects


class SigNozDependencyTests(unittest.TestCase):
    def test_skip_non_image_releases_and_accept_newer_attempt_of_locked_run(self):
        api = Mock(side_effect=[
            {"workflow_runs": [dict(RUN, id=91), RUN]},
            {"jobs": [{"name": "image", "conclusion": "skipped"}]},
            {"jobs": [{"name": "image", "conclusion": "success"}]},
        ])
        self.assertEqual(sync.newest_build(f"{sync.RUN_URL}/90/attempts/1", api), RUN)
        self.assertIn("/90/attempts/2/jobs", api.call_args.args[0])

    def test_equal_and_older_runs_do_not_propose_a_change(self):
        for row in (RUN, dict(RUN, id=89, run_attempt=8)):
            api = Mock(return_value={"workflow_runs": [row]})
            self.assertIsNone(sync.newest_build(URL, api))
            api.assert_called_once()

    def test_other_workflows_failed_or_missing_image_jobs_cannot_propose(self):
        for field, value in (("path", ".github/workflows/other.yml"), ("event", "pull_request"),
                             ("conclusion", "failure"), ("head_repository", {"full_name": "test/signoz"})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                sync.published_image(dict(RUN, **{field: value}), Mock())
        for jobs in ([], [{"name": "image", "conclusion": "failure"}]):
            with self.assertRaises(ValueError):
                sync.published_image(RUN, Mock(return_value={"jobs": jobs}))

    def test_pin_and_readback_use_the_same_run_even_if_the_locator_tag_moves(self):
        digest, objects = registry_fixture()
        read = lambda kind, ref: objects[kind, ref]
        expected = {"image": f"{sync.IMAGE}@{digest}", "source_sha": SHA, "build_run": URL}
        self.assertEqual(sync.verified_pin(RUN, read), expected)
        del objects["manifests", "sha-" + SHA[:7]]
        self.assertEqual(sync.verified_pin(RUN, read, pinned_digest=digest), expected)
        objects["manifests", digest] += b" "
        with self.assertRaisesRegex(ValueError, "digest"):
            sync.verified_pin(RUN, read, pinned_digest=digest)

    def test_both_platforms_must_link_the_same_source_subject_and_build_attempt(self):
        for invalid in (dict(arm_source="a"*40), dict(arm_builder=URL[:-1]+"1"),
                        dict(arm_proof=False), dict(arm_subject="b"*64)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _, objects = registry_fixture(**invalid)
                sync.verified_pin(RUN, lambda kind, ref: objects[kind, ref])

    def test_only_the_proposal_job_can_open_a_pr_and_only_for_the_lock(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/signoz-dependency.yml").read_text())["jobs"]
        self.assertEqual(jobs["verify"]["permissions"], {"contents": "read"})
        proposal = jobs["propose"]
        self.assertIn("refs/heads/develop", proposal["if"])
        creator, = [s for s in proposal["steps"] if "create-pull-request@" in s.get("uses", "")]
        self.assertEqual(creator["if"], "steps.prior.outputs.count == '0'")
        self.assertEqual(creator["with"]["base"], "develop")
        self.assertEqual(creator["with"]["add-paths"], str(sync.LOCK))
        self.assertIn("steps.pin.outputs.build", creator["with"]["branch"])


if __name__ == "__main__":
    unittest.main()
