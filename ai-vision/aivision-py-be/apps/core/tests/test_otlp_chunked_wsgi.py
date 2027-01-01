from io import BytesIO
import gzip
from unittest.mock import patch

from django.core.handlers.wsgi import WSGIRequest
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIRequestFactory

from aivision_backend.otlp_wsgi import ChunkedOtlpBody
from apps.core.views.langfuse_ingest import (
    LangfuseOtelTraceView,
    normalize_langfuse_otlp_payload,
)


class ChunkedOtlpBodyTests(SimpleTestCase):
    @override_settings(AIVISION_OTLP_MEDIA_REQUEST_MAX_BYTES=1024 * 1024 + 4)
    def test_chunked_body_is_bounded_and_made_available_to_django(self):
        def application(environ, start_response):
            start_response("200 OK", [])
            return [environ["wsgi.input"].read(int(environ["CONTENT_LENGTH"]))]

        def run(body):
            status = []
            environ = {
                "PATH_INFO": "/api/public/otel/v1/traces",
                "REQUEST_METHOD": "POST",
                "HTTP_TRANSFER_ENCODING": "chunked",
                "wsgi.input": BytesIO(body),
            }
            response = ChunkedOtlpBody(application)(
                environ, lambda code, headers: status.append(code)
            )
            return status[0], b"".join(response)

        limit = 4 + 1024 * 1024
        self.assertEqual(run(b"x" * limit), ("200 OK", b"x" * limit))
        self.assertEqual(run(b"x" * (limit + 1)), ("413 Payload Too Large", b""))

    def test_empty_protobuf_is_rejected(self):
        with self.assertRaises(ValueError):
            normalize_langfuse_otlp_payload(b"", None)

    @override_settings(AIVISION_OTLP_MEDIA_REQUEST_MAX_BYTES=1024 * 1024 + 4)
    def test_compressed_payload_cannot_bypass_ingest_budget(self):
        with self.assertRaisesRegex(ValueError, "decompressed OTLP payload exceeds limit"):
            normalize_langfuse_otlp_payload(gzip.compress(b"x" * (1024 * 1024 + 5)), "gzip")


@override_settings(AIVISION_OTLP_MEDIA_REQUEST_MAX_BYTES=2)
class OtlpContentLengthTests(SimpleTestCase):
    def post(self, length, body=b"", *, chunked=False):
        environ = APIRequestFactory().generic(
            "POST", "/api/public/otel/v1/traces", content_type="application/x-protobuf"
        ).environ
        environ["wsgi.input"] = BytesIO(body)
        if length is not None:
            environ["CONTENT_LENGTH"] = length
        if chunked:
            environ["HTTP_TRANSFER_ENCODING"] = "chunked"

        def application(environ, start_response):
            return LangfuseOtelTraceView.as_view()(WSGIRequest(environ))

        with patch(
            "apps.core.views.langfuse_ingest._lookup_basic_space_key",
            return_value=("agent", "space"),
        ):
            return ChunkedOtlpBody(application)(environ, None)

    def test_zero_length_reaches_empty_payload_validation(self):
        for length, chunked in (("0", False), (None, True)):
            with self.subTest(chunked=chunked):
                response = self.post(length, chunked=chunked)
                self.assertEqual(response.status_code, 400)
                self.assertIn(b"unsupported or invalid OTLP payload", response.content)

    def test_missing_invalid_and_oversized_lengths_are_rejected(self):
        for length in (None, "invalid", "3"):
            with self.subTest(length=length):
                self.assertEqual(self.post(length).status_code, 413)

    def test_short_read_at_limit_is_rejected_as_incomplete(self):
        response = self.post("2", b"x")
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"incomplete OTLP request", response.content)
