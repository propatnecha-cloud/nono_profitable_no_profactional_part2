import unittest
from video_url import canonical_video_url


class VideoUrlTests(unittest.TestCase):
    def test_english_video_url(self):
        self.assertEqual(
            canonical_video_url("/video/example-clip", "https://www.superporn.com/hentai"),
            "https://www.superporn.com/video/example-clip",
        )

    def test_spanish_locale_video_url(self):
        self.assertEqual(
            canonical_video_url("https://www.superporn.com/es/video/example-clip?from=list#player",
                                "https://www.superporn.com/hentai/2"),
            "https://www.superporn.com/es/video/example-clip",
        )

    def test_other_two_letter_locales(self):
        for locale in ("br", "nl", "fr", "it", "de"):
            with self.subTest(locale=locale):
                self.assertEqual(
                    canonical_video_url(f"/{locale}/video/clip", "https://www.superporn.com/hentai"),
                    f"https://www.superporn.com/{locale}/video/clip",
                )

    def test_locale_with_region(self):
        self.assertEqual(
            canonical_video_url("/pt-br/video/clip", "https://www.superporn.com/hentai"),
            "https://www.superporn.com/pt-br/video/clip",
        )

    def test_reject_series_and_listing(self):
        self.assertIsNone(canonical_video_url("/series/example", "https://www.superporn.com"))
        self.assertIsNone(canonical_video_url("/hentai/2", "https://www.superporn.com"))

    def test_reject_external_host(self):
        self.assertIsNone(canonical_video_url("https://example.com/video/clip", "https://www.superporn.com"))

    def test_reject_unrelated_path(self):
        self.assertIsNone(canonical_video_url("/es/videos/clip", "https://www.superporn.com"))


if __name__ == "__main__":
    unittest.main()
