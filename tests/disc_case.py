"""
Base class for tests that need a disc

"""

import gc
import json
import os
import signal
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from PyQt5 import QtCore, QtWidgets, sip

import automakemkv
from automakemkv import SETTINGS, disc_hash, ripper, utils
from automakemkv.ui import dialogs, metadata, progress
from automakemkv.watchdogs import base

from . import HOME

# The watchdogs package replaces this, which stops Ctrl-C from ending the tests
signal.signal(signal.SIGINT, signal.default_int_handler)


def _qt_message(kind: int, context: Any, text: str) -> None:
    """Show messages from Qt, except for one caused by having no display"""

    if 'propagateSizeHints' not in text:
        print(text, file=sys.stderr)


QtCore.qInstallMessageHandler(_qt_message)
APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
TIMEOUT = 20.0


def movie(title: int, extra: str = '') -> dict:
    """
    Metadata for a title on the fake disc

    Arguments:
        title (int): Number of the title

    Keyword arguments:
        extra (str): Name of the extra. If empty, then is the main movie

    Returns:
        dict: Metadata as saved by the metadata editor

    """

    return {
        'title': 'Film',
        'year': '2001',
        'tmdb': '603',
        'tvdb': '',
        'imdb': '',
        'isMovie': True,
        'isSeries': False,
        'extra': 'other' if extra else 'edition',
        'extraTitle': extra,
        'Source FileName': f'{title:05d}.mpls',
    }


