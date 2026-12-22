#!/usr/bin/env python3
"""Select a registry without changing the verified release's image digests."""

import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen


GHCR = "ghcr.io/antgroup/ai-vision"
DOCKERHUB_NAMESPACE = "antaivision"
INDEX_TYPES = ("application/vnd.oci.image.index.v1+json",
               "application/vnd.docker.distribution.manifest.list.v2+json")
ROLES = {
    "aivision-fe": ("frontend", "FE_IMAGE", "FRONTEND_IMAGE"),
    "aivision-be": ("backend", "BE_IMAGE", "BACKEND_IMAGE"),
    "antcollector-gw": ("ingest-gateway", "GATEWAY_IMAGE", "INGEST_GATEWAY_IMAGE"),
    "agentlens": ("diagnosis", "AGENTLENS_IMAGE", "DIAGNOSIS_IMAGE"),
    "signoz-ob": ("data-backend", "SIGNOZ_IMAGE", "DATA_BACKEND_IMAGE"),
}


def registry_root(source, namespace=DOCKERHUB_NAMESPACE):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{2,29}", namespace):
        raise ValueError("Invalid Docker Hub namespace.")
    if source == "ghcr":
        return GHCR
    if source == "dockerhub":
        return f"docker.io/{namespace}"
    raise ValueError("Choose dockerhub or ghcr.")


def image_pins(manifest, source="dockerhub", namespace=DOCKERHUB_NAMESPACE):
    root = registry_root(source, namespace)
    images = manifest.get("images", {})
    if manifest.get("source_repository") != "antgroup/ai-vision" or set(images) != set(ROLES):
        raise ValueError("Expected an official release with exactly five service images.")
    result = {}
    for component, (role, _, _) in ROLES.items():
        ref = images[component]
        if not isinstance(ref, str) or not re.fullmatch(re.escape(f"{GHCR}/{role}") + r"@sha256:[a-f0-9]{64}", ref):
            raise ValueError(f"Invalid official image pin for {component}.")
        result[component] = f"{root}/{role}@{ref.split('@')[1]}"
    return result


def image_vars(manifest, source="dockerhub", namespace=DOCKERHUB_NAMESPACE):
    pins = image_pins(manifest, source, namespace)
    # Both spellings prevent a saved role alias from overriding the selected source.
    return {key: pins[component] for component, (_, legacy, role) in ROLES.items() for key in (legacy, role)}


def check_public_pin(ref):
    registry, repo = ref.split("/", 1)
    path, digest = repo.split("@")
    if registry == "ghcr.io":
        host, auth, service = "ghcr.io", "ghcr.io", "ghcr.io"
    else:
        host, auth, service = "registry-1.docker.io", "auth.docker.io", "registry.docker.io"
    query = urlencode({"service": service, "scope": f"repository:{path}:pull"})
    with urlopen(f"https://{auth}/token?{query}", timeout=30) as response:
        token = json.load(response)["token"]
    request = Request(f"https://{host}/v2/{path}/manifests/{digest}", headers={"Accept": ", ".join(INDEX_TYPES)})
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    limit = 8 * 1024 * 1024
    with urlopen(request, timeout=30) as response:
        body = response.read(limit + 1)
    if len(body) > limit or "sha256:" + hashlib.sha256(body).hexdigest() != digest:
        raise ValueError("Registry index does not match the release digest.")
    if json.loads(body).get("mediaType") not in INDEX_TYPES:
        raise ValueError("The release digest does not identify a multi-platform index.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True, help="Previously checksum-verified release-manifest.json.")
    parser.add_argument("--source", choices=("dockerhub", "ghcr"), default="dockerhub")
    parser.add_argument("--dockerhub-namespace", default=DOCKERHUB_NAMESPACE)
    parser.add_argument("--check", action="store_true", help="Check anonymous access to every selected digest before writing output.")
    parser.add_argument("--output", type=Path, help="Write a new JSON mapping (also valid YAML); never overwrite private vars.")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    values = image_vars(manifest, args.source, args.dockerhub_namespace)
    if args.check:
        for ref in sorted(set(values.values())):
            try:
                check_public_pin(ref)
            except (OSError, KeyError, ValueError) as error:
                parser.exit(1, f"Could not verify public image {ref}: {error}\n")
    payload = json.dumps(values, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(payload)
        args.output.chmod(0o600)
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
