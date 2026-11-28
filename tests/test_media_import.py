import unittest

from media_import import MediaImportError, validate_public_media_url


class ValidatePublicMediaUrlTests(unittest.TestCase):
    def test_accepts_facebook_and_youtube_https_links(self):
        self.assertEqual(
            validate_public_media_url("https://www.facebook.com/watch/?v=123"),
            "https://www.facebook.com/watch/?v=123",
        )
        self.assertEqual(
            validate_public_media_url("https://youtu.be/abcdefghijk?t=4"),
            "https://youtu.be/abcdefghijk?t=4",
        )

    def test_accepts_other_public_http_links(self):
        self.assertEqual(
            validate_public_media_url("http://example.com/video.mp4#fragment"),
            "http://example.com/video.mp4",
        )

    def test_rejects_non_http_schemes(self):
        for value in ("file:///etc/passwd", "ftp://example.com/video", "javascript:alert(1)"):
            with self.subTest(value=value), self.assertRaises(MediaImportError):
                validate_public_media_url(value)

    def test_rejects_local_hosts_and_private_ip_addresses(self):
        for value in (
            "http://localhost/video",
            "http://printer.local/video",
            "http://127.0.0.1/video",
            "http://192.168.1.10/video",
            "http://[::1]/video",
        ):
            with self.subTest(value=value), self.assertRaises(MediaImportError):
                validate_public_media_url(value)

    def test_rejects_embedded_credentials_and_empty_values(self):
        for value in ("", "https://user:pass@example.com/video", "https:///missing-host"):
            with self.subTest(value=value), self.assertRaises(MediaImportError):
                validate_public_media_url(value)


if __name__ == "__main__":
    unittest.main()
