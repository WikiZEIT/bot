#!/usr/bin/env python
# Copyright (C) 2026 Jakub T. Jankiewicz <https://jakub.jankiewicz.org/>
#
# Licensed under the GNU AGPL v3 or later. See LICENSE.

"""Tests for `instalacje_skryptu.py` — the `{{Instalacje skryptu}}` handler
that rewrites its own `licznik=` param. `script_usage.count_installations`
is monkeypatched so these tests don't need a real database.

Run: `python -m unittest test_instalacje_skryptu.py`.
"""

import unittest
from dataclasses import dataclass
from unittest.mock import patch

from instalacje_skryptu import InstalacjeSkryptuHandler


@dataclass
class FakePage:
    text: str


class HandleTests(unittest.TestCase):
    def setUp(self):
        self.handler = InstalacjeSkryptuHandler()

    def test_no_path_param_returns_no_writes(self):
        page = FakePage(text="{{Instalacje skryptu|nazwa=X}}")
        writes, commit = self.handler.handle(None, page, {'nazwa': 'X'})
        self.assertEqual(writes, [])
        self.assertIsNone(commit)

    @patch('instalacje_skryptu.script_usage.count_installations', return_value=(5, []))
    def test_licznik_appended_when_absent(self, _mock):
        page = FakePage(
            text="{{Instalacje skryptu|nazwa=CitationHelper "
                 "|ścieżka=Wikipedysta:Jcubic/citationHelper.js}}"
        )
        params = {'nazwa': 'CitationHelper', 'ścieżka': 'Wikipedysta:Jcubic/citationHelper.js'}
        writes, commit = self.handler.handle(None, page, params)

        self.assertEqual(len(writes), 1)
        write = writes[0]
        self.assertTrue(write.raw)
        self.assertIsNone(commit)
        self.assertEqual(
            write.body,
            "{{Instalacje skryptu|nazwa=CitationHelper "
            "|ścieżka=Wikipedysta:Jcubic/citationHelper.js |licznik=5}}",
        )

    @patch('instalacje_skryptu.script_usage.count_installations', return_value=(7, []))
    def test_licznik_updated_in_place(self, _mock):
        page = FakePage(
            text="{{Instalacje skryptu|nazwa=X |ścieżka=Y |licznik=3}}"
        )
        params = {'nazwa': 'X', 'ścieżka': 'Y', 'licznik': '3'}
        writes, _ = self.handler.handle(None, page, params)

        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0].body, "{{Instalacje skryptu|nazwa=X |ścieżka=Y |licznik=7}}")

    @patch('instalacje_skryptu.script_usage.count_installations', return_value=(3, []))
    def test_unchanged_count_produces_no_writes(self, _mock):
        page = FakePage(
            text="{{Instalacje skryptu|nazwa=X |ścieżka=Y |licznik=3}}"
        )
        params = {'nazwa': 'X', 'ścieżka': 'Y', 'licznik': '3'}
        writes, commit = self.handler.handle(None, page, params)

        self.assertEqual(writes, [])
        self.assertIsNone(commit)

    @patch('instalacje_skryptu.script_usage.count_installations', return_value=(1, []))
    def test_surrounding_text_outside_template_is_preserved(self, _mock):
        page = FakePage(
            text="Przed.\n{{Instalacje skryptu|nazwa=X |ścieżka=Y}}\nPo."
        )
        params = {'nazwa': 'X', 'ścieżka': 'Y'}
        writes, _ = self.handler.handle(None, page, params)

        self.assertEqual(
            writes[0].body,
            "Przed.\n{{Instalacje skryptu|nazwa=X |ścieżka=Y |licznik=1}}\nPo.",
        )


if __name__ == '__main__':
    unittest.main()
