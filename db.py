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

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone


DB_DIR = os.path.expanduser('~/state')
DB_PATH = os.path.join(DB_DIR, 'bot.db')


SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied TEXT NOT NULL
);
"""


# --- Migrations ------------------------------------------------------------
# Each migration has an integer version and runs exactly once, recorded in the
# schema_migrations table. A migration is either an SQL script (str) or a
# callable taking the open connection. To evolve the schema, APPEND a new
# (version, migration) entry below — never edit or renumber an applied one.

_MIGRATION_001_BASE = """
CREATE TABLE IF NOT EXISTS mentor_params (
    mentor TEXT PRIMARY KEY,
    params_json TEXT,
    updated TEXT
);

CREATE TABLE IF NOT EXISTS mentee_membership (
    mentor TEXT,
    mentee TEXT,
    first_seen TEXT,
    last_seen TEXT,
    PRIMARY KEY (mentor, mentee)
);

CREATE INDEX IF NOT EXISTS idx_membership_first_seen
    ON mentee_membership(mentor, first_seen);

CREATE TABLE IF NOT EXISTS digest_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _migration_002_add_page_url(conn):
    """Add mentor_params.page_url. Guarded with a PRAGMA check so it is safe on
    databases where an earlier build added the column outside this system."""
    cols = {row['name'] for row in conn.execute("PRAGMA table_info(mentor_params)")}
    if 'page_url' not in cols:
        conn.execute("ALTER TABLE mentor_params ADD COLUMN page_url TEXT")


_MIGRATION_003_USER_SCRIPTS = """
CREATE TABLE IF NOT EXISTS user_scripts (
    title TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    script_type TEXT NOT NULL,
    page_id INTEGER NOT NULL,
    rev_id INTEGER NOT NULL,
    rev_timestamp TEXT NOT NULL,
    content TEXT,
    updated TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_user_scripts_username ON user_scripts(username);

CREATE TABLE IF NOT EXISTS user_activity (
    username TEXT PRIMARY KEY,
    last_edit TEXT,
    updated TEXT NOT NULL
);
"""


MIGRATIONS = [
    (1, _MIGRATION_001_BASE),
    (2, _migration_002_add_page_url),
    (3, _MIGRATION_003_USER_SCRIPTS),
]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def applied_versions(conn):
    """Set of migration versions already recorded in the database."""
    conn.executescript(SCHEMA_MIGRATIONS_DDL)
    return {row['version'] for row in conn.execute("SELECT version FROM schema_migrations")}


def migrate(conn):
    """Apply pending migrations in version order, recording each in
    schema_migrations. Returns the versions applied this call (empty if the
    database was already up to date). Idempotent."""
    applied = applied_versions(conn)
    newly = []
    for version, migration in sorted(MIGRATIONS, key=lambda m: m[0]):
        if version in applied:
            continue
        if callable(migration):
            migration(conn)
        else:
            conn.executescript(migration)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied) VALUES (?, ?)",
            (version, _now()),
        )
        newly.append(version)
        print(f"[db] Zastosowano migrację {version}")
    return newly


def run_migrations():
    """Apply any pending migrations and return the sorted list of all applied
    versions. This is the single entry point for evolving the schema — the
    deploy workflow (migrate.py) and tests call it. Safe to run repeatedly.

    Migrations are NOT run implicitly on connect(); the bot assumes migrate.py
    has already run (it does, on every deploy)."""
    with connect() as conn:
        migrate(conn)
        return sorted(applied_versions(conn))


