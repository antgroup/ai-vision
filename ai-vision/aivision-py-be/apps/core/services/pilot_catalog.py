"""Read Agent definitions from the published LoongSuite Pilot package as data."""

import hashlib
import io
import json
import re
import tarfile
from pathlib import Path

import requests

from ..models import PlatformConfig


STATE_CODE = "loongsuite-pilot-catalog"
REPOSITORY = "alibaba/loongsuite-pilot"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
RELEASE_API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
PACKAGE_NAME = "loongsuite-pilot.tar.gz"
RELEASE_TAG = re.compile(r"v?(\d+\.\d+\.\d+)")
MAX_PACKAGE_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_DEFINITION_BYTES = 128 * 1024
AGENT_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CLI_COMMAND = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
DEFINITION_PATH = re.compile(r"(?:loongsuite-pilot/)?agents\.d/([a-z0-9-]+)\.json")
PLATFORMS = {"darwin": "macos", "linux": "linux", "win32": "windows"}
# These installer identities share another Agent's configuration gate.
SHARED_CONFIG_IDS = {"cursor-cli", "qoder-jetbrains"}
SHARED_CLIENT_PROJECTS = {"cursor-cli": "cursor", "qoder-jetbrains": "qoder"}
SUPPORT_CODE = "loongsuite-pilot-support"
SUPPORT_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/main/docs/agent-platform-support.json"
MIN_SUPPORT_RATIO = 0.5


def validate_support(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty Pilot support matrix")
    clients = set()
    result = []
    for row in rows:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(key), str) and row[key].strip() for key in ("client", "id")
        ):
            raise ValueError("Invalid Pilot client")
        if row["client"] in clients or any(
            row.get(key) not in ("supported", "unsupported", "unverified") for key in PLATFORMS
        ):
            raise ValueError("Duplicate client or invalid Pilot platform status")
        clients.add(row["client"])
        result.append({key: row[key] for key in ("client", "id", *PLATFORMS)})
    return result


def refresh_support():
    with requests.get(SUPPORT_URL, timeout=(5, 15), stream=True) as response:
        response.raise_for_status()
        payload = bytearray()
        for chunk in response.iter_content(16384):
            payload.extend(chunk)
            if len(payload) > 512 * 1024:
                raise ValueError("Pilot support matrix too large")
    rows = validate_support(json.loads(payload))
    baseline = platform_support()["rows"]
    if baseline and len(rows) < len(baseline) * MIN_SUPPORT_RATIO:
        raise ValueError(
            f"Pilot support matrix shrank from {len(baseline)} to {len(rows)} clients"
        )
    previous, _ = stored_support()
    if isinstance(previous, list):
        rows = retain_support_rows(rows, previous)
    PlatformConfig.objects.update_or_create(
        platform_code=SUPPORT_CODE,
        defaults={"platform_name": "LoongSuite Pilot platform support", "config": {"rows": rows}},
    )


def bundled_support():
    snapshot = Path(__file__).with_name("agent-platform-support.json")
    return validate_support(json.loads(snapshot.read_bytes()))


def snapshot_support():
    """Regenerate the offline snapshot from the last validated matrix."""
    rows, _ = stored_support()
    snapshot = Path(__file__).with_name("agent-platform-support.json")
    snapshot.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n")
    return len(rows)


def install_platforms(rows):
    result = {}
    for row in rows:
        agent_id = row["id"]
        if agent_id == "codebuddy-ide" and row["client"] == "CodeBuddy IDE (International)":
            agent_id = "codebuddy-ide-intl"
        agent_id = SHARED_CLIENT_PROJECTS.get(agent_id, agent_id)
        supported = {name for key, name in PLATFORMS.items() if row[key] == "supported"}
        result.setdefault(agent_id, set()).update(supported)
    return {
        agent_id: [name for name in PLATFORMS.values() if name in supported]
        for agent_id, supported in result.items()
    }


