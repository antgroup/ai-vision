"""Propose the newest published SigNoz build using public Actions and GHCR data."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import public_registry as registry


REPOSITORY = "ob-labs/signoz"
WORKFLOW = ".github/workflows/release-ob-image.yaml"
RUN_URL = f"https://github.com/{REPOSITORY}/actions/runs"
IMAGE = "ghcr.io/ob-labs/signoz-ob"
SLSA = "https://slsa.dev/provenance/v1"
LOCK = Path("deploy/config/release-dependencies.json")


def upstream_api(path):
    # Prefer the authenticated public API quota. Installation tokens can lack
    # cross-repository Actions access even when the endpoint is public.
    result = subprocess.run(["gh", "api", f"repos/{REPOSITORY}/{path}"], capture_output=True, text=True)
    if result.returncode == 0:
        return json.loads(result.stdout)
    if "HTTP 403" not in result.stderr and "HTTP 404" not in result.stderr:
        raise RuntimeError(result.stderr.strip())
    return json.loads(registry._read(f"https://api.github.com/repos/{REPOSITORY}/{path}",
                                     accept="application/vnd.github+json"))


def build_identity(url):
    match = re.fullmatch(re.escape(RUN_URL) + r"/([1-9][0-9]*)/attempts/([1-9][0-9]*)", url)
    if not match:
        raise ValueError("unrecognized upstream build URL in the dependency lock")
    return tuple(map(int, match.groups()))


def published_image(run, api):
    if (run["status"] != "completed" or run["conclusion"] != "success" or
            run["path"] != WORKFLOW or run["repository"]["full_name"] != REPOSITORY or
            run["head_repository"]["full_name"] != REPOSITORY or
            run["event"] not in ("release", "workflow_dispatch") or
            not re.fullmatch("[0-9a-f]{40}", run["head_sha"])):
        raise ValueError("unexpected upstream release workflow metadata")
    jobs = api(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")["jobs"]
    outcomes = [job["conclusion"] for job in jobs if job["name"] == "image"]
    if outcomes == ["skipped"]:
        return False  # Upstream excludes histogram-quantile releases.
    if outcomes != ["success"]:
        raise ValueError("expected a single successful upstream image job")
    return True


def newest_build(current_url, api):
    baseline = build_identity(current_url)
    page = 1
    while True:
        rows = api(f"actions/workflows/release-ob-image.yaml/runs?status=success&per_page=100&page={page}")["workflow_runs"]
        for run in rows:
            identity = run["id"], run["run_attempt"]
            if not all(type(n) is int and n > 0 for n in identity):
                raise ValueError("invalid upstream run identity")
            if identity <= baseline:
                return None
            if published_image(run, api):
                return run
        if len(rows) < 100:
            return None
        page += 1


def verified_pin(run, fetch, *, pinned_digest=None):
    sha = run["head_sha"]
    url = f"{RUN_URL}/{run['id']}/attempts/{run['run_attempt']}"
    # The short SHA tag locates the index. Validate the immutable manifests and
    # their per-platform build provenance before proposing its digest.
    body = fetch("manifests", pinned_digest or "sha-" + sha[:7])
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    rows = registry._index(body, pinned_digest or digest)

    def read(kind, descriptor):
        expected = registry._descriptor_digest(descriptor)
        return registry._checked_json(fetch(kind, expected), expected, descriptor["size"])

    for row in rows:
        if row["platform"].get("os") != "linux":
            continue
        child = read("manifests", row)
        config = read("blobs", child["config"])
        labels = config["config"]["Labels"]
        if (config["os"] != "linux" or config["architecture"] != row["platform"]["architecture"] or
                labels.get("org.opencontainers.image.revision") != sha or
                labels.get("org.opencontainers.image.source") != f"https://github.com/{REPOSITORY}"):
            raise ValueError("SigNoz image identity differs from the upstream workflow source")

        attestations = [item for item in rows if
                        item.get("annotations", {}).get("vnd.docker.reference.type") == "attestation-manifest" and
                        item["annotations"].get("vnd.docker.reference.digest") == row["digest"]]
        if len(attestations) != 1:
            raise ValueError("expected one build attestation per Linux image")
        layers = [layer for layer in read("manifests", attestations[0])["layers"]
                  if layer.get("annotations", {}).get("in-toto.io/predicate-type") == SLSA]
        if len(layers) != 1:
            raise ValueError("expected one SLSA provenance statement per Linux image")
        statement = read("blobs", layers[0])
        predicate = statement["predicate"]
        params = predicate["buildDefinition"]["internalParameters"]
        if (statement["predicateType"] != SLSA or
                [s["digest"].get("sha256") for s in statement["subject"]] != [row["digest"].split(":")[1]] or
                predicate["runDetails"]["builder"]["id"] != url or
                params.get("github_workflow_ref") != f"{REPOSITORY}/{WORKFLOW}@{params['github_ref']}" or
                params.get("github_workflow_sha") != sha or params.get("github_event_name") != run["event"]):
            raise ValueError("SigNoz provenance differs from the successful workflow attempt")
    return {"image": f"{IMAGE}@{digest}", "source_sha": sha, "build_run": url}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=LOCK)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="update the local lock after verification")
    mode.add_argument("--verify", action="store_true", help="verify the exact build already in the lock")
    args = parser.parse_args()
    lock = json.loads(args.lock.read_text())
    if args.verify:
        pin = lock["signoz"]
        run_id, attempt = build_identity(pin["build_run"])
        run = upstream_api(f"actions/runs/{run_id}/attempts/{attempt}")
        match = re.fullmatch(re.escape(IMAGE) + r"@(sha256:[a-f0-9]{64})", pin["image"])
        if (not match or (run["id"], run["run_attempt"]) != (run_id, attempt)
                or not published_image(run, upstream_api)
                or verified_pin(run, registry._anonymous_reader(IMAGE), pinned_digest=match[1]) != pin):
            raise ValueError("dependency lock differs from the published upstream build")
        print(f"Verified {pin['image']} against {pin['build_run']}")
        return
    run = newest_build(lock["signoz"]["build_run"], upstream_api)
    if not run:
        print("No newer published SigNoz build.")
        return
    pin = verified_pin(run, registry._anonymous_reader(IMAGE))
    print(json.dumps(pin, indent=2))
    if args.write:
        lock["signoz"] = pin
        args.lock.write_text(json.dumps(lock, indent=2) + "\n")
        if output := os.environ.get("GITHUB_OUTPUT"):
            with open(output, "a") as stream:
                print(f"build={run['id']}-{run['run_attempt']}", f"source={pin['source_sha']}",
                      f"image={pin['image']}", f"url={pin['build_run']}", sep="\n", file=stream)


if __name__ == "__main__":
    main()
