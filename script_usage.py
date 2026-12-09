# Copyright (C) 2026 Jakub T. Jankiewicz <https://jakub.jankiewicz.org/>
#
# This file is part of WikiZEIT Bot.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""Count how many users' skin scripts actually load a given user script, via
a live (not commented-out) `importScript(...)` or `mw.loader.load(...)` call,
against the `user_scripts` table `userscripts.py` keeps in sync.

Used by both `usage.py` (ad hoc CLI lookups) and `instalacje_skryptu.py`
(the `{{Instalacje skryptu}}` template handler).
"""

import re
from urllib.parse import quote

import db


def strip_comments(code):
    """Remove // and /* */ comments while respecting string literals, so a
    URL like 'https://example.com' inside a string is not mistaken for the
    start of a // comment."""
    result = []
    i = 0
    n = len(code)
    in_string = None
    while i < n:
        c = code[i]
        if in_string:
            result.append(c)
            if c == '\\' and i + 1 < n:
                result.append(code[i + 1])
                i += 2
                continue
            if c == in_string:
                in_string = None
            i += 1
            continue
        if c in ("'", '"', '`'):
            in_string = c
            result.append(c)
            i += 1
            continue
        if c == '/' and i + 1 < n and code[i + 1] == '/':
            j = code.find('\n', i)
            i = n if j == -1 else j
            continue
        if c == '/' and i + 1 < n and code[i + 1] == '*':
            j = code.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        result.append(c)
        i += 1
    return ''.join(result)


def title_variants(title):
    """Forms the target title might appear in, in source code or a URL.
    `quote()` with the default `safe='/'` leaves slashes unescaped (common in
    MediaWiki raw-action URLs); `safe=''` additionally covers encoders that
    percent-escape the slash too (`%2F`)."""
    spaced = title.replace('_', ' ')
    underscored = title.replace(' ', '_')
    variants = {
        spaced, underscored,
        quote(spaced), quote(underscored),
        quote(spaced, safe=''), quote(underscored, safe=''),
    }
    return {v.lower() for v in variants}


def references_target(code, title):
    """True if `code` (after stripping comments) calls importScript(title) or
    mw.loader.load(url) where url contains the target title in some form."""
    cleaned = strip_comments(code)
    variants = title_variants(title)

    for m in re.finditer(r"importScript\s*\(\s*(['\"])(.*?)\1", cleaned):
        if m.group(2).replace('_', ' ').lower() == title.replace('_', ' ').lower():
            return True

    for m in re.finditer(r"mw\.loader\.load\s*\(\s*(['\"])(.*?)\1", cleaned):
        url = m.group(2).lower()
        if any(v in url for v in variants):
            return True

    return False


def count_installations(title):
    """Return (user_count, pages): the number of distinct users whose stored
    script content has a live reference to `title`, and the list of their
    script page titles (one entry per page, so a user with both common.js
    and vector.js importing it contributes two entries but counts once in
    user_count)."""
    with db.connect() as conn:
        rows = conn.execute("SELECT username, title, content FROM user_scripts").fetchall()

    users = set()
    pages = []
    for row in rows:
        content = row['content'] or ''
        if references_target(content, title):
            users.add(row['username'])
            pages.append(row['title'])
    return len(users), pages
