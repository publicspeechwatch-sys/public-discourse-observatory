import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch
import urllib.error

from scripts import check_gemini


class GeminiConnectionTests(unittest.TestCase):
    def check(self, transport, key="test-deployment-key"):
        output = io.StringIO()
        with patch.dict(os.environ, {"GEMINI_API_KEY": key}), patch.object(
            check_gemini.urllib.request, "urlopen", transport
        ), contextlib.redirect_stdout(output):
            code = check_gemini.main()
        self.assertNotIn("test-deployment-key", output.getvalue())
        return code, output.getvalue()

    def test_missing_secret_never_contacts_provider(self):
        from unittest.mock import Mock
        transport = Mock()
        self.assertEqual(self.check(transport, key="")[0], 1)
        transport.assert_not_called()

    def test_one_bounded_generation_uses_header_and_no_key_in_url(self):
        from unittest.mock import MagicMock
        transport = MagicMock()
        transport.return_value.__enter__.return_value.read.return_value = json.dumps({
            "candidates": [{"content": {"parts": [{"text": '{"ready":true}'}]}}]
        }).encode()
        self.assertEqual(self.check(transport)[0], 0)
        transport.assert_called_once()
        request = transport.call_args.args[0]
        self.assertNotIn("test-deployment-key", request.full_url)
        self.assertEqual(request.get_header("X-goog-api-key"), "test-deployment-key")
        self.assertEqual(json.loads(request.data)["generationConfig"]["maxOutputTokens"], 128)

    def test_quota_error_is_not_retried_and_does_not_leak_provider_body(self):
        from unittest.mock import Mock
        transport = Mock(side_effect=urllib.error.HTTPError(
            "https://generativelanguage.googleapis.com", 429,
            "test-deployment-key", {}, io.BytesIO(b"private response body")
        ))
        code, output = self.check(transport)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 429", output)
        self.assertNotIn("private response body", output)
        transport.assert_called_once()

    def test_unexpected_response_is_not_printed(self):
        from unittest.mock import MagicMock
        transport = MagicMock()
        transport.return_value.__enter__.return_value.read.return_value = b"private response body"
        code, output = self.check(transport)
        self.assertEqual(code, 1)
        self.assertNotIn("private response body", output)

    def test_network_error_message_is_not_printed(self):
        from unittest.mock import Mock
        transport = Mock(side_effect=urllib.error.URLError("test-deployment-key"))
        self.assertEqual(self.check(transport)[0], 1)
        transport.assert_called_once()