@contextmanager
def connect():
    os.makedirs(DB_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_params(mentor):
    with connect() as conn:
        row = conn.execute(
            "SELECT params_json FROM mentor_params WHERE mentor = ?",
            (mentor,),
        ).fetchone()
        if not row:
            return None
        return json.loads(row['params_json'])


def get_mentee_set(mentor):
    with connect() as conn:
        rows = conn.execute(
            "SELECT mentee FROM mentee_membership WHERE mentor = ?",
            (mentor,),
        )
        return {row['mentee'] for row in rows}


def update_mentor(mentor, params, current_mentees, first_seen_override=None,
                  page_url=None):
    """Update the mentor's params and reconcile mentee_membership rows.

    Returns (added, removed) sets — names new to this run and names no longer
    eligible. Inserts/updates happen atomically inside a single transaction.

    `first_seen_override` lets the migration backfill rows with a sentinel
    timestamp (e.g. epoch) so they don't appear as newcomers in the next digest.

    `page_url` is the full URL of the wiki page the template was found on; it is
    stored so per-mentor emails can link to the actual mentee-list page rather
    than a manually constructed one.
    """
    now = _now()
    first_seen = first_seen_override or now
    current = set(current_mentees)

    with connect() as conn:
        previous = {row['mentee'] for row in conn.execute(
            "SELECT mentee FROM mentee_membership WHERE mentor = ?",
            (mentor,),
        )}
        added = current - previous
        removed = previous - current

        if added:
            conn.executemany(
                "INSERT INTO mentee_membership (mentor, mentee, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?)",
                [(mentor, m, first_seen, now) for m in added],
            )

        if current:
            placeholders = ','.join(['?'] * len(current))
            conn.execute(
                f"UPDATE mentee_membership SET last_seen = ? "
                f"WHERE mentor = ? AND mentee IN ({placeholders})",
                (now, mentor, *current),
            )

        if removed:
            conn.executemany(
                "DELETE FROM mentee_membership WHERE mentor = ? AND mentee = ?",
                [(mentor, m) for m in removed],
            )

        conn.execute(
            "INSERT OR REPLACE INTO mentor_params (mentor, params_json, updated, page_url) "
            "VALUES (?, ?, ?, ?)",
            (mentor, json.dumps(params, sort_keys=True), now, page_url),
        )

    return added, removed


def get_page_url(mentor):
    """Return the stored wiki page URL for a mentor, or None if unknown."""
    with connect() as conn:
        row = conn.execute(
            "SELECT page_url FROM mentor_params WHERE mentor = ?",
            (mentor,),
        ).fetchone()
        return row['page_url'] if row else None


def get_newcomers_since(timestamp):
    """Return {mentor: [mentee, ...]} of rows whose first_seen >= timestamp."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT mentor, mentee, first_seen FROM mentee_membership "
            "WHERE first_seen >= ? ORDER BY mentor, mentee",
            (timestamp,),
        )
        result = {}
        for row in rows:
            result.setdefault(row['mentor'], []).append(row['mentee'])
        return result


def get_last_digest_time():
    with connect() as conn:
        row = conn.execute(
            "SELECT value FROM digest_meta WHERE key = 'last_digest_time'",
        ).fetchone()
        return row['value'] if row else None


def set_last_digest_time(timestamp=None):
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO digest_meta (key, value) VALUES (?, ?)",
            ('last_digest_time', timestamp or _now()),
        )


def get_user_script_revisions():
    """Return {title: rev_id} for every tracked user script, used to diff
    against a fresh SQL scan without re-fetching unchanged pages."""
    with connect() as conn:
        rows = conn.execute("SELECT title, rev_id FROM user_scripts")
        return {row['title']: row['rev_id'] for row in rows}


def upsert_user_script(title, username, script_type, page_id, rev_id, rev_timestamp,
                       content):
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO user_scripts "
            "(title, username, script_type, page_id, rev_id, rev_timestamp, content, "
            "updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (title, username, script_type, page_id, rev_id, rev_timestamp, content,
             _now()),
        )


def delete_user_scripts(titles):
    if not titles:
        return
    with connect() as conn:
        conn.executemany(
            "DELETE FROM user_scripts WHERE title = ?",
            [(t,) for t in titles],
        )


def upsert_user_activity(username, last_edit):
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO user_activity (username, last_edit, updated) "
            "VALUES (?, ?, ?)",
            (username, last_edit, _now()),
        )


def get_activity_usernames():
    with connect() as conn:
        rows = conn.execute("SELECT username FROM user_activity")
        return {row['username'] for row in rows}


def delete_user_activity(usernames):
    if not usernames:
        return
    with connect() as conn:
        conn.executemany(
            "DELETE FROM user_activity WHERE username = ?",
            [(u,) for u in usernames],
        )


def get_active_user_count(days):
    """Count users whose last plwiki edit is within `days` days of now."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime('%Y%m%d%H%M%S')
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM user_activity WHERE last_edit >= ?",
            (cutoff,),
        ).fetchone()
        return row['n']
