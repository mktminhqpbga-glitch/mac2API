import tempfile
import unittest
from unittest.mock import Mock

from gemini_image_http import GeminiImageHTTP, GeminiImageHTTPError


class GeminiImageHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_default_fails_closed(self):
        backend = GeminiImageHTTP(self.tmp.name)
        callback = Mock()
        self.assertFalse(backend.status()["ready"])
        with self.assertRaises(GeminiImageHTTPError):
            backend.image("cat", before_send=callback)
        callback.assert_not_called()

    def test_mock_transport_once(self):
        data = b"\x89PNG\r\n\x1a\nmock"
        transport = Mock(return_value=(data, "png"))
        callback = Mock()
        backend = GeminiImageHTTP(self.tmp.name, transport=transport)
        self.assertEqual(backend.image("cat", 10, callback), (data, ".png"))
        callback.assert_called_once_with()
        transport.assert_called_once_with("cat", 10)

    def test_no_retry_or_secret_in_error(self):
        transport = Mock(side_effect=RuntimeError("private token"))
        backend = GeminiImageHTTP(self.tmp.name, transport=transport)
        with self.assertRaises(GeminiImageHTTPError) as error:
            backend.image("cat")
        self.assertNotIn("private token", str(error.exception))
        transport.assert_called_once()

    def test_invalid_image(self):
        backend = GeminiImageHTTP(self.tmp.name, transport=Mock(return_value=(b"html", "png")))
        with self.assertRaises(GeminiImageHTTPError):
            backend.image("cat")