@unittest.skipUnless(sys.platform.startswith('linux'), 'Fakes need linux')
class DiscCase(unittest.TestCase):
    """
    Run the real watchdog, handler, and windows using fake discs

    Windows that wait for the user are replaced or closed by the tests. The
    result of each rip is stored in the results attribute.

    """

    def setUp(self) -> None:
        # Make sure that will never run the real programs
        for program in (automakemkv.MAKEMKVCON, automakemkv.MKVMERGE):
            self.assertEqual(Path(program).parent, HOME / 'bin')

        tmpdir = tempfile.TemporaryDirectory(dir=HOME)
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.state = self.root / 'state'
        self.outdir = self.root / 'videos'
        self.dbdir = self.root / 'database'
        uuids = self.root / 'by-uuid'
        for path in (self.state, self.outdir, self.dbdir, uuids):
            path.mkdir()

        self.results = []
        self.errors = []
        self.mounts = {}
        self.eject = mock.Mock()
        self.use_existing = mock.Mock(
            return_value=ripper.BackupExists.USE_EXISTING,
        )

        self.patch(
            mock.patch.dict(os.environ, FAKE_DISC_DIR=str(self.state)),
            mock.patch.dict(
                SETTINGS._settings,
                outdir=str(self.outdir),
                dbdir=str(self.dbdir),
                convention='video_utils',
            ),
            # Errors in slots abort the app unless there is an excepthook
            mock.patch.object(sys, 'excepthook', self._excepthook),
            # Only used to eject the disc
            mock.patch.object(base, 'Popen', self.eject),
            mock.patch.object(os, 'getlogin', return_value='user'),
            mock.patch.object(
                utils.DevToMount,
                'get_mount',
                lambda thread: self.mounts.get(thread.dev),
            ),
            mock.patch.object(
                dialogs.RipSuccess,
                'exec_',
                self._close_dialog('success'),
            ),
            mock.patch.object(
                dialogs.RipFailure,
                'exec_',
                self._close_dialog('failure'),
            ),
            mock.patch.object(
                ripper.BackupExists,
                'exec_',
                self.use_existing,
            ),
            # Asked by the tagging window
            mock.patch.object(
                QtWidgets.QMessageBox,
                'question',
                return_value=QtWidgets.QMessageBox.Yes,
            ),
        )

        self.progress = progress.ProgressDialog()
        self.watchdog = base.BaseWatchdog(self.progress, root=uuids)

    def tearDown(self) -> None:
        self.assertEqual(self.errors, [])
        # Threads must not be left behind when done with a disc
        self.assertEqual(self.threads(), [])

    def patch(self, *patches: Any) -> None:
        """Start patches, which are stopped at the end of the test"""

        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _excepthook(self, etype: type, err: BaseException, trace: Any) -> None:
        """Store errors raised in slots and threads"""

        self.errors.append(err)

    def _close_dialog(self, result: str) -> Callable:
        """Get function to store result and close a dialog"""

        def exec_(dialog: dialogs.MyQDialog) -> None:
            dialog.stop_timer()
            self.results.append(result)
            dialog.done(0)

        return exec_

    def answer(self, action: Callable) -> None:
        """
        Show the real question about using an existing backup and answer it

        Arguments:
            action (Callable): Function that is given the dialog to answer

        """

        def exec_(dialog: dialogs.BackupExists) -> int:
            QtCore.QTimer.singleShot(0, lambda: action(dialog))
            return QtWidgets.QDialog.exec_(dialog)

        self.patch(mock.patch.object(ripper.BackupExists, 'exec_', exec_))

    @staticmethod
    def threads() -> list[QtCore.QThread]:
        """Get all threads that are running"""

        return [
            obj
            for obj in gc.get_objects()
            if isinstance(obj, QtCore.QThread)
            and not sip.isdeleted(obj)
            and obj.isRunning()
        ]

    def wait_for(self, check: Callable, what: str) -> Any:
        """
        Run event loop until check returns a true value

        Arguments:
            check (Callable): Function to run
            what (str): What is being waited for; used in the error message

        Returns:
            Any: Value returned by check

        """

        end = time.monotonic() + TIMEOUT
        while time.monotonic() < end:
            APP.processEvents()
            # These are not run by processEvents, only by a real event loop
            APP.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
            if self.errors:
                raise self.errors[0]
            res = check()
            if res:
                return res
            time.sleep(0.005)
        self.fail(f"Timed out waiting for {what}")

    def flag(self, name: str, on: bool = True) -> None:
        """Turn behavior of the fake programs on or off"""

        path = self.state / name
        path.touch() if on else path.unlink()

    def calls(self, text: str) -> int:
        """Get number of calls to the fake programs that contain the text"""

        path = self.state / 'calls.log'
        if not path.exists():
            return 0
        return sum(text in line for line in path.read_text().splitlines())

    def disc(
        self,
        titles: dict[int, str] | None = None,
        num: int = 0,
        dvd: bool = False,
    ) -> Path:
        """
        Create fake disc

        Keyword arguments:
            titles (dict): Number and extra name for each title to save in the
                database. If None, then the disc is not in the database.
            num (int): Number of the drive the disc is in
            dvd (bool): If set, then is a DVD. Otherwise, is a Blu-ray

        Returns:
            Path: Dev device for the disc

        """

        dev = Path(f'/dev/fakesr{num}')
        mount = self.root / f'mount{num}'
        path = mount / ('VIDEO_TS' if dvd else 'BDMV/STREAM')
        path.mkdir(parents=True)
        (path / '00001.m2ts').write_text('x' * (num + 1))
        self.mounts[dev] = mount
        if dvd:
            self.flag('dvd')

        if titles is not None:
            info = {
                **movie(0),
                'media_type': 'DVD' if dvd else 'Blu-Ray',
                'titles': {
                    str(title): movie(title, extra)
                    for title, extra in titles.items()
                },
            }
            hashid = disc_hash.DiscHasher(mount).get_hash()
            (self.dbdir / f'{hashid}.json').write_text(json.dumps(info))

        return dev

    def insert(self, dev: Path) -> ripper.DiscHandler:
        """Insert disc and get the handler created for it"""

        self.watchdog.HANDLE_INSERT.emit(dev)
        return self.watchdog._mounted[-1]

    def rip(self, handler: ripper.DiscHandler, checked: bool = True) -> None:
        """Wait for options window, (un)check all titles, and click save"""

        options = self.wait_for(lambda: handler.options, 'options window')
        options.stop_timer()
        options.checked[:] = [checked] * len(options.checked)
        options.done(metadata.RIP)

    def editor(
        self,
        handler: ripper.DiscHandler,
        titles: dict[int, str],
    ) -> metadata.DiscMetadataEditor:
        """
        Wait for tagging window and tag titles

        Arguments:
            handler (DiscHandler): Handler for the disc
            titles (dict): Number and extra name for each title to tag

        Returns:
            DiscMetadataEditor: The tagging window

        """

        editor = self.wait_for(
            lambda: (
                handler.metadata
                if handler.metadata and handler.metadata.rip_but.isEnabled()
                else None
            ),
            'tagging window',
        )
        editor.discMetadata.setInfo({**movie(0), 'media_type': 'Blu-Ray'})
        for i in range(editor.titleTree.topLevelItemCount()):
            item = editor.titleTree.topLevelItem(i)
            title = int(item.titleID)
            if title in titles:
                item.setCheckState(0, QtCore.Qt.Checked)
                item.info.update(movie(title, titles[title]))
        return editor

    def finish(self, handler: ripper.DiscHandler) -> None:
        """Wait for handler to be done with the disc"""

        self.wait_for(
            lambda: handler not in self.watchdog._mounted,
            'handler to finish',
        )

    def videos(self) -> dict[str, str]:
        """Get name and contents of all videos in the output directory"""

        return {
            path.name: path.read_text()
            for path in self.outdir.glob('*.mkv')
        }

    def backups(self) -> list[Path]:
        """Get all disc backups"""

        return list(self.root.glob(f'*/*/{ripper.BACKUP_FILE}'))
