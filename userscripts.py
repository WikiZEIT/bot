#!/usr/bin/env python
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

"""Daily sync of every Polish Wikipedia user skin-script page into
`~/state/bot.db`, so later tooling can look at script usage without hitting
Wikimedia servers.

Discovery is a direct SQL query against the Toolforge replica's `page` /
`revision` tables (same approach as `fotografia.py` / `podopieczni.py`) —
`pywikibot.pagegenerators` has no server-side title-suffix filter, so it
would mean pulling every page in the user namespace from the API just to
discard almost all of them. `pywikibot` is only used afterwards, to fetch
content for pages whose last revision changed, via `Page` objects built
straight from the SQL rows and `Site.preloadpages`.

Run: `python userscripts.py` (daily, via its own Toolforge job).
"""

import argparse
import os
import re
from datetime import datetime

import pymysql
import pymysql.cursors
import pywikibot

import db
from lock import LOCK_DIR, LockBusy, run_lock
from podopieczni import fetch_user_info_sql


SCRIPT_SUFFIXES = [
    'common.js', 'vector.js', 'vector-2022.js', 'monobook.js',
    'minerva.js', 'timeless.js', 'modern.js', 'cologneblue.js',
]
USER_NAMESPACE = 2

REPLICA_HOST = 'plwiki.analytics.db.svc.wikimedia.cloud'
REPLICA_DB = 'plwiki_p'
REPLICA_CNF = os.path.expanduser('~/replica.my.cnf')

LOCK_PATH = os.path.join(LOCK_DIR, 'userscripts.lock')


def _split_title(raw_title):
    """('Foo/common.js') -> ('Foo', 'common.js'). Returns (None, None) when the
    title doesn't end with one of SCRIPT_SUFFIXES as a subpage (defensive —
    the SQL query already restricts this)."""
    suffix = next((s for s in SCRIPT_SUFFIXES if raw_title.endswith('/' + s)), None)
    if suffix is None:
        return None, None
    username = raw_title.partition('/')[0]
    if not username:
        return None, None
    return username, suffix


def _decode(value):
    return value.decode('utf-8') if isinstance(value, (bytes, bytearray)) else value


def fetch_candidate_pages(site):
    """Query the replica for every user-namespace page whose title ends with
    one of SCRIPT_SUFFIXES, together with its own last revision. Returns a
    list of dicts: page (pywikibot.Page), username, script_type, page_id,
    rev_id, rev_timestamp."""
    escaped = '|'.join(re.escape(s) for s in SCRIPT_SUFFIXES)
    pattern = f"/({escaped})$"

    conn = pymysql.connect(
        read_default_file=REPLICA_CNF,
        host=REPLICA_HOST,
        database=REPLICA_DB,
        charset='utf8mb4',
        cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT p.page_id, p.page_title, p.page_latest, r.rev_timestamp
                FROM page p
                JOIN revision r ON r.rev_id = p.page_latest
                WHERE p.page_namespace = %s
                AND p.page_title REGEXP %s
                """,
                (USER_NAMESPACE, pattern.encode('utf-8')),
            )
            rows = cursor.fetchall()
    finally:
        conn.close()

    candidates = []
    for row in rows:
        raw_title = _decode(row['page_title']).replace('_', ' ')
        username, script_type = _split_title(raw_title)
        if script_type is None:
            continue
        page = pywikibot.Page(site, raw_title, ns=USER_NAMESPACE)
        candidates.append({
            'page': page,
            'username': username,
            'script_type': script_type,
            'page_id': row['page_id'],
            'rev_id': row['page_latest'],
            'rev_timestamp': _decode(row['rev_timestamp']),
        })
    return candidates


def diff_candidates(candidates, stored_revisions):
    """Pure diff: (to_fetch, to_delete).

    to_fetch: candidates that are new or whose rev_id differs from the
    stored one — these get their content re-fetched via the API.
    to_delete: stored titles no longer present among the candidates — the
    page disappeared (deleted, renamed, or no longer matches a suffix).
    """
    current_titles = {c['page'].title() for c in candidates}
    to_fetch = [
        c for c in candidates
        if stored_revisions.get(c['page'].title()) != c['rev_id']
    ]
    to_delete = [t for t in stored_revisions if t not in current_titles]
    return to_fetch, to_delete


def sync(site):
    candidates = fetch_candidate_pages(site)
    stored_revisions = db.get_user_script_revisions()

    to_fetch, to_delete = diff_candidates(candidates, stored_revisions)

    if to_delete:
        db.delete_user_scripts(to_delete)
        pywikibot.output(f"Usunięto {len(to_delete)} zniknionych skryptów")

    if to_fetch:
        by_title = {c['page'].title(): c for c in to_fetch}
        pages = [c['page'] for c in to_fetch]
        # groupsize=None resolves to site.maxlimit (500 for a flagged bot,
        # 50 otherwise) — self-adjusting, unlike pagegenerators.PreloadingGenerator
        # whose default groupsize=50 would silently cap every batch at 50.
        for page in site.preloadpages(pages, groupsize=None):
            meta = by_title[page.title()]
            db.upsert_user_script(
                title=page.title(),
                username=meta['username'],
                script_type=meta['script_type'],
                page_id=meta['page_id'],
                rev_id=meta['rev_id'],
                rev_timestamp=meta['rev_timestamp'],
                content=page.text,
            )
        pywikibot.output(f"Zaktualizowano {len(to_fetch)} skryptów")

    usernames = sorted({c['username'] for c in candidates})
    info = fetch_user_info_sql(usernames)
    for username in usernames:
        last_edit = info.get(username, {}).get('last_edit')
        db.upsert_user_activity(username, last_edit)

    # Prune activity rows for users who no longer have ANY tracked script
    # page (all of theirs disappeared) — otherwise departed/renamed users
    # would keep inflating the active-user count forever.
    stale_usernames = db.get_activity_usernames() - set(usernames)
    if stale_usernames:
        db.delete_user_activity(stale_usernames)
        pywikibot.output(f"Usunięto aktywność {len(stale_usernames)} użytkowników")


def main(wait_for_lock=0):
    start = datetime.now()
    pywikibot.output(f"==== START userscripts {start.isoformat(timespec='seconds')} ====")
    try:
        with run_lock(path=LOCK_PATH, wait=wait_for_lock, info='userscripts'):
            site = pywikibot.Site('pl', 'wikipedia')
            sync(site)
    except LockBusy as exc:
        pywikibot.output(f"Pomijam przebieg — {exc}")
        return
    end = datetime.now()
    pywikibot.output(
        f"==== KONIEC userscripts {end.isoformat(timespec='seconds')} czas={end - start} ===="
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Synchronizacja skryptów użytkowników do SQLite.")
    parser.add_argument(
        '--wait-for-lock',
        type=float,
        default=0,
        metavar='SECONDS',
        help="Wait up to SECONDS for a concurrent run to finish instead of skipping this one.",
    )
    args = parser.parse_args()
    try:
        main(wait_for_lock=args.wait_for_lock)
    except KeyboardInterrupt:
        pass
