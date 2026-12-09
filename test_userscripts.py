#!/usr/bin/env python
# Copyright (C) 2026 Jakub T. Jankiewicz <https://jakub.jankiewicz.org/>
#
# Licensed under the GNU AGPL v3 or later. See LICENSE.

"""Tests for the pure logic in `userscripts.py` — title/username splitting and
the fetch/delete diff — that don't need a replica connection or a live wiki.

Run: `python -m unittest test_userscripts.py`.
"""

import unittest
from dataclasses import dataclass

from userscripts import diff_candidates, _split_title


@dataclass
class FakePage:
    _title: str

    def title(self):
        return self._title


def make_candidate(title, rev_id, username='Foo', script_type='common.js'):
    return {
        'page': FakePage(title),
        'username': username,
        'script_type': script_type,
        'page_id': 1,
        'rev_id': rev_id,
        'rev_timestamp': '20260101000000',
    }


class SplitTitleTests(unittest.TestCase):
    def test_direct_subpage(self):
        self.assertEqual(_split_title('Foo/common.js'), ('Foo', 'common.js'))

    def test_vector_2022(self):
        self.assertEqual(_split_title('Bar/vector-2022.js'), ('Bar', 'vector-2022.js'))

    def test_nested_subpage(self):
        self.assertEqual(_split_title('Foo/skrypty/vector.js'), ('Foo', 'vector.js'))

    def test_not_a_script_page(self):
        self.assertEqual(_split_title('Foo/notes.txt'), (None, None))

    def test_no_slash(self):
        self.assertEqual(_split_title('common.js'), (None, None))


class DiffCandidatesTests(unittest.TestCase):
    def test_new_page_is_fetched(self):
        candidates = [make_candidate('Wikipedysta:Foo/common.js', rev_id=10)]
        to_fetch, to_delete = diff_candidates(candidates, stored_revisions={})
        self.assertEqual([c['page'].title() for c in to_fetch], ['Wikipedysta:Foo/common.js'])
        self.assertEqual(to_delete, [])

    def test_changed_revision_is_fetched(self):
        candidates = [make_candidate('Wikipedysta:Foo/common.js', rev_id=20)]
        stored = {'Wikipedysta:Foo/common.js': 10}
        to_fetch, to_delete = diff_candidates(candidates, stored)
        self.assertEqual(len(to_fetch), 1)
        self.assertEqual(to_delete, [])

    def test_unchanged_revision_is_skipped(self):
        candidates = [make_candidate('Wikipedysta:Foo/common.js', rev_id=10)]
        stored = {'Wikipedysta:Foo/common.js': 10}
        to_fetch, to_delete = diff_candidates(candidates, stored)
        self.assertEqual(to_fetch, [])
        self.assertEqual(to_delete, [])

    def test_disappeared_page_is_deleted(self):
        candidates = []
        stored = {'Wikipedysta:Foo/common.js': 10}
        to_fetch, to_delete = diff_candidates(candidates, stored)
        self.assertEqual(to_fetch, [])
        self.assertEqual(to_delete, ['Wikipedysta:Foo/common.js'])

    def test_mixed(self):
        candidates = [
            make_candidate('Wikipedysta:Foo/common.js', rev_id=10),   # unchanged
            make_candidate('Wikipedysta:Bar/vector.js', rev_id=99),   # changed
        ]
        stored = {
            'Wikipedysta:Foo/common.js': 10,
            'Wikipedysta:Bar/vector.js': 50,
            'Wikipedysta:Baz/minerva.js': 5,   # disappeared
        }
        to_fetch, to_delete = diff_candidates(candidates, stored)
        self.assertEqual([c['page'].title() for c in to_fetch], ['Wikipedysta:Bar/vector.js'])
        self.assertEqual(to_delete, ['Wikipedysta:Baz/minerva.js'])


if __name__ == '__main__':
    unittest.main()