def retain_support_rows(rows, fallback):
    known = {row["client"] for row in rows}
    result = list(rows)
    validated = []
    for candidate in fallback:
        if not isinstance(candidate, dict):
            continue
        try:
            row = validate_support([candidate])[0]
        except ValueError:
            continue
        validated.append(row)
    new_counts = {}
    for row in rows:
        new_counts[row["id"]] = new_counts.get(row["id"], 0) + 1
    fallback_counts = {}
    for row in validated:
        fallback_counts[row["id"]] = fallback_counts.get(row["id"], 0) + 1
    for row in validated:
        client = row["client"]
        if client in known:
            continue
        if new_counts.get(row["id"], 0) >= fallback_counts[row["id"]]:
            continue
        result.append(row)
        known.add(client)
    return result


def stored_support():
    state = PlatformConfig.objects.filter(platform_code=SUPPORT_CODE).first()
    if state and (state.config or {}).get("rows"):
        rows = state.config["rows"]
        if isinstance(rows, list):
            rows = retain_support_rows(rows, bundled_support())
        return rows, state.gmt_modified.isoformat()
    return bundled_support(), None


def apply_release_support(rows, definitions):
    if not isinstance(definitions, dict):
        return [dict(row) for row in rows]
    result = []
    for row in rows:
        restricted = dict(row)
        definition = definitions.get(row["id"])
        release_platforms = (
            definition.get("platforms") if isinstance(definition, dict) else None
        )
        if isinstance(release_platforms, list):
            allowed = set(release_platforms)
            for key, platform in PLATFORMS.items():
                if restricted[key] == "supported" and platform not in allowed:
                    restricted[key] = "unsupported"
        result.append(restricted)
    return result


def platform_support():
    rows, updated_at = stored_support()
    definitions = catalog_state().get("definitions", {})
    return {
        "rows": apply_release_support(rows, definitions),
        "updated_at": updated_at,
    }


def catalog_state():
    return PlatformConfig.objects.filter(
        platform_code=STATE_CODE,
    ).values_list("config", flat=True).first() or {}


def latest_release():
    response = requests.get(RELEASE_API_URL, timeout=(5, 10))
    response.raise_for_status()
    release = response.json()
    if release.get("draft") or release.get("prerelease"):
        raise ValueError("GitHub returned a non-stable Pilot release")
    asset = next((asset for asset in release["assets"] if asset["name"] == PACKAGE_NAME), None)
    digest = asset.get("digest") if asset else None
    if not digest or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("The latest GitHub Pilot release has no install archive with a SHA-256 digest")
    return release["tag_name"], digest.removeprefix("sha256:")


def download_catalog(previous):
    tag, expected_digest = latest_release()
    match = RELEASE_TAG.fullmatch(tag)
    if not match:
        raise ValueError(f"Unexpected GitHub Pilot release tag: {tag}")
    version = match[1]
    installed = previous.get("version")
    if installed and tuple(map(int, version.split("."))) <= tuple(map(int, installed.split("."))):
        return None

    url = f"{RELEASES_URL}/download/{tag}/{PACKAGE_NAME}"
    return download_package(url, version, expected_digest)


def download_package(url, version, expected_digest):
    package = io.BytesIO()
    digest = hashlib.sha256()
    with requests.get(url, timeout=(5, 15), stream=True) as response:
        response.raise_for_status()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if package.tell() + len(chunk) > MAX_PACKAGE_BYTES:
                raise ValueError("Pilot release package is too large")
            package.write(chunk)
            digest.update(chunk)
    if digest.hexdigest() != expected_digest:
        raise ValueError("Pilot package SHA-256 does not match the GitHub release")
    package.seek(0)
    package_version, definitions = read_package(package)
    if package_version != version:
        raise ValueError("Pilot package version does not match the GitHub release tag")
    return {
        "version": version,
        "sha256": digest.hexdigest(),
        "definitions": definitions,
    }


