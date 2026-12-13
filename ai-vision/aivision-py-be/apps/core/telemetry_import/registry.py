from collections.abc import Callable

from .contracts import SourceConnectionError, SourceHttpClient, TelemetryImportAdapter


class UnsupportedSourceTypeError(Exception):
    pass


class _UnavailableSourceHttpClient:
    def request(self, method, url, **kwargs):
        raise SourceConnectionError("source_transport_unavailable")

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)


class TelemetryImportAdapterRegistry:
    """In-repo registration of adapters and their guarded transports."""

    def __init__(
        self,
        http_client_factory: Callable[[frozenset[str]], SourceHttpClient] | None = None,
    ):
        self._adapters: dict[str, TelemetryImportAdapter] = {}
        self._http_client_factory = http_client_factory

    def register(self, adapter: TelemetryImportAdapter) -> None:
        self._adapters[adapter.source_type] = adapter

    def get(self, source_type: str) -> TelemetryImportAdapter:
        try:
            return self._adapters[source_type]
        except KeyError:
            raise UnsupportedSourceTypeError from None

    def supported_api_generations(self) -> dict[str, list[str]]:
        return {
            name: list(adapter.supported_api_generations)
            for name, adapter in sorted(self._adapters.items())
        }

    def http_client(self, adapter: TelemetryImportAdapter) -> SourceHttpClient:
        if self._http_client_factory is None:
            return _UnavailableSourceHttpClient()
        return self._http_client_factory(adapter.allowed_http_methods)


# The production Langfuse adapter and outbound guard are delivered separately.
_default_registry = TelemetryImportAdapterRegistry()


def get_default_registry() -> TelemetryImportAdapterRegistry:
    return _default_registry
