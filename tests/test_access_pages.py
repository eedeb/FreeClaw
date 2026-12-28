"""Pages where who gets in is set: the fast browser loop leaves their Save to
the agent, which answers to the person.

    python -m unittest tests.test_access_pages
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.jev as jev  # noqa: E402


class TestAccessPages(unittest.TestCase):
    def test_a_save_there(self):
        for text, url, title in (
                ("Save", "https://console.tailscale.com/admin/acls/diff", "JSON editor - Tailscale"),
                ("Add SSH key", "https://github.com/settings/ssh/new", "Add new SSH keys"),
                ("Create token", "https://dash.example.com/account/api-tokens", "API Tokens"),
                ("Invite", "https://example.com/settings/members", "Members")):
            self.assertTrue(jev.changes_access(text, url, title), url)

    def test_everything_else(self):
        for text, url, title in (
                ("Add to cart", "https://www.amazon.com/Home-Security-Camera/dp/B0", "Home Security Camera"),
                ("Edit file", "https://console.tailscale.com/admin/acls/file", "JSON editor"),
                ("Save", "https://docs.example.com/notes/1", "My notes"),
                ("Create", "https://example.com/new?next=/settings/security", "New post"),
                ("Save", "https://example.com/settings/appearance", "Theme")):
            self.assertFalse(jev.changes_access(text, url, title), url)

    def test_the_loop_is_not_offered_it(self):
        page = {"url": "https://console.tailscale.com/admin/acls/diff", "title": "JSON editor"}
        self.assertTrue(jev._off_limits({"kind": "button", "text": "Save"}, page))
        self.assertFalse(jev._off_limits({"kind": "button", "text": "Preview changes"}, page))
        self.assertTrue(jev._off_limits({"kind": "button", "text": "Buy now"}, {"url": "https://shop.example/"}))


if __name__ == "__main__":
    unittest.main()
