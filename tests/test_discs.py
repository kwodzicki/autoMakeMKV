"""
Tests for handling discs, from inserting a disc to the final files

"""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from automakemkv.ui import metadata
from automakemkv.watchdogs import RUNNING

from .disc_case import DiscCase

MAIN = 'tmdb603..mkv'
EXTRA = 'tmdb603.Making Of-other.mkv'
TITLES = {0: '', 2: 'Making Of'}
VIDEOS = {MAIN: 'title 0', EXTRA: 'title 2'}


class TestRip(DiscCase):

    def test_single_title(self) -> None:
        dev = self.disc({1: ''}, dvd=True)
        handler = self.insert(dev)
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.videos(), {MAIN: 'title 1'})
        self.assertEqual(self.results, ['success'])
        self.eject.assert_called_once_with(['eject', dev])
        self.assertEqual(len(self.progress), 0)

    def test_multiple_titles(self) -> None:
        """Disc is backed up and backup is removed after extraction"""

        for num, dvd in enumerate((False, True)):
            with self.subTest(dvd=dvd):
                handler = self.insert(self.disc(TITLES, num=num, dvd=dvd))
                self.rip(handler)
                self.finish(handler)
                self.assertEqual(self.videos(), VIDEOS)
                self.assertEqual(self.backups(), [])
                self.assertNotIn('failure', self.results)
                self.assertEqual(len(self.progress), 0)
                for path in self.outdir.glob('*.mkv'):
                    path.unlink()

    def test_drive_not_found(self) -> None:
        self.flag('no_drive')
        handler = self.insert(self.disc(TITLES))
        with self.assertLogs('automakemkv', 'ERROR'):
            self.rip(handler)
            self.finish(handler)
        self.assertEqual(self.results, ['failure'])


class TestCancel(DiscCase):
    """Cancel must stop the correct rip and no others"""

    def cancel_first(self, titles: dict[int, str]) -> None:
        """
        Start two rips and cancel the first

        Arguments:
            titles (dict): Titles to rip from the first disc. If more than one,
                then will be cancelled while extracting from the backup.

        """

        first = self.insert(self.disc(titles))
        self.rip(first)
        if len(titles) > 1:
            thread = self.wait_for(lambda: first.extractor, 'extractor')
        else:
            thread = self.wait_for(lambda: first.ripper, 'ripper')
        proc = self.wait_for(lambda: thread.proc, 'first process')

        self.flag('hold_makemkvcon')
        second = self.insert(self.disc({1: 'Other'}, num=1))
        self.rip(second)
        other = self.wait_for(lambda: second.ripper.proc, 'second process')
        self.wait_for(lambda: len(self.progress) == 2, 'progress')

        source = first.backup_path or first.dev
        self.progress.get_widget(source).CANCEL.emit()
        self.finish(first)
        self.assertIsNotNone(proc.poll())
        self.assertIsNone(other.poll())
        self.assertEqual(self.results[-1], 'failure')

        self.flag('hold_makemkvcon', False)
        self.finish(second)
        self.assertEqual(self.results[-1], 'success')
        self.assertEqual(self.videos(), {'tmdb603.Other-other.mkv': 'title 1'})
        self.assertEqual(len(self.progress), 0)

    def test_cancel_rip(self) -> None:
        self.flag('hold_makemkvcon')
        self.cancel_first({0: ''})

    def test_cancel_extract(self) -> None:
        self.flag('hold_mkvmerge')
        self.cancel_first(TITLES)
        self.assertEqual(len(self.backups()), 1)


