#!/usr/bin/env python3
"""Build the current gateway/backend and layered frontend, and prove one authenticated trace reaches its project."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DOMAIN_BASELINE = ROOT / "deploy" / "config" / "collector-smoke.json"
VERSION_FILE = ROOT / "VERSION"
DEPLOY_TESTS = ROOT / "deploy" / "tests"
if str(DEPLOY_TESTS) not in sys.path:
    sys.path.insert(0, str(DEPLOY_TESTS))

import seekdb_deploy_smoke as deploy_smoke


DIGEST_REF = re.compile(r"(?P<repo>[a-z0-9][a-z0-9./_-]*)@sha256:[a-f0-9]{64}\Z")
SHA256 = re.compile(r"sha256:[a-f0-9]{64}\Z")
RELEASE = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")
CHANNEL_VERSION = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?:[-+].*)?\Z")
BASELINE_SERVICE_REPOS = {
    "signoz": "ghcr.io/antgroup/ai-vision/data-backend",
    "agentlens": "ghcr.io/antgroup/ai-vision/diagnosis",
    "frontend": "ghcr.io/antgroup/ai-vision/frontend",
}
LOCAL_IMAGE_BUILDS = {
    "gateway": {
        "context": "antcollector",
        "dockerfile": None,
    },
    "backend": {
        "context": "ai-vision",
        "dockerfile": "ai-vision/aivision-py-be/Dockerfile",
    },
}
TARGET_PLATFORM = "linux/amd64"
REVISION_LABEL = "org.opencontainers.image.revision"
FRONTEND_TEMPLATE_RELATIVE = Path("ai-vision") / "vfe" / "docker" / "nginx.conf.template"
PLATFORM_ALIASES = {
    "linux/aarch64": "linux/arm64",
    "linux/x86_64": "linux/amd64",
}


def normalize_platform(value):
    platform = (value or "").strip()
    return PLATFORM_ALIASES.get(platform, platform)


def load_baseline(path=DOMAIN_BASELINE, *, version_path=VERSION_FILE):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != {
        "schema_version", "baseline_release", "database", "services"
    }:
        raise ValueError("collector smoke baseline must contain the expected top-level fields")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("unsupported collector smoke baseline schema")
    if not isinstance(data["baseline_release"], str) or not RELEASE.fullmatch(data["baseline_release"]):
        raise ValueError("collector smoke baseline must name a published release tag")
    version_text = Path(version_path).read_text(encoding="utf-8").strip()
    current = CHANNEL_VERSION.fullmatch(version_text)
    if current is None:
        raise ValueError("VERSION must start with a semantic version")
    baseline_version = tuple(int(part) for part in RELEASE.fullmatch(data["baseline_release"]).groups())
    if baseline_version > tuple(int(part) for part in current.groups()):
        raise ValueError("collector smoke baseline cannot be newer than VERSION")
    database = data["database"]
    if not isinstance(database, str) or not re.fullmatch(
            r"oceanbase/seekdb@sha256:[a-f0-9]{64}", database):
        raise ValueError("collector smoke database must be a digest-pinned seekdb image")
    services = data["services"]
    if not isinstance(services, dict) or set(services) != set(BASELINE_SERVICE_REPOS):
        raise ValueError("collector smoke baseline must pin every unchanged platform service")
    for key, repository in BASELINE_SERVICE_REPOS.items():
        reference = services[key]
        match = DIGEST_REF.fullmatch(reference) if isinstance(reference, str) else None
        if not match or match.group("repo") != repository:
            raise ValueError(f"collector smoke {key} must use {repository} with a sha256 digest")
    return data


def docker_server_platform():
    return normalize_platform(subprocess.check_output(
        ["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"],
        text=True,
        timeout=30,
    ))


def git_commit(repo):
    return subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, timeout=30
    ).strip()


def inspect_image(reference):
    result = subprocess.run(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{.Id}}\t{{.Os}}/{{.Architecture}}\t{{json .Config.Labels}}",
            reference,
        ],
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"cannot inspect image: {reference}")
    rows = result.stdout.strip().splitlines()
    if len(rows) != 1:
        raise RuntimeError(f"unexpected image inspection output for {reference}")
    fields = rows[0].split("\t", 2)
    if len(fields) != 3:
        raise RuntimeError(f"incomplete image inspection output for {reference}")
    image_id, platform, raw_labels = fields
    platform = normalize_platform(platform)
    if not SHA256.fullmatch(image_id):
        raise RuntimeError(f"image inspection returned an invalid identity for {reference}")
    try:
        labels = json.loads(raw_labels) if raw_labels and raw_labels != "null" else {}
    except ValueError as error:
        raise RuntimeError(f"image inspection returned invalid labels for {reference}") from error
    if not isinstance(labels, dict):
        raise RuntimeError(f"image inspection returned invalid labels for {reference}")
    return {"id": image_id, "platform": platform, "labels": labels}


def ensure_image(reference):
    try:
        measured = inspect_image(reference)
    except RuntimeError:
        measured = None
    if measured is None or measured["platform"] != TARGET_PLATFORM:
        subprocess.run(
            ["docker", "pull", "--platform", TARGET_PLATFORM, reference],
            text=True,
            timeout=900,
            check=True,
        )
        measured = inspect_image(reference)
    if measured["platform"] != TARGET_PLATFORM:
        raise RuntimeError(
            f"image {reference} has platform {measured['platform']}, expected {TARGET_PLATFORM}"
        )
    return measured["id"]


def build_local_image(repo, image, source_sha, *, component):
    if component not in LOCAL_IMAGE_BUILDS:
        raise ValueError(f"unsupported local image component: {component}")
    spec = LOCAL_IMAGE_BUILDS[component]
    command = [
        "docker",
        "build",
        "--platform",
        TARGET_PLATFORM,
        "--label",
        f"{REVISION_LABEL}={source_sha}",
    ]
    if spec["dockerfile"] is not None:
        command.extend(["-f", spec["dockerfile"]])
    command.extend(["-t", image, spec["context"]])
    subprocess.run(
        command,
        cwd=repo,
        timeout=900,
        check=True,
    )


def resolve_local_image(repo, image, source_sha, *, component, reuse_image=False):
    if not reuse_image:
        build_local_image(repo, image, source_sha, component=component)
    return validate_local_image(image, source_sha, component=component)


def validate_local_image(image, source_sha, *, component):
    measured = inspect_image(image)
    if measured["platform"] != TARGET_PLATFORM:
        raise RuntimeError(
            f"{component} image has platform {measured['platform']}, expected {TARGET_PLATFORM}"
        )
    revision = measured["labels"].get(REVISION_LABEL)
    if revision != source_sha:
        raise RuntimeError(
            f"{component} image revision does not match the tested checkout"
        )
    return measured["id"]


def build_frontend_image(repo, image, base_reference, source_sha, *, runtime_base):
    repo = Path(repo).resolve()
    runtime_base = Path(runtime_base).resolve()
    template_path = repo / FRONTEND_TEMPLATE_RELATIVE
    if not template_path.is_file():
        raise RuntimeError(
            f"current frontend nginx template is missing: {FRONTEND_TEMPLATE_RELATIVE}"
        )
    if not runtime_base.is_dir():
        raise ValueError("--runtime-base must be an existing directory")
    with tempfile.TemporaryDirectory(
        prefix="collector-smoke-frontend-", dir=runtime_base
    ) as temporary:
        context = Path(temporary)
        (context / "nginx.conf.template").write_bytes(template_path.read_bytes())
        dockerfile = context / "Dockerfile"
        dockerfile.write_bytes(
            (
                f"FROM {base_reference}\n"
                "COPY nginx.conf.template /etc/nginx/templates/default.conf.template\n"
            ).encode("utf-8")
        )
        subprocess.run(
            [
                "docker",
                "build",
                "--platform",
                TARGET_PLATFORM,
                "--label",
                f"{REVISION_LABEL}={source_sha}",
                "-f",
                str(dockerfile),
                "-t",
                image,
                str(context),
            ],
            timeout=900,
            check=True,
        )


def resolve_frontend_image(repo, image, base_reference, source_sha, *, runtime_base):
    build_frontend_image(
        repo,
        image,
        base_reference,
        source_sha,
        runtime_base=runtime_base,
    )
    return validate_local_image(image, source_sha, component="frontend")


def build_cli(repo, output):
    subprocess.run(
        ["go", "build", "-mod=vendor", "-o", str(output), "."],
        cwd=repo / "aivision-cli",
        timeout=300,
        check=True,
    )


def write_evidence(
    out,
    gateway_image,
    gateway_id,
    backend_image,
    backend_id,
    source_sha,
    baseline,
    status,
    *,
    frontend_image=None,
    frontend_id=None,
    frontend_template_sha256=None,
    reuse_image=False,
    error=None,
):
    summary_path = out / "summary.json"
    summary = {"status": "failed"}
    if summary_path.is_file():
        try:
            existing = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                summary = existing
        except (OSError, ValueError):
            pass
    summary.setdefault("status", "failed")
    if summary["status"] != "passed":
        if error:
            summary["collector_smoke_error"] = error
        elif "error" not in summary and "collector_smoke_error" not in summary:
            summary["collector_smoke_error"] = (
                f"collector deployment smoke failed with status {status}"
            )
    collector = {
        "gateway_image": gateway_image,
        "gateway_image_id": gateway_id,
        "backend_image": backend_image,
        "backend_image_id": backend_id,
        "frontend_image": frontend_image,
        "frontend_image_id": frontend_id,
        "frontend_template_sha256": frontend_template_sha256,
        "platform": TARGET_PLATFORM,
        "source_sha": source_sha,
        "reuse_existing_image": reuse_image,
    }
    if baseline is not None:
        collector.update(
            {
                "baseline_release": baseline["baseline_release"],
                "baseline_database": baseline["database"],
                "baseline_services": baseline["services"],
            }
        )
    summary["collector"] = collector
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return status


def run_smoke(
    repo,
    gateway_image,
    backend_image,
    out,
    runtime_base,
    baseline_path=DOMAIN_BASELINE,
    *,
    reuse_image=False,
    frontend_image=None,
):
    repo = Path(repo).resolve()
    runtime_base = Path(runtime_base).resolve()
    out = Path(out).resolve()
    if not runtime_base.is_dir():
        raise ValueError("--runtime-base must be an existing directory")
    if not repo.is_dir():
        raise ValueError("--repo must be an existing directory")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("--out must be empty")
    status, error_text = 1, None
    baseline = None
    source_sha = None
    gateway_id = None
    backend_id = None
    frontend_id = None
    frontend_template_sha256 = None
    try:
        measured_platform = docker_server_platform()
        if measured_platform != TARGET_PLATFORM:
            raise ValueError(
                "collector project smoke requires a native "
                f"{TARGET_PLATFORM} Docker server, got {measured_platform}"
            )
        baseline = load_baseline(baseline_path, version_path=repo / "VERSION")
        source_sha = git_commit(repo)
        frontend_image = frontend_image or (
            f"aivision-collector-smoke-frontend:{source_sha}"
        )
        template_path = repo / FRONTEND_TEMPLATE_RELATIVE
        if not template_path.is_file():
            raise RuntimeError(
                "current frontend nginx template is missing: "
                f"{FRONTEND_TEMPLATE_RELATIVE}"
            )
        frontend_template_sha256 = hashlib.sha256(
            template_path.read_bytes()
        ).hexdigest()
        gateway_id = resolve_local_image(
            repo,
            gateway_image,
            source_sha,
            component="gateway",
            reuse_image=reuse_image,
        )
        backend_id = resolve_local_image(
            repo,
            backend_image,
            source_sha,
            component="backend",
            reuse_image=reuse_image,
        )
        component_refs = {
            "database": baseline["database"],
            "data-backend": baseline["services"]["signoz"],
            "ingest-gateway": gateway_image,
            "backend": backend_image,
            "diagnosis": baseline["services"]["agentlens"],
            "frontend": baseline["services"]["frontend"],
        }
        if set(component_refs) != set(deploy_smoke.COMPONENTS):
            raise RuntimeError(
                "collector smoke component inventory does not match the deployment harness"
            )
        local_ids = {"ingest-gateway": gateway_id, "backend": backend_id}
        expected_ids = {}
        for component in deploy_smoke.COMPONENTS:
            if component in local_ids:
                expected_ids[component] = local_ids[component]
            else:
                expected_ids[component] = ensure_image(component_refs[component])
        frontend_id = resolve_frontend_image(
            repo,
            frontend_image,
            baseline["services"]["frontend"],
            source_sha,
            runtime_base=runtime_base,
        )
        expected_ids["frontend"] = frontend_id
        refs = {
            "database": baseline["database"],
            "signoz": baseline["services"]["signoz"],
            "gateway": gateway_image,
            "backend": backend_image,
            "agentlens": baseline["services"]["agentlens"],
            "frontend": frontend_image,
        }
        with tempfile.TemporaryDirectory(prefix="collector-smoke-cli-", dir=runtime_base) as temporary:
            cli = Path(temporary) / "aiv"
            build_cli(repo, cli)
            result = deploy_smoke.main(
                [
                    "--out",
                    str(out),
                    "--runtime-base",
                    str(runtime_base),
                    "--aiv",
                    str(cli),
                    "--require-backend-otlp",
                    "--verify-ingest-identity",
                    "--backend",
                    "seekdb",
                ],
                local_images=(refs, expected_ids),
            )
            status = 0 if result == 0 else 1
    except SystemExit as error:
        error_text = f"deployment harness exited with status {error.code}"
    except Exception as error:
        error_text = f"{type(error).__name__}: {error}"
    return write_evidence(
        out,
        gateway_image,
        gateway_id,
        backend_image,
        backend_id,
        source_sha,
        baseline,
        status,
        frontend_image=frontend_image,
        frontend_id=frontend_id,
        frontend_template_sha256=frontend_template_sha256,
        reuse_image=reuse_image,
        error=error_text,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--gateway-image", required=True)
    parser.add_argument("--backend-image", required=True)
    parser.add_argument(
        "--frontend-image",
        help="tag for the current-template frontend image built on the pinned baseline",
    )
    parser.add_argument(
        "--reuse-image",
        action="store_true",
        help="reuse the supplied gateway and backend images after verifying revision and platform",
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--runtime-base", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--baseline", type=Path, default=DOMAIN_BASELINE)
    args = parser.parse_args(argv)
    try:
        return run_smoke(
            args.repo,
            args.gateway_image,
            args.backend_image,
            args.out,
            args.runtime_base,
            args.baseline,
            reuse_image=args.reuse_image,
            frontend_image=args.frontend_image,
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Collector deployment smoke failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
