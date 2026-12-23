"""Import Agent definitions from the latest published LoongSuite Pilot package."""

import tarfile

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from requests import RequestException

from apps.core.models import AgentTypeConfig, PlatformConfig
from apps.core.services import pilot_catalog
from apps.core.services.plugin_artifacts import plugin_catalog
from apps.core.services.signoz_integration import stored_state


class Command(BaseCommand):
    help = "Refresh Pilot Agent cards and query routes from the latest public install package"

    def add_arguments(self, parser):
        parser.add_argument("--support-only", action="store_true")
        parser.add_argument(
            "--write-snapshot",
            action="store_true",
            help="Regenerate the bundled offline snapshot from the validated matrix",
        )
        parser.add_argument("--endpoint", help="Override the SigNoz query service URL")

    def handle(self, *args, **options):
        if options["write_snapshot"]:
            count = pilot_catalog.snapshot_support()
            self.stdout.write(f"Wrote {count} Pilot clients to the offline snapshot.")
            return
        if options["support_only"]:
            refresh_error = None
            try:
                pilot_catalog.refresh_support()
            except (RequestException, ValueError) as exc:
                refresh_error = exc
            with transaction.atomic():
                platforms = pilot_catalog.install_platforms(pilot_catalog.platform_support()["rows"])
                definitions = pilot_catalog.catalog_state().get("definitions", {})
                for config in AgentTypeConfig.objects.shared_runtime().select_for_update():
                    guide = config.config_guide
                    if not isinstance(guide, dict) or not isinstance(guide.get("pilot"), dict):
                        continue
                    pilot = guide["pilot"]
                    agent_id = pilot.get("agent_id")
                    if agent_id in platforms:
                        supported = platforms[agent_id]
                    else:
                        definition = definitions.get(agent_id)
                        supported = (
                            definition.get("platforms")
                            if isinstance(definition, dict)
                            else None
                        )
                    if supported is not None and supported != pilot.get("platforms"):
                        pilot["platforms"] = supported
                        config.save(update_fields=["config_guide", "gmt_modified"])
            if refresh_error:
                raise CommandError(f"Applied cached or bundled Pilot support; refresh failed: {refresh_error}") from refresh_error
            return
        endpoint = (
            options.get("endpoint")
            or settings.AIVISION_SIGNOZ_QUERY_ENDPOINT
            or stored_state().get("query_endpoint")
            or settings.SIGNOZ_INTERNAL_URL
        )
        if not endpoint:
            self.stdout.write("Pilot catalog refresh skipped: SigNoz query endpoint is not configured.")
            return
        try:
            previous = pilot_catalog.catalog_state()
            release = pilot_catalog.download_catalog(previous)
            if release is None:
                return
            definitions = release["definitions"]
        except (RequestException, KeyError, TypeError, ValueError, tarfile.TarError) as exc:
            raise CommandError(f"Could not refresh Pilot catalog: {exc}") from exc

        with transaction.atomic():
            state, _ = PlatformConfig.objects.select_for_update().get_or_create(
                platform_code=pilot_catalog.STATE_CODE,
                defaults={"platform_name": "LoongSuite Pilot Agent catalog"},
            )
            if (state.config or {}) != previous:
                # Another refresh committed while this release was downloading.
                return
            bundled = plugin_catalog()
            old_products = {
                item["product"]
                for item in pilot_catalog.catalog_with_release(bundled, previous.get("definitions", {}))
                if item.get("pilot")
            }
            products = [
                item["product"]
                for item in pilot_catalog.catalog_with_release(bundled, definitions)
                if item.get("pilot")
            ]
            state.config = release
            state.save(update_fields=["config", "gmt_modified"])
            if products:
                call_command(
                    "configure_third_party_agents", endpoint=endpoint, agent_product=products, stdout=self.stdout,
                )
            removed = AgentTypeConfig.objects.shared_runtime().filter(agent_product__in=old_products.difference(products))
            for retired in removed:
                retired.display_scope = "HIDDEN"
                retired.save(update_fields=["display_scope", "gmt_modified"])
        self.stdout.write(f"Imported LoongSuite Pilot {release['version']} ({len(definitions)} package definitions).")
