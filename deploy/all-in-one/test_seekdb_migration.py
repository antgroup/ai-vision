"""Check version gates and volume isolation without a Docker daemon."""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_personal_smoke import installer as aio
from test_upgrade import NAME, SOURCE, COPY


class MigrationTests(unittest.TestCase):
    def test_reordered_django_foreign_keys_keep_the_same_schema(self):
        prefix = "CREATE TABLE `log` (\n  `id` int,\n  `group_id` int,\n  `user_id` int,\n"
        group = "  CONSTRAINT `fk_group` FOREIGN KEY (`group_id`) REFERENCES `db`.`groups`(`id`) ON DELETE RESTRICT "
        user = "  CONSTRAINT `fk_user` FOREIGN KEY (`user_id`) REFERENCES `db`.`users`(`id`) ON DELETE RESTRICT "
        suffix = "\n) ORGANIZATION INDEX AUTO_INCREMENT = 1 DEFAULT CHARSET = utf8mb4"
        old = prefix + group + ",\n" + user + suffix
        new = prefix + user + ",\n" + group + suffix
        expected = aio.seekdb_table_definition(old)
        self.assertEqual(expected, aio.seekdb_table_definition(new))
        for changed in (new.replace("`users`", "`groups`"), new.replace("RESTRICT", "CASCADE"),
                        new.replace(user, group), new.replace("`id` int", "`id` bigint"),
                        new.replace("utf8mb4", "utf8")):
            self.assertNotEqual(expected, aio.seekdb_table_definition(changed))

    def test_unknown_engine_or_unqualified_platform_stops_before_mounting_data(self):
        for version, platform in (("1.4.1.post2", "linux/amd64"), (aio.LOGICAL_ENGINE, "linux/arm64")):
            with self.subTest(version=version, platform=platform), \
                    patch.object(aio, "output", return_value=version) as probe:
                with self.assertRaisesRegex(ValueError, "Unsupported"):
                    aio.seekdb_version("target", platform)
                self.assertNotIn("--mount", probe.call_args.args)
                self.assertIn("none", probe.call_args.args)

    def test_same_product_tag_does_not_override_different_storage_formats(self):
        labels = {aio.OWNER: NAME, aio.RELEASE: aio.UPGRADE_TARGET}
        candidate = {**labels, aio.ENGINE: aio.LOGICAL_ENGINE}
        for actual, requested in ((labels, candidate), (candidate, {**labels, aio.ENGINE: aio.LEGACY_ENGINE})):
            with patch.object(aio, "output", side_effect=[COPY, json.dumps(actual)]):
                with self.assertRaisesRegex(ValueError, "different seekdb engine"):
                    aio.verify_resource("volume", COPY, requested)

    def test_logical_preflight_budgets_for_source_exchange_and_target(self):
        with patch.object(aio, "output", return_value=f"{1024**3} /data\n{3*1024**3}"):
            self.assertEqual(aio.check_space("instance"), 1024**3)
            with self.assertRaisesRegex(ValueError, "Insufficient disk"):
                aio.check_space("instance", logical=True)

    def transfer(self, failed=False, different=False):
        before = {"aivision": {"account": 1}, "signoz": {"trace": 2}, "agentlens": {"job": 0}}
        after = {**before, "signoz": {"trace": 1}} if different else before

        def answer(version, inventory):
            return SimpleNamespace(returncode=0, stdout=json.dumps({"wheel": version, "tables": inventory}))

        failure = SimpleNamespace(returncode=1, stdout="sensitive rows", stderr="SQL with credentials")
        replies = [answer(aio.LEGACY_ENGINE, before), failure if failed else answer(aio.LOGICAL_ENGINE, after)]
        with patch.object(aio, "output"), patch.object(aio, "upgrade_origin", return_value=SOURCE), \
                patch.object(aio.subprocess, "run", side_effect=replies) as run:
            aio.logical_transfer(NAME, SOURCE, "new", "old", "linux/amd64", 600, "isolated", [])
        return [call.args[0] for call in run.call_args_list]

    def test_source_is_read_only_and_only_the_export_crosses_the_engine_boundary(self):
        export, load = self.transfer()
        self.assertEqual(export[-4:], ["old", "-I", "-", "export"])
        self.assertEqual(load[-4:], ["new", "-I", "-", "import"])
        self.assertIn("type=volume,source=personal-data,target=/source,readonly,volume-nocopy", export)
        self.assertIn("type=volume,source=personal-upgrade-export,target=/destination,volume-nocopy", export)
        self.assertIn("type=volume,source=personal-upgrade-export,target=/source,readonly,volume-nocopy", load)
        self.assertIn(f"type=volume,source={COPY},target=/destination,volume-nocopy", load)
        self.assertFalse(any("source=personal-data," in arg for arg in load))
        for args in (export, load):
            self.assertEqual(args.count("--mount"), 2)
            self.assertNotIn("--publish", args)
            self.assertEqual(args[args.index("--network") + 1], "isolated")

    def test_incomplete_import_and_changed_counts_block_cutover(self):
        with self.assertRaisesRegex(ValueError, "inventory mismatch"):
            self.transfer(different=True)
        with self.assertRaisesRegex(ValueError, "import failed") as error:
            self.transfer(failed=True)
        self.assertNotIn("sensitive", str(error.exception))
        self.assertNotIn("credentials", str(error.exception))

    def test_foreign_exchange_volume_cannot_be_reclaimed(self):
        with patch.object(aio, "output", return_value="personal-upgrade-export") as docker, \
                patch.object(aio, "upgrade_origin", return_value="unrelated"):
            with self.assertRaisesRegex(ValueError, "unrelated"):
                aio.remove_unpublished_volume(NAME, SOURCE, "personal-upgrade-export")
        self.assertFalse(any("rm" in call.args for call in docker.call_args_list))