def read_package(package):
    definitions = {}
    version = None
    expanded_size = 0
    with tarfile.open(fileobj=package, mode="r|gz") as archive:
        for member in archive:
            expanded_size += member.size + 512
            if expanded_size > MAX_ARCHIVE_BYTES:
                raise ValueError("Pilot release archive is too large")
            member_name = member.name.removeprefix("./")
            if member_name in ("package.json", "loongsuite-pilot/package.json"):
                manifest = read_json_member(archive, member)
                version = manifest.get("version")
                if manifest.get("name") != "loongsuite-pilot" or not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
                    raise ValueError("invalid Pilot release package metadata")
                continue
            match = DEFINITION_PATH.fullmatch(member_name)
            if not match:
                continue
            agent_id = match[1]
            if agent_id in definitions:
                raise ValueError(f"duplicate Pilot definition: {agent_id}")
            definition = read_json_member(archive, member)
            definitions[agent_id] = normalize_definition(agent_id, definition)
    if not version or not definitions:
        raise ValueError("Pilot release package is missing the version or Agent definitions")
    return version, definitions


def read_json_member(archive, member):
    if not member.isfile() or member.size > MAX_DEFINITION_BYTES:
        raise ValueError(f"invalid Pilot metadata member: {member.name}")
    with archive.extractfile(member) as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError(f"invalid Pilot metadata object: {member.name}")
    return data


def normalize_definition(agent_id, definition):
    if not isinstance(definition, dict) or definition.get("id") != agent_id or not AGENT_ID.fullmatch(agent_id):
        raise ValueError(f"Pilot definition ID does not match {agent_id}.json")
    name = definition.get("displayName")
    if not isinstance(name, str) or not name.strip() or len(name) > 128 or not name.isprintable():
        raise ValueError(f"invalid Pilot display name for {agent_id}")
    mode = definition.get("deployMode")
    result = {
        "name": name.strip(),
        "collects": bool(definition.get("input")) or (
            isinstance(mode, str) and mode not in ("", "detection-only")
        ),
    }
    platforms = definition.get("platforms")
    if platforms is not None:
        if not isinstance(platforms, list) or not all(isinstance(item, str) for item in platforms):
            raise ValueError(f"invalid Pilot platforms for {agent_id}")
        result["platforms"] = list(dict.fromkeys(PLATFORMS[item] for item in platforms if item in PLATFORMS))
    detection = definition.get("detection") or {}
    commands = detection.get("commands", []) if isinstance(detection, dict) else []
    if isinstance(commands, list):
        command = next(
            (item for item in commands if isinstance(item, str) and CLI_COMMAND.fullmatch(item)),
            None,
        )
        if command:
            result["cli_command"] = command
    return result


def catalog_with_release(bundled, definitions, *, apply_release_platforms=True):
    """Overlay package metadata on stable AI Vision identities, then append new Agents."""
    catalog = []
    used_ids = {"kimi", "kimi-cli", *SHARED_CONFIG_IDS}
    for plugin in bundled:
        used_ids.update((plugin["key"].casefold(), plugin["product"].casefold()))
        if pilot := plugin.get("pilot"):
            agent_id = pilot["agent_id"]
            used_ids.add(agent_id)
            if definition := definitions.get(agent_id):
                pilot = {**pilot}
                if (
                    definition.get("platforms") is not None
                    and (
                        apply_release_platforms
                        or not isinstance(pilot.get("platforms"), list)
                    )
                ):
                    declared = definition["platforms"]
                    existing = pilot.get("platforms")
                    pilot["platforms"] = (
                        [platform for platform in existing if platform in declared]
                        if isinstance(existing, list)
                        else list(declared)
                    )
                if definition.get("cli_command"):
                    pilot["cli_command"] = definition["cli_command"]
                plugin = {**plugin, "pilot": pilot}
        catalog.append(plugin)

    for agent_id, definition in sorted(definitions.items()):
        if agent_id in used_ids or len(agent_id) > 64 or not definition["collects"]:
            continue
        platforms = definition.get("platforms", ["macos", "linux"])
        if not platforms:
            continue
        pilot = {"agent_id": agent_id, "platforms": platforms}
        if command := definition.get("cli_command"):
            pilot["cli_command"] = command
        catalog.append({
            "key": agent_id,
            "product": agent_id,
            "runtime": "other",
            "name": definition["name"],
            "icon": None,
            "setup_mode": "OTHER",
            "pilot": pilot,
        })
    return catalog
