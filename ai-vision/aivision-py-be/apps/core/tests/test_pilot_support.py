import json
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from apps.core.services import pilot_catalog


class PilotSupportTests(SimpleTestCase):
    def test_plugin_catalog_uses_snapshot_unless_rows_are_supplied(self):
        from apps.core.services.plugin_artifacts import plugin_catalog

        rows = pilot_catalog.bundled_support()
        with patch.object(pilot_catalog, "bundled_support") as bundled:
            catalog = plugin_catalog()
            self.assertTrue(bundled.called)
            self.assertIn("codex", {item["pilot"]["agent_id"] for item in catalog if item.get("pilot")})
        with patch.object(pilot_catalog, "bundled_support") as bundled:
            plugin_catalog(support_rows=rows)
            bundled.assert_not_called()

    @patch.object(pilot_catalog.PlatformConfig, "objects")
    @patch.object(pilot_catalog.requests, "get")
    def test_shrunken_download_keeps_last_good_matrix(self, get, objects):
        baseline = pilot_catalog.bundled_support()
        objects.filter.return_value.first.return_value.config = {"rows": baseline}
        response = get.return_value.__enter__.return_value
        response.iter_content.return_value = [json.dumps(baseline[:1]).encode()]
        with self.assertRaisesRegex(ValueError, "shrank"):
            pilot_catalog.refresh_support()
        objects.update_or_create.assert_not_called()

    def test_release_empty_platforms_override_the_support_matrix(self):
        bundled = [
            {
                "key": "codex",
                "product": "Codex",
                "pilot": {"agent_id": "codex", "platforms": ["macos", "linux", "windows"]},
            }
        ]
        catalog = pilot_catalog.catalog_with_release(bundled, {"codex": {"platforms": []}})
        self.assertEqual(catalog[0]["pilot"]["platforms"], [])

    @patch.object(pilot_catalog.PlatformConfig, "objects")
    def test_snapshot_regenerates_from_validated_matrix(self, objects):
        rows = pilot_catalog.bundled_support()
        objects.filter.return_value.first.return_value.config = {"rows": rows}
        with (
            patch.object(pilot_catalog, "bundled_support", return_value=rows),
            patch.object(pilot_catalog.Path, "with_name") as with_name,
        ):
            pilot_catalog.snapshot_support()
        with_name.return_value.write_text.assert_called_once()

    def test_install_platforms_use_snapshot_and_respect_release(self):
        from apps.core.services.plugin_artifacts import plugin_catalog

        bundled = plugin_catalog()
        pilots = {item["pilot"]["agent_id"]: item["pilot"]["platforms"] for item in bundled if item.get("pilot")}
        self.assertTrue(all(pilots.values()))
        self.assertEqual(pilots["codebuddy-ide-intl"], ["macos"])
        self.assertNotIn("windows", pilots["kiro-cli"])
        self.assertIn("linux", pilots["trae-cn"])
        catalog = pilot_catalog.catalog_with_release(bundled, {"trae-cn": {"platforms": ["macos"]}})
        trae = next(item for item in catalog if item["key"] == "trae-cn")
        self.assertEqual(trae["pilot"]["platforms"], ["macos"])

    def test_release_restrictions_apply_to_each_client_row(self):
        rows = [
            {
                "id": "cursor",
                "client": "Cursor IDE",
                "darwin": "supported",
                "linux": "supported",
                "win32": "supported",
            },
            {
                "id": "cursor-cli",
                "client": "Cursor CLI",
                "darwin": "supported",
                "linux": "supported",
                "win32": "supported",
            },
            {
                "id": "qoder-jetbrains",
                "client": "Qoder for JetBrains",
                "darwin": "supported",
                "linux": "supported",
                "win32": "unverified",
            },
        ]
        restricted = pilot_catalog.apply_release_support(
            rows,
            {
                "cursor-cli": {"platforms": ["linux"]},
                "qoder-jetbrains": {"platforms": []},
            },
        )
        self.assertEqual(restricted[0], rows[0])
        self.assertEqual(
            restricted[1],
            {
                "id": "cursor-cli",
                "client": "Cursor CLI",
                "darwin": "unsupported",
                "linux": "supported",
                "win32": "unsupported",
            },
        )
        self.assertEqual(restricted[2]["darwin"], "unsupported")
        self.assertEqual(restricted[2]["linux"], "unsupported")
        self.assertEqual(restricted[2]["win32"], "unverified")

    @patch.object(pilot_catalog, "catalog_state")
    @patch.object(pilot_catalog, "stored_support")
    def test_platform_support_returns_release_restricted_rows(self, stored, state):
        rows = [
            {
                "id": "cursor-cli",
                "client": "Cursor CLI",
                "darwin": "supported",
                "linux": "supported",
                "win32": "supported",
            }
        ]
        stored.return_value = (rows, None)
        state.return_value = {
            "definitions": {"cursor-cli": {"platforms": ["linux"]}}
        }
        result = pilot_catalog.platform_support()
        self.assertEqual(result["rows"][0]["darwin"], "unsupported")
        self.assertEqual(result["rows"][0]["linux"], "supported")
        self.assertEqual(result["rows"][0]["win32"], "unsupported")

    def test_install_platforms_unions_shared_client_rows(self):
        rows = [
            {
                "id": "codex",
                "client": "Codex CLI",
                "darwin": "supported",
                "linux": "supported",
                "win32": "supported",
            },
            {
                "id": "codex",
                "client": "Codex Desktop",
                "darwin": "supported",
                "linux": "unverified",
                "win32": "supported",
            },
            {
                "id": "cursor",
                "client": "Cursor IDE",
                "darwin": "supported",
                "linux": "unsupported",
                "win32": "unsupported",
            },
            {
                "id": "cursor-cli",
                "client": "Cursor CLI",
                "darwin": "unsupported",
                "linux": "supported",
                "win32": "unsupported",
            },
        ]
        platforms = pilot_catalog.install_platforms(rows)
        self.assertEqual(platforms["codex"], ["macos", "linux", "windows"])
        self.assertEqual(platforms["cursor"], ["macos", "linux"])

    def test_release_platforms_never_broaden_support(self):
        bundled = [
            {
                "key": "codex",
                "product": "Codex",
                "pilot": {"agent_id": "codex", "platforms": ["macos"]},
            }
        ]
        catalog = pilot_catalog.catalog_with_release(
            bundled, {"codex": {"platforms": ["macos", "linux"]}}
        )
        self.assertEqual(catalog[0]["pilot"]["platforms"], ["macos"])

    def test_configure_catalog_preserves_shared_client_platform_union(self):
        from apps.core.services.plugin_artifacts import plugin_catalog

        rows = [
            {
                "id": "cursor",
                "client": "Cursor IDE",
                "darwin": "supported",
                "linux": "supported",
                "win32": "supported",
            },
            {
                "id": "cursor-cli",
                "client": "Cursor CLI",
                "darwin": "supported",
                "linux": "supported",
                "win32": "supported",
            },
            {
                "id": "qoder",
                "client": "Qoder IDE",
                "darwin": "supported",
                "linux": "supported",
                "win32": "supported",
            },
            {
                "id": "qoder-jetbrains",
                "client": "Qoder for JetBrains",
                "darwin": "supported",
                "linux": "supported",
                "win32": "supported",
            },
        ]
        definitions = {
            "cursor": {"platforms": ["macos"]},
            "cursor-cli": {"platforms": ["linux"]},
            "qoder": {"platforms": []},
            "qoder-jetbrains": {"platforms": ["macos"]},
        }
        restricted = pilot_catalog.apply_release_support(rows, definitions)
        bundled = plugin_catalog(support_rows=restricted)
        catalog = pilot_catalog.catalog_with_release(
            bundled, definitions, apply_release_platforms=False
        )
        cursor = next(item for item in catalog if item["key"] == "cursor")
        qoder = next(item for item in catalog if item["key"] == "qoder")
        self.assertEqual(cursor["pilot"]["platforms"], ["macos", "linux"])
        self.assertEqual(qoder["pilot"]["platforms"], ["macos"])

    @patch.object(pilot_catalog.PlatformConfig, "objects")
    def test_platform_support_retains_bundled_row_when_matrix_omits_client(
        self, objects
    ):
        baseline = pilot_catalog.bundled_support()
        kiro = next(row for row in baseline if row["id"] == "kiro-cli")
        state = MagicMock()
        state.config = {
            "rows": [row for row in baseline if row["id"] != "kiro-cli"]
        }
        state.gmt_modified.isoformat.return_value = "2026-12-23T00:00:00+00:00"
        objects.filter.return_value.first.return_value = state
        with patch.object(pilot_catalog, "catalog_state", return_value={}):
            rows = pilot_catalog.platform_support()["rows"]
        restored = next(row for row in rows if row["client"] == kiro["client"])
        self.assertEqual(restored, kiro)
        self.assertEqual(restored["win32"], "unverified")

    def test_support_retention_tracks_renamed_client_without_dropping_shared_id(self):
        baseline = pilot_catalog.bundled_support()
        kiro = next(row for row in baseline if row["id"] == "kiro-cli")
        renamed = {**kiro, "client": "Kiro CLI New", "linux": "unverified"}
        rows = pilot_catalog.retain_support_rows([renamed], baseline)
        self.assertEqual(len(rows), len(baseline))
        self.assertEqual(
            [row for row in rows if row["id"] == "kiro-cli"], [renamed]
        )

        codex = [row for row in baseline if row["id"] == "codex"]
        reduced = [row for row in baseline if row["client"] != codex[0]["client"]]
        retained = pilot_catalog.retain_support_rows(reduced, baseline)
        self.assertEqual(
            {row["client"] for row in retained if row["id"] == "codex"},
            {row["client"] for row in codex},
        )

    @patch.object(pilot_catalog.PlatformConfig, "objects")
    @patch.object(pilot_catalog.requests, "get")
    def test_refresh_support_retains_missing_known_client(self, get, objects):
        baseline = pilot_catalog.bundled_support()
        kiro = next(row for row in baseline if row["id"] == "kiro-cli")
        reduced = [row for row in baseline if row["id"] != "kiro-cli"]
        response = get.return_value.__enter__.return_value
        response.iter_content.return_value = [json.dumps(reduced).encode()]
        with (
            patch.object(
                pilot_catalog,
                "platform_support",
                return_value={"rows": baseline},
            ),
            patch.object(
                pilot_catalog, "stored_support", return_value=(baseline, None)
            ),
        ):
            pilot_catalog.refresh_support()
        saved = objects.update_or_create.call_args.kwargs["defaults"]["config"][
            "rows"
        ]
        self.assertEqual(len(saved), len(baseline))
        self.assertEqual(
            next(row for row in saved if row["id"] == "kiro-cli"), kiro
        )

    @patch.object(pilot_catalog.PlatformConfig, "objects")
    def test_snapshot_preserves_clients_with_shared_ids(self, objects):
        objects.filter.return_value.first.return_value = None
        matrix = pilot_catalog.platform_support()
        self.assertIsNone(matrix["updated_at"])
        clients = {row["client"] for row in matrix["rows"] if row["id"] == "codex"}
        self.assertIn("Codex CLI", clients)
        self.assertIn("Codex Desktop", clients)

    @patch.object(pilot_catalog.PlatformConfig, "objects")
    @patch.object(pilot_catalog.requests, "get")
    def test_bad_download_never_replaces_cache(self, get, objects):
        response = get.return_value.__enter__.return_value
        row = dict(client="Example", id="example", darwin="supported", linux="supported", win32="unverified")
        for invalid in ([], [row, row], [dict(row, linux="invalid")]):
            response.iter_content.return_value = [json.dumps(invalid).encode()]
            with self.assertRaises(ValueError):
                pilot_catalog.refresh_support()
        objects.update_or_create.assert_not_called()
        response.iter_content.return_value = [json.dumps([row]).encode()]
        pilot_catalog.refresh_support()
        self.assertEqual(objects.update_or_create.call_args.kwargs["defaults"]["config"]["rows"], [row])
