import unittest
from unittest import mock

from camremote.core import updates

PAGE = f"https://github.com/{updates.REPOSITORY}/releases/tag/v0.3.0"


class TestUpdates(unittest.TestCase):
    def test_only_a_higher_published_version_is_announced(self):
        self.assertEqual(updates.newer({"tag_name": "v0.3.0", "html_url": PAGE}, "0.2.0"),
                         updates.Release("0.3.0", PAGE))
        self.assertEqual(updates.newer({"tag_name": "v0.10.0"}, "0.9.0").version, "0.10.0")
        for data in ({"tag_name": "v0.2.0"}, {"tag_name": "v0.1.9"}, {"tag_name": "nightly"}, {},
                     {"tag_name": "v9.0.0", "draft": True}, {"tag_name": "v9.0.0", "prerelease": True}):
            self.assertIsNone(updates.newer(data, "0.2.0"), data)

    def test_never_opens_a_page_outside_the_repository(self):
        release = updates.newer({"tag_name": "v1.0.0", "html_url": "https://example.com/x.exe"}, "0.2.0")
        self.assertEqual(release.url, updates.PAGE)

    def test_without_internet_says_nothing(self):
        with mock.patch.object(updates.urllib.request, "urlopen", side_effect=OSError("sin red")):
            self.assertIsNone(updates.check())


if __name__ == "__main__":
    unittest.main()
