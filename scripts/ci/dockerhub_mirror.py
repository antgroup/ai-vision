#!/usr/bin/env python3
"""Mirror one published AI Vision release, preserving all platform manifests."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
from runpy import run_path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from public_registry import _checked_json, _descriptor_digest, _index, _read, _referrers, MANIFEST_TYPES

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy/scripts"))
from image_source import DOCKERHUB_NAMESPACE, GHCR, ROLES, image_pins, registry_root

INSTALLER = run_path(str(ROOT / "deploy/all-in-one/install-all-in-one.py"))
ARCHES = ("amd64", "arm64")
SMOKE_KEYS = {"aivision-fe": "frontend", "aivision-be": "backend", "antcollector-gw": "gateway",
              "agentlens": "agentlens", "signoz-ob": "signoz"}


def regctl(*args, missing=False):
    result = subprocess.run(["regctl", *args], capture_output=True, timeout=3600)
    if result.returncode:
        if missing and re.search(rb"\b(404|not found|manifest unknown)\b", result.stderr, re.I):
            return None
        raise ValueError(f"regctl {args[0]} {args[1]} failed (exit {result.returncode}).")
    return result.stdout


def digest(body):
    return "sha256:" + hashlib.sha256(body).hexdigest()


def load_release(directory, tag=None):
    manifests = {}
    for arch in ARCHES:
        manifests[arch], _ = INSTALLER["preview_manifest"](directory, tag, f"linux/{arch}")
    product = json.loads((directory / "release-manifest.json").read_text())
    image_pins(product)
    identity = {key: product[key] for key in INSTALLER["SOURCE_KEYS"]}
    if not product.get("personal_edition") or any(
        row["release_tag"] != product["release_tag"] or row["source_candidate"] != identity
        for row in manifests.values()
    ):
        raise ValueError("Select a published version with both All-in-One architectures.")
    return product, manifests


def prepare(directory, tag):
    if not INSTALLER["PRODUCT_TAG"].fullmatch(tag):
        raise ValueError("Use an exact versioned release tag; floating aliases are not accepted.")
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        raise ValueError("Use a new empty release directory.")
    product, manifests = load_release(directory, tag)
    names = {"install-all-in-one.py", "sample-trace.py"}
    names.update(row["agent_cli"]["archive"] for row in manifests.values())
    for name in sorted(names):
        INSTALLER["download"](directory, tag, name)
        INSTALLER["verify_file"](directory / name, INSTALLER["sum_for"](directory, name))
    return product


def verify_aio(reference, manifests):
    body = regctl("manifest", "get", reference, "--format", "raw-body")
    index = _index(body, digest(body))
    repository = reference.split("@")[0].split(":")[0]
    found = set()
    for row in index:
        platform = row.get("platform", {})
        arch = platform.get("architecture")
        if platform.get("os") != "linux" or arch not in ARCHES:
            continue
        if arch in found:
            raise ValueError("Duplicate All-in-One platform descriptor.")
        found.add(arch)
        child_digest = _descriptor_digest(row)
        child = _checked_json(regctl("manifest", "get", repository + "@" + child_digest,
                                    "--format", "raw-body"), child_digest, row["size"])
        if child["config"]["digest"] != manifests[arch]["image_id"]:
            raise ValueError(f"All-in-One {arch} config differs from the published Release.")
    if found != set(ARCHES):
        raise ValueError("All-in-One must include both native Linux architectures.")
    return repository + "@" + digest(body)


def bootstrap(directory):
    """Import verified released image bytes; never rebuild or replace an existing version."""
    product, manifests = load_release(directory)
    tag = product["product_version"]
    repository = GHCR + "/all-in-one"
    destination = repository + ":" + tag
    if regctl("manifest", "head", destination, missing=True) is not None:
        return verify_aio(destination, manifests)
    children = []
    for arch, manifest in manifests.items():
        with TemporaryDirectory(prefix="aio-import-", dir=directory) as temporary:
            work = Path(temporary)
            archive = manifest["archive"]
            INSTALLER["download"](work, product["release_tag"], archive)
            INSTALLER["verify_file"](work / archive, manifest["archive_sha256"], manifest["archive_bytes"])
            tar = work / "image.tar"
            with gzip.open(work / archive, "rb") as source, tar.open("wb") as target:
                shutil.copyfileobj(source, target)
            INSTALLER["verify_file"](tar, manifest["tar_sha256"])
            with tar.open("rb") as stream:
                if not INSTALLER["saved_image_matches"](stream, manifest["image_id"], manifest["platform"]):
                    raise ValueError("Released archive has a different image config or platform.")
            staging = f"{repository}:mirror-{tag}-{arch}"
            regctl("image", "import", staging, str(tar))
            child = regctl("manifest", "get", staging, "--format", "raw-body")
            children.append(repository + "@" + digest(child))
    candidate = repository + ":mirror-" + tag
    regctl("index", "create", candidate, "--ref", children[0], "--ref", children[1])
    pinned = verify_aio(candidate, manifests)
    # A concurrent external writer must not be overwritten with different bytes.
    existing = regctl("manifest", "head", destination, missing=True)
    if existing is not None and existing.decode().strip() != pinned.split("@")[1]:
        raise ValueError("The All-in-One version tag already identifies different bytes.")
    regctl("image", "copy", "--force-recursive", pinned, destination)
    return verify_aio(destination, manifests)


def anonymous_reader(repository):
    path = repository.removeprefix("docker.io/")
    query = urlencode({"service": "registry.docker.io", "scope": f"repository:{path}:pull"})
    token = json.loads(_read("https://auth.docker.io/token?" + query, accept="application/json"))["token"]

    def fetch(kind, selector):
        return _read(f"https://registry-1.docker.io/v2/{path}/{kind}/{selector}", token=token,
                     accept=MANIFEST_TYPES if kind == "manifests" else "application/octet-stream")
    return fetch


def verify_public(reference):
    repository, expected = reference.split("@")
    fetch = anonymous_reader(repository)
    for row in _index(fetch("manifests", expected), expected):
        child_digest = _descriptor_digest(row)
        child = _checked_json(fetch("manifests", child_digest), child_digest, row["size"])
        config = child["config"]
        _checked_json(fetch("blobs", _descriptor_digest(config)), config["digest"], config["size"])


def copy_release(directory, namespace):
    product, manifests = load_release(directory)
    version = product["product_version"]
    source = {ROLES[name][0]: ref for name, ref in product["images"].items()}
    source["all-in-one"] = verify_aio(GHCR + "/all-in-one:" + version, manifests)
    target_root = registry_root("dockerhub", namespace)
    plan = []
    # Check all six inputs and immutable target tags before the first Docker Hub write.
    for role, reference in source.items():
        expected = reference.split("@")[1]
        original = regctl("manifest", "get", reference, "--format", "raw-body")
        descriptors = _index(original, expected)
        destination = f"{target_root}/{role}:{version}"
        existing = regctl("manifest", "head", destination, missing=True)
        if existing is not None and existing.decode().strip() != expected:
            raise ValueError(f"Refusing to overwrite different bytes at {destination}.")
        plan.append((reference, destination, original, [expected, *(_descriptor_digest(row) for row in descriptors)]))
    records = []
    for reference, destination, original, subjects in plan:
        source_repo, expected = reference.split("@")
        target_repo = destination.rsplit(":", 1)[0]
        referrers = _referrers(source_repo, subjects)
        regctl("image", "copy", "--force-recursive", "--referrers", "--digest-tags", reference, destination)
        if regctl("manifest", "get", destination, "--format", "raw-body") != original:
            raise ValueError(f"Mirror changed the index at {destination}.")
        copied_referrers = _referrers(target_repo, subjects)
        if any(referrers[subject] - copied_referrers[subject] for subject in subjects):
            raise ValueError(f"Mirror is missing OCI referrers at {destination}.")
        pinned = target_repo + "@" + expected
        verify_public(pinned)
        records.append({"source": reference, "target": pinned, "tag": destination})
    pins = image_pins(product, "dockerhub", namespace)
    return {"schema_version": 1, "status": "copied", "release_tag": product["release_tag"],
            "source_sha": product["source_sha"], "source_build_id": product["build_id"],
            "smoke_status": "not-run", "images": records,
            "deployment_images": {SMOKE_KEYS[key]: ref for key, ref in pins.items()},
            "all_in_one": f"{target_root}/all-in-one@{source['all-in-one'].split('@')[1]}"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "bootstrap", "copy"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--release-tag")
    parser.add_argument("--dockerhub-namespace", default=DOCKERHUB_NAMESPACE)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.release_tag:
            parser.error("prepare requires --release-tag")
        prepare(args.directory, args.release_tag)
    else:
        if os.environ.get("GITHUB_REPOSITORY") != "antgroup/ai-vision":
            parser.error("Registry writes must run in the official antgroup/ai-vision workflow.")
        if args.command == "bootstrap":
            print(bootstrap(args.directory))
        else:
            if not args.receipt:
                parser.error("copy requires --receipt")
            result = copy_release(args.directory, args.dockerhub_namespace)
            with args.receipt.open("x", encoding="utf-8") as stream:
                json.dump(result, stream, indent=2)
                stream.write("\n")


if __name__ == "__main__":
    main()
