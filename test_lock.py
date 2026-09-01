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

"""Tests for the cross-process run lock.

The lock only matters between separate processes (on Toolforge: the hourly and
daily jobs), and POSIX record locks are per-process — a second acquire inside
the same process succeeds by design. So every contention test here drives a
real child process rather than a second in-process acquire.

The child prints ACQUIRED or BUSY and then blocks on stdin, which lets the
parent control the release moment precisely instead of sleeping and hoping.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from unittest import mock

import lock


REPO_DIR = os.path.dirname(os.path.abspath(__file__))

# Acquire `path`, announce the outcome, then hold the lock until the parent
# writes a line to stdin. `wait` seconds are passed to run_lock.
CHILD_SOURCE = """
import sys
import lock

path, wait, info = sys.argv[1], float(sys.argv[2]), sys.argv[3]
try:
    with lock.run_lock(path=path, wait=wait, info=info):
        sys.stdout.write('ACQUIRED\\n')
        sys.stdout.flush()
        sys.stdin.readline()
except lock.LockBusy as exc:
    sys.stdout.write('BUSY %s\\n' % exc)
    sys.stdout.flush()
"""


class RunLockTest(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(prefix='test-bot-', suffix='.lock')
        os.close(fd)
        os.unlink(self.path)  # run_lock must create it itself
        self.children = []

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait()
            for pipe in (child.stdin, child.stdout):
                if pipe and not pipe.closed:
                    pipe.close()
        shutil.rmtree(self.path + '.d', ignore_errors=True)
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def spawn(self, wait=0, info='child'):
        """Start a child that tries to take the lock. Returns (proc, outcome)
        where outcome is the first line it printed."""
        child = subprocess.Popen(
            [sys.executable, '-c', CHILD_SOURCE, self.path, str(wait), info],
            cwd=REPO_DIR,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.children.append(child)
        # The child either prints a line or dies; either way readline returns
        # promptly, so this cannot hang the suite.
        return child, child.stdout.readline().strip()

    def release(self, child):
        child.stdin.write('\n')
        child.stdin.flush()
        child.wait(timeout=10)

    def test_acquires_when_free(self):
        with lock.run_lock(path=self.path):
            self.assertTrue(os.path.exists(self.path))

    def test_second_process_is_busy_while_held(self):
        with lock.run_lock(path=self.path, info='parent'):
            _, outcome = self.spawn()
        self.assertTrue(outcome.startswith('BUSY'), outcome)

    def test_second_process_acquires_after_release(self):
        with lock.run_lock(path=self.path):
            pass
        _, outcome = self.spawn()
        self.assertEqual(outcome, 'ACQUIRED')

    def test_busy_reports_the_holder(self):
        child, outcome = self.spawn(info='--new-only')
        self.assertEqual(outcome, 'ACQUIRED')
        with self.assertRaises(lock.LockBusy) as caught:
            with lock.run_lock(path=self.path):
                pass
        self.assertIn('--new-only', str(caught.exception))
        self.assertIn(str(child.pid), str(caught.exception))

    def test_zero_wait_does_not_block(self):
        child, outcome = self.spawn()
        self.assertEqual(outcome, 'ACQUIRED')
        started = time.monotonic()
        with self.assertRaises(lock.LockBusy):
            with lock.run_lock(path=self.path, wait=0):
                pass
        self.assertLess(time.monotonic() - started, 1.0)

    def test_wait_times_out_when_never_released(self):
        child, outcome = self.spawn()
        self.assertEqual(outcome, 'ACQUIRED')
        started = time.monotonic()
        with self.assertRaises(lock.LockBusy):
            with lock.run_lock(path=self.path, wait=0.5, poll=0.05):
                pass
        self.assertGreaterEqual(time.monotonic() - started, 0.5)

    def test_wait_acquires_once_the_holder_releases(self):
        child, outcome = self.spawn()
        self.assertEqual(outcome, 'ACQUIRED')

        # Hand the lock over mid-wait: the parent starts waiting, the child
        # releases, and the parent must pick it up rather than time out.
        acquired = []
        self.release(child)
        with lock.run_lock(path=self.path, wait=5, poll=0.05):
            acquired.append(True)
        self.assertEqual(acquired, [True])

    def test_lock_survives_holder_being_killed(self):
        child, outcome = self.spawn()
        self.assertEqual(outcome, 'ACQUIRED')
        child.send_signal(signal.SIGKILL)
        child.wait(timeout=10)
        # The kernel drops the record lock when the process dies, so no stale
        # lock file can wedge the bot permanently.
        with lock.run_lock(path=self.path, wait=5, poll=0.05):
            pass

    def test_holder_info_is_cleared_on_release(self):
        with lock.run_lock(path=self.path, info='--summary'):
            pass
        with open(self.path, encoding='utf-8') as f:
            self.assertEqual(f.read(), '')

    def test_lock_released_when_body_raises(self):
        with self.assertRaises(ValueError):
            with lock.run_lock(path=self.path):
                raise ValueError('boom')
        _, outcome = self.spawn()
        self.assertEqual(outcome, 'ACQUIRED')

    def test_creates_missing_parent_directory(self):
        nested = os.path.join(self.path + '.d', 'state', 'bot.lock')
        with lock.run_lock(path=nested):
            self.assertTrue(os.path.exists(nested))


class BotRunLockTest(unittest.TestCase):
    """How bot.main() reacts to the lock, independent of the locking mechanics
    covered above."""

    def setUp(self):
        import bot
        self.bot = bot

    @contextmanager
    def patched(self, busy=False):
        """Replace bot's run_lock and run with recording doubles."""
        calls = {'lock': [], 'run': []}

        @contextmanager
        def fake_lock(wait=0, info='', **kwargs):
            calls['lock'].append({'wait': wait, 'info': info})
            if busy:
                raise lock.LockBusy('/tmp/bot.lock', 'pid=1 --summary')
            yield

        def fake_run(**kwargs):
            calls['run'].append(kwargs)

        with mock.patch.object(self.bot, 'run_lock', fake_lock), \
                mock.patch.object(self.bot, 'run', fake_run):
            yield calls

    def test_run_happens_inside_the_lock(self):
        with self.patched() as calls:
            self.bot.main(new_only=True)
        self.assertEqual(len(calls['lock']), 1)
        self.assertEqual(len(calls['run']), 1)
        self.assertTrue(calls['run'][0]['new_only'])

    def test_busy_lock_skips_the_sweep_without_raising(self):
        with self.patched(busy=True) as calls:
            self.bot.main(new_only=True)
        # The whole point: a blocked run must not touch any wiki page.
        self.assertEqual(calls['run'], [])

    def test_wait_for_lock_is_passed_through(self):
        with self.patched() as calls:
            self.bot.main(send_summary=True, wait_for_lock=1800)
        self.assertEqual(calls['lock'][0]['wait'], 1800)

    def test_lock_info_records_the_run_flags(self):
        with self.patched() as calls:
            self.bot.main(new_only=True, send_summary=True)
        self.assertEqual(calls['lock'][0]['info'], '--new-only --summary')

    def test_failures_still_propagate(self):
        def boom(**kwargs):
            raise RuntimeError('boom')

        @contextmanager
        def fake_lock(**kwargs):
            yield

        with mock.patch.object(self.bot, 'run_lock', fake_lock), \
                mock.patch.object(self.bot, 'run', boom):
            with self.assertRaises(RuntimeError):
                self.bot.main()

    def test_cli_exposes_wait_for_lock(self):
        result = subprocess.run(
            [sys.executable, 'bot.py', '--help'],
            cwd=REPO_DIR,
            env={**os.environ, 'PYWIKIBOT_NO_USER_CONFIG': '1'},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--wait-for-lock', result.stdout)


if __name__ == '__main__':
    unittest.main()