class TestBackupThenTag(DiscCase):

    def existing_backup(self) -> None:
        """
        Insert disc, back it up, and then ignore it

        The disc is then inserted again, so that a backup exists when the test
        requests a backup then tag. The handler attribute is for the new disc.

        """

        dev = self.disc()
        handler = self.insert(dev)
        self.editor(handler, TITLES).backup_then_tag()
        self.wait_for(lambda: handler.backup_path, 'backup')
        self.editor(handler, TITLES).done(metadata.IGNORE)
        self.finish(handler)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.calls(' backup '), 1)
        self.use_existing.assert_not_called()

        self.handler = self.insert(dev)
        options = self.wait_for(lambda: self.handler.options, 'options')
        options.stop_timer()
        options.done(metadata.OPEN)
        self.editor(self.handler, TITLES).backup_then_tag()
        self.use_existing.assert_called_once()

    def test_new_backup(self) -> None:
        handler = self.insert(self.disc())
        self.editor(handler, TITLES).backup_then_tag()
        self.wait_for(lambda: handler.backup_path, 'backup')
        self.eject.assert_not_called()
        self.editor(handler, TITLES).save(rip=True)
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertEqual(self.backups(), [])
        self.eject.assert_called_once()

    def test_use_existing(self) -> None:
        """Tagging window opens and backup is kept until titles extracted"""

        self.existing_backup()
        editor = self.editor(self.handler, TITLES)
        self.assertEqual(len(self.backups()), 1)
        self.eject.assert_not_called()

        editor.save(rip=True)
        self.rip(self.handler)
        self.finish(self.handler)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.calls(' backup '), 1)
        self.eject.assert_called_once()

    def test_no_titles(self) -> None:
        """Backup is kept and nothing is added to the progress window"""

        self.existing_backup()
        self.editor(self.handler, TITLES).save(rip=True)
        added = []
        self.progress.MKV_ADD_DISC.connect(lambda dev, *_: added.append(dev))
        with self.assertLogs('automakemkv', 'WARNING'):
            self.rip(self.handler, checked=False)
            self.finish(self.handler)
        self.assertEqual(self.videos(), {})
        self.assertEqual(len(self.backups()), 1)
        # Adding and then removing right away can abort the app
        self.assertEqual(added, [])

    def test_backup_fails(self) -> None:
        self.flag('fail_backup')
        handler = self.insert(self.disc())
        with self.assertLogs('automakemkv', 'WARNING'):
            self.editor(handler, TITLES).backup_then_tag()
            self.finish(handler)
        self.assertEqual(self.results, ['failure'])
        self.assertEqual(self.backups(), [])

    def test_drive_not_found(self) -> None:
        self.flag('no_drive')
        handler = self.insert(self.disc())
        with self.assertLogs('automakemkv', 'ERROR'):
            self.editor(handler, TITLES).backup_then_tag()
            self.finish(handler)
        self.assertEqual(self.results, ['failure'])


class TestInsert(unittest.TestCase):

    def test_slow_mount_thread(self) -> None:
        """
        Mount point thread is slow to finish

        Deleting a running thread aborts the app, so this is run in a
        separate process.

        """

        res = subprocess.run(
            [sys.executable, '-m', 'tests.slow_mount'],
            cwd=Path(__file__).parents[1],
            env={**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path)},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Uses pyudev')
    def test_linux_watchdog(self) -> None:
        """Device name from udev is sent as a Path"""

        self.addCleanup(RUNNING.clear)
        with mock.patch.dict(sys.modules, pyudev=mock.MagicMock()):
            from automakemkv.watchdogs import linux
            watchdog = linux.Watchdog(mock.MagicMock())

        def poll(timeout: float) -> mock.Mock:
            """Insert a single disc and then stop the watchdog"""

            RUNNING.set()
            return mock.Mock(
                properties={
                    linux.KEY: '/dev/sr0',
                    linux.CDTYPE: '1',
                    linux.CHANGE: '1',
                    linux.STATUS: 'complete',
                },
            )

        devs = []
        watchdog._monitor.poll = poll
        watchdog.HANDLE_INSERT.disconnect()
        watchdog.HANDLE_INSERT.connect(devs.append)
        watchdog.run()
        self.assertEqual(devs, [Path('/dev/sr0')])
