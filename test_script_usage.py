#!/usr/bin/env python
# Copyright (C) 2026 Jakub T. Jankiewicz <https://jakub.jankiewicz.org/>
#
# Licensed under the GNU AGPL v3 or later. See LICENSE.

"""Tests for `script_usage.py` — comment-stripping, importScript/mw.loader.load
detection, and the `count_installations` DB round trip.

Run: `python -m unittest test_script_usage.py`.
"""

import os
import shutil
import tempfile
import unittest

import db
import script_usage


class StripCommentsTests(unittest.TestCase):
    def test_line_comment_removed(self):
        self.assertEqual(script_usage.strip_comments("a = 1; // b = 2\n"),
                         "a = 1; \n")

    def test_block_comment_removed(self):
        self.assertEqual(script_usage.strip_comments("a /* x */ = 1"), "a  = 1")

    def test_url_with_double_slash_inside_string_survives(self):
        code = "mw.loader.load('https://example.com/x.js');"
        self.assertEqual(script_usage.strip_comments(code), code)

    def test_commented_call_is_removed(self):
        code = "//importScript('Foo/bar.js');\nimportScript('Foo/baz.js');"
        cleaned = script_usage.strip_comments(code)
        self.assertNotIn("bar.js", cleaned)
        self.assertIn("baz.js", cleaned)


class ReferencesTargetTests(unittest.TestCase):
    TITLE = "Wikipedysta:Jcubic/citationHelper.js"

    def test_direct_import_script(self):
        code = "importScript('Wikipedysta:Jcubic/citationHelper.js');"
        self.assertTrue(script_usage.references_target(code, self.TITLE))

    def test_commented_out_import_is_ignored(self):
        code = "//importScript('Wikipedysta:Jcubic/citationHelper.js');"
        self.assertFalse(script_usage.references_target(code, self.TITLE))

    def test_block_commented_import_is_ignored(self):
        code = "/* importScript('Wikipedysta:Jcubic/citationHelper.js'); */"
        self.assertFalse(script_usage.references_target(code, self.TITLE))

    def test_mw_loader_load_with_url(self):
        code = ("mw.loader.load('https://pl.wikipedia.org/w/index.php?"
                "title=Wikipedysta:Jcubic/citationHelper.js&action=raw');")
        self.assertTrue(script_usage.references_target(code, self.TITLE))

    def test_mw_loader_load_url_encoded_title(self):
        code = ("mw.loader.load('https://pl.wikipedia.org/w/index.php?"
                "title=Wikipedysta%3AJcubic%2FcitationHelper.js&action=raw');")
        self.assertTrue(script_usage.references_target(code, self.TITLE))

    def test_unrelated_script_does_not_match(self):
        code = "importScript('Wikipedysta:Someone/other.js');"
        self.assertFalse(script_usage.references_target(code, self.TITLE))

    def test_underscore_vs_space_in_title_matches(self):
        code = "importScript('Wikipedysta:Jcubic/citationHelper.js');"
        self.assertTrue(
            script_usage.references_target(code, "Wikipedysta:Jcubic/citationHelper.js")
        )


class CountInstallationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_dir, self._orig_path = db.DB_DIR, db.DB_PATH
        db.DB_DIR = self.tmp
        db.DB_PATH = os.path.join(self.tmp, 'bot.db')
        db.run_migrations()

    def tearDown(self):
        db.DB_DIR, db.DB_PATH = self._orig_dir, self._orig_path
        shutil.rmtree(self.tmp)

    def _add_script(self, title, username, content):
        db.upsert_user_script(
            title=title, username=username, script_type='common.js',
            page_id=1, rev_id=1, rev_timestamp='20260101000000', content=content,
        )

    def test_counts_distinct_users(self):
        target = "Wikipedysta:Jcubic/citationHelper.js"
        self._add_script('Wikipedysta:Alice/common.js', 'Alice',
                         f"importScript('{target}');")
        self._add_script('Wikipedysta:Bob/common.js', 'Bob',
                         f"//importScript('{target}');")  # commented out
        self._add_script('Wikipedysta:Carol/common.js', 'Carol',
                         "importScript('Wikipedysta:Other/thing.js');")

        count, pages = script_usage.count_installations(target)
        self.assertEqual(count, 1)
        self.assertEqual(pages, ['Wikipedysta:Alice/common.js'])

    def test_same_user_two_pages_counts_once(self):
        target = "Wikipedysta:Jcubic/citationHelper.js"
        self._add_script('Wikipedysta:Alice/common.js', 'Alice',
                         f"importScript('{target}');")
        self._add_script('Wikipedysta:Alice/vector.js', 'Alice',
                         f"importScript('{target}');")

        count, pages = script_usage.count_installations(target)
        self.assertEqual(count, 1)
        self.assertEqual(len(pages), 2)


if __name__ == '__main__':
    unittest.main()
