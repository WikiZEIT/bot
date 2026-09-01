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

"""Cross-process mutual exclusion for bot runs.

Two Toolforge jobs sweep the same category — `wikizeit-hourly` (`--new-only`)
and `wikizeit-daily` (`--summary`) — and Toolforge starts them when it sees
fit, not at the minute in the schedule. When they overlapped, both fetched the
same page, both saved it, and the loser got `EditConflictError`.

The lock is taken at *run* level rather than per page. The two jobs do not
collide on some pages, they duplicate the entire sweep, replica queries and
all; serializing the whole run removes the conflict and the wasted work in one
step, and there is no lock table or stale-entry expiry to maintain.

`fcntl.lockf` (POSIX record locks) is used rather than `flock`: the jobs run in
separate Kubernetes pods against an NFS-mounted tool home, possibly from
different nodes. NFS sends POSIX locks to the server unconditionally, whereas
`flock` is emulated client-side and its cross-client behaviour depends on the
mount's `local_lock` option. The kernel drops the lock when the holder exits —
including a hard kill — so a crashed run cannot wedge the bot with a stale
lock file.

Note that POSIX locks are per *process*: nesting `run_lock` inside itself would
silently succeed. The bot takes it exactly once, around the whole run.
"""

import errno
import fcntl
import os
import socket
import time
from contextlib import contextmanager
from datetime import datetime


LOCK_DIR = os.path.expanduser('~/state')
LOCK_PATH = os.path.join(LOCK_DIR, 'bot.lock')

POLL_INTERVAL = 5.0


class LockBusy(Exception):
    """Another run holds the lock and the wait budget ran out."""

    def __init__(self, path, holder=''):
        self.path = path
        self.holder = holder
        detail = f": {holder}" if holder else ''
        super().__init__(f"blokada {path} zajęta przez inny przebieg{detail}")


def _describe(info):
    """One-line description of this run, written into the lock file so a
    blocked run can report who is holding it."""
    stamp = datetime.now().isoformat(timespec='seconds')
    return f"pid={os.getpid()} host={socket.gethostname()} start={stamp} {info}".strip()


def _read_holder(fd):
    """Best-effort read of the current holder's description. Purely
    diagnostic — a holder that has taken the lock but not yet written its
    description reads back empty, which is better than reporting the previous
    holder's stale line (hence the truncate on release)."""
    try:
        return os.pread(fd, 4096, 0).decode('utf-8', 'replace').strip()
    except OSError:
        return ''


def _write_holder(fd, description):
    try:
        os.ftruncate(fd, 0)
        os.pwrite(fd, description.encode('utf-8'), 0)
    except OSError:
        pass  # the lock is held either way; the description is a nicety


@contextmanager
def run_lock(path=LOCK_PATH, wait=0, poll=POLL_INTERVAL, info=''):
    """Hold an exclusive run lock for the duration of the block.

    `wait` is how many seconds to keep retrying before giving up; the default
    of 0 means fail immediately. Raises `LockBusy` if the lock is held and the
    wait budget expires, so the caller decides whether that is fatal (a manual
    run) or a normal skip (the hourly job).
    """
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                # Locks [0, ∞) regardless of file position, so seeking around
                # to write the holder description cannot move the region.
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LockBusy(path, _read_holder(fd)) from None
                time.sleep(min(poll, remaining))

        _write_holder(fd, _describe(info))
        try:
            yield
        finally:
            _write_holder(fd, '')
            fcntl.lockf(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
