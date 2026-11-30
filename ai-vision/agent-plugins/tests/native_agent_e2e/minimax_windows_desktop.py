"""Open the installed candidate in stock Windows Desktop, then exercise its own binding API."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile

from minimax_candidate import MiniMaxOnboardingServer


COMPANION = "aivision-minimax-desktop"
CORE = "aivision-minimax"
TITLE = "AI Vision for MiniMax Code (PoC)"
LOCAL_HTTP = build_opener(ProxyHandler({}))


def wait_for(description, read, timeout=45):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        result = read()
        if result:
            return result
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for {description}")


def install_plugins(dist, profile):
    root = dist / "minimax-code"
    manifest = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    download = manifest["desktop_download"]
    archive = root / manifest["version"] / download["filename"]
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != download["sha256"]:
        raise AssertionError("Desktop ZIP differs from the downloaded candidate manifest")
    destination = profile / "plugins"
    destination.mkdir(parents=True)
    with ZipFile(archive) as bundle:
        if {entry.split("/")[0] for entry in bundle.namelist()} != {CORE, COMPANION}:
            raise AssertionError("Expected both native packages in the Desktop ZIP")
        bundle.extractall(destination)
    return digest


def dashboard(profile):
    database = profile / "v2/sqlite/runtime-state.sqlite"
    if not database.exists():
        return
    try:
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2) as db:
            record = db.execute("SELECT preferred_port FROM local_runtime_liveboard_state WHERE plugin_id=?",
                                (COMPANION,)).fetchone()
    except sqlite3.OperationalError:
        return
    if record and isinstance(record[0], int) and 0 < record[0] < 65536:
        url = f"http://127.0.0.1:{record[0]}"
        try:
            with LOCAL_HTTP.open(url + "/dashboard", timeout=1) as result:
                if b"<h1>Connect to AI Vision</h1>" in result.read():
                    return url
        except OSError:
            pass


def click_named(window, names):
    from comtypes import COMError
    from pywinauto.uia_defines import NoPatternInterfaceError

    # Electron exposes both ARIA-labeled buttons and plain navigation text.
    # Only accept named controls inside this process's own window.
    def match():
        controls = [item for item in window.descendants()
                    if item.element_info.name in names and item.is_visible() and item.is_enabled()]
        if controls:
            return next((item for item in controls if item.element_info.control_type == "Button"), controls[0])
    try:
        control = wait_for("Desktop UI control " + " / ".join(names), match)
    except RuntimeError:
        # Never dump the accessibility tree, input values, or unrestricted text.
        safe = set(names) | {"Mini App", "Mini Apps", "Installed", "Plugins", "Sign in", "Log in",
                             "Continue", "Get started", "Next", "Allow", "Skip", "Recently used",
                             "Use", "Running", TITLE, "小程序", "已安装", "登录", "继续", "下一步"}
        visible = [item.element_info for item in window.descendants() if item.is_visible()]
        print("Visible Desktop UI", json.dumps({
            "known_controls": sorted({(info.control_type, info.name) for info in visible if info.name in safe}),
            "roles": dict(Counter(info.control_type for info in visible)),
        }, ensure_ascii=True))
        raise
    try:
        control.iface_invoke.Invoke()
    except (NoPatternInterfaceError, COMError):
        try:
            control.iface_selection_item.Select()
        except (NoPatternInterfaceError, COMError):
            control.click_input()


def request(url, route, body=None):
    payload = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-AIVision-MiniApp": "1"}
    with LOCAL_HTTP.open(Request(url + route, data=payload, headers=headers), timeout=20) as response:
        return json.load(response)


def verify_binding(url, profile, server):
    if request(url, "/status")["binding"] is not None:
        raise AssertionError("Fresh host unexpectedly has a prior binding")
    identity = {"base_url": server.endpoint, "space_id": server.space_id, "agent_uuid": server.agent_uuid}
    received = request(url, "/exchange", {**identity, "installation_token": server.installation_token})
    binding = profile / "aivision/minimax-code/ingest.json"
    if binding.exists() or received["binding"] or received["pending"]["space_id"] != server.space_id:
        raise AssertionError("The grant did not remain pending before consent")
    result = request(url, "/activate", {})
    if (server.counts["exchanges"] != 1 or server.counts["confirmations"] != 1 or
            any(result["binding"].get(key) != value for key, value in identity.items()) or
            result["binding"]["collection_mode"] != "privacy" or not binding.is_file()):
        raise AssertionError("Desktop installation did not confirm the selected identity in Privacy mode")
    # Check the host has actually admitted the Mini App through its agent API.
    def admitted():
        for log in (profile / "v2/observability/logs").glob("runtime-*.log"):
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                if "Mini App Agent run" in line and all('"' + s + '"' in line for s in (COMPANION, "observe", "admission")):
                    return request(url, "/status")["observer"] == "observing"
    wait_for("Desktop session.read observer admission", admitted)


def main():
    from pywinauto import Desktop

    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("app", "plugins", "dist", "work"):
        parser.add_argument("--" + arg, required=True, type=Path)
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    profile = work / "profile"
    digest = install_plugins(args.dist, profile)
    env = {**os.environ, "MINIMAX_DATA_DIR": str(profile), "MAVIS_DATA_DIR": str(profile)}
    app = subprocess.Popen([str(args.app), "--force-renderer-accessibility", "--lang=en-US",
                            "--user-data-dir=" + str(work / "electron")], env=env)
    window = None
    try:
        gui = Desktop(backend="uia")
        window = wait_for("the signed Desktop's own Windows window",
                          lambda: next((w for w in gui.windows(process=app.pid)
                                        if w.is_visible() and w.element_info.class_name == "Chrome_WidgetWin_1"), None), 75)
        click_named(window, ["Mini App"])
        click_named(window, ["Installed"])
        click_named(window, ["Use · " + TITLE, "Open full app · " + TITLE])
        url = wait_for("the candidate dashboard launched by Desktop", lambda: dashboard(profile))
        with MiniMaxOnboardingServer(args.plugins, args.dist) as server:
            verify_binding(url, profile, server)
        # Both folders were input. Verify the host separately materialized the core hook plugin.
        hooks = profile / "v2/plugin-data/hooks" / CORE
        wait_for("Desktop registration of the common hook plugin", hooks.is_dir)
        report = {"desktop_version": "3.1.19", "platform": "windows-x64", "source_sha": os.environ["SOURCE_SHA"],
                  "desktop_zip_sha256": digest, "hooks_data_created_by_host": True,
                  "installed_miniapp_opened_from_desktop": True, "loopback_market_exchange_and_confirmation": True,
                  "desktop_observer_admitted": True}
        (work / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))
    finally:
        try:
            if window is not None:
                try:
                    window.capture_as_image().save(work / "desktop.png")
                except OSError as error:
                    print("Could not capture the native window:", type(error).__name__)
        finally:
            if app.poll() is None:
                # The installer runs in a disposable CI runner. Target just the process tree we started.
                subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                                "/PID", str(app.pid), "/T", "/F"], capture_output=True, timeout=15)


if __name__ == "__main__":
    main()
