"""
Tests for quitting the app

The real tray icon and event loop are used, so each test ends the same way as
the app does. No threads, programs, or unfinished files can be left behind.

"""

import json
import os
import signal
import subprocess
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from PyQt5 import QtCore, QtTest, QtWidgets

from automakemkv import SETTINGS, SETTINGS_FILE, disc_hash, makemkv, ripper
from automakemkv import settings, utils
from automakemkv.ui import dialogs
from automakemkv.watchdogs import RUNNING, base

from .disc_case import APP, DiscCase
from .test_discs import VIDEOS, click, press_escape

if sys.platform.startswith('linux'):
    from automakemkv.ui import main

TITLES = {0: '', 2: 'Making Of'}
SIGNALS = ('SIGINT', 'SIGTERM', 'SIGHUP')
QUIT_TIMEOUT = 5000  # Much less than threads wait for a disc; milliseconds

# These are replaced when setting up the tests
GET_MOUNT = utils.DevToMount.get_mount
QUESTION = QtWidgets.QMessageBox.question


class Watchdog(base.BaseWatchdog):
    """Watchdog that does not look for real discs"""

    def start(self) -> None:
        pass


class QuitCase(DiscCase):
    """Base class with the tray icon, which has the watchdog and progress"""

    def setUp(self) -> None:
        super().setUp()
        SETTINGS_FILE.unlink(missing_ok=True)
        self.addCleanup(SETTINGS_FILE.unlink, missing_ok=True)
        self.addCleanup(RUNNING.clear)

        self.procs = []
        popen = subprocess.Popen

        def start(cmd: list[str], *args, **kwargs) -> subprocess.Popen:
            proc = popen(cmd, *args, **kwargs)
            self.addCleanup(proc.kill)
            self.procs.append(proc)
            return proc

        uuids = self.root / 'by-uuid'
        self.patch(
            mock.patch.object(makemkv, 'Popen', start),
            mock.patch.object(subprocess, 'Popen', start),
            mock.patch.object(
                main.disc_watchdog,
                'Watchdog',
                lambda *args, **kwargs: Watchdog(*args, root=uuids, **kwargs),
            ),
        )
        self.new_tray()

    def new_tray(self) -> None:
        """Start the app; must be used again if a test quits twice"""

        self.tray = main.SystemTray(APP)
        self.watchdog = self.tray.watchdog
        self.progress = self.tray.progress
        self.addCleanup(self.tray.hide)
        # Otherwise, this could quit the app during the next test
        self.addCleanup(self.tray._signal_timer.stop)

    def run_app(self, action: Callable) -> None:
        """
        Run the app until it quits and check that nothing is left behind

        Arguments:
            action (Callable): Function to run once the app is running

        """

        timer = QtCore.QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: APP.exit(1))
        timer.start(QUIT_TIMEOUT)
        QtCore.QTimer.singleShot(0, action)
        self.assertEqual(APP.exec_(), 0, 'App did not quit')
        timer.stop()

        # The app ends here, but the tests carry on. So, handle any signals
        # that are left, which must not start or open anything
        APP.processEvents()
        self.assertEqual(
            [proc.args for proc in self.procs if proc.poll() is None],
            [],
        )
        self.assertEqual(self.threads(), [])
        self.assertNotIn('failure', self.results)
        self.assertEqual(
            [
                widget
                for widget in APP.topLevelWidgets()
                if widget.isVisible()
            ],
            [],
        )

    def quit(self) -> None:
        """Quit without any questions"""

        self.tray.quit(force=True)

    def quit_during(self, open_window: Callable) -> None:
        """
        Quit while a window is waiting for the user

        Arguments:
            open_window (Callable): Function that opens the window and does
                not return until it is closed

        """

        def action() -> None:
            QtCore.QTimer.singleShot(100, self.quit)
            open_window()

        self.run_app(action)

    def ask(self, answer: int, action: Callable | None = None) -> list[str]:
        """
        Replace the question about quitting

        Arguments:
            answer (int): Button to click

        Keyword arguments:
            action (Callable): Function to run while the question is open

        Returns:
            list: Text of each question that is asked; updated when asked

        """

        asked = []

        def exec_(box: QtWidgets.QMessageBox) -> int:
            asked.append(box.text())
            if action is not None and len(asked) == 1:
                action()
            return answer

        self.patch(mock.patch.object(QtWidgets.QMessageBox, 'exec_', exec_))
        return asked

    def files(self) -> list[str]:
        """Get everything in the output directory"""

        return [path.name for path in self.outdir.iterdir()]

    def start_rip(self, num: int = 0, **kwargs) -> ripper.DiscHandler:
        """Insert disc and wait for the backup to be running"""

        self.flag('hold_makemkvcon')
        before = len(self.backups())
        handler = self.insert(self.disc(TITLES, num=num, **kwargs))
        self.rip(handler)
        self.wait_for(lambda: len(self.backups()) > before, 'backup')
        return handler

    def start_extract(self) -> ripper.DiscHandler:
        """Insert disc and wait for the first title to be extracted"""

        self.flag('hold_mkvmerge')
        handler = self.insert(self.disc(TITLES))
        self.rip(handler)
        self.wait_for(lambda: self.calls('mkvmerge'), 'extraction')
        self.eject.reset_mock()  # Is ejected after the backup
        return handler


@unittest.skipUnless(sys.platform.startswith('linux'), 'Fakes need linux')
class TestQuitThreads(QuitCase):
    """Quit while a thread is running"""

    def test_nothing_running(self) -> None:
        self.run_app(self.quit)

    def test_finding_mount_point(self) -> None:
        self.patch(
            mock.patch.object(utils.DevToMount, 'get_mount', GET_MOUNT),
        )
        handler = self.insert(self.disc())
        self.wait_for(handler.dev_to_mnt.isRunning, 'mount thread')
        self.run_app(self.quit)

    def test_hashing(self) -> None:
        dev = self.disc()
        sizes = mock.Mock(side_effect=OSError('Drive is busy'))
        self.patch(mock.patch.object(disc_hash, 'get_file_sizes', sizes))
        self.insert(dev)
        self.wait_for(lambda: sizes.called, 'hash')
        self.run_app(self.quit)

    def test_scan(self) -> None:
        self.flag('hold_scan')
        self.insert(self.disc())
        self.wait_for(lambda: self.calls(' info dev:'), 'scan')
        self.run_app(self.quit)
        self.assertEqual(self.calls(' info dev:'), 1)

    def test_drive_lookup(self) -> None:
        self.flag('hold_drives')
        handler = self.insert(self.disc(TITLES))
        self.rip(handler)
        self.wait_for(lambda: self.calls(' info disc'), 'lookup')
        self.run_app(self.quit)
        self.assertEqual(self.calls(' backup '), 0)
        self.assertEqual(self.files(), [])

    def test_rip_title(self) -> None:
        """Partial file is deleted and disc is left in the drive"""

        self.flag('hold_makemkvcon')
        handler = self.insert(self.disc({0: ''}))
        self.rip(handler)
        self.wait_for(lambda: list(self.outdir.glob('*/*.mkv')), 'rip')
        self.run_app(self.quit)
        self.assertEqual(self.files(), [])
        self.eject.assert_not_called()

    def test_backup(self) -> None:
        """Unfinished backup is deleted and disc is left in the drive"""

        for num, dvd in enumerate((False, True)):
            with self.subTest(dvd=dvd):
                RUNNING.clear()
                self.new_tray()
                self.start_rip(num=num, dvd=dvd)
                self.run_app(self.quit)
                self.assertEqual(self.files(), [])
                self.eject.assert_not_called()

    def test_backup_just_finished(self) -> None:
        """Finished backup is kept, but nothing else is started"""

        handler = self.start_rip()

        def action() -> None:
            self.flag('hold_makemkvcon', False)
            handler.ripper.wait()
            self.quit()

        self.run_app(action)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.calls('mkvmerge'), 0)

    def test_extract(self) -> None:
        """Backup is kept and the next title is not extracted"""

        self.start_extract()
        self.run_app(self.quit)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.calls('mkvmerge'), 1)
        self.assertEqual(self.videos(), {})
        self.eject.assert_not_called()

    def test_two_drives(self) -> None:
        """Only the finished backup is kept"""

        first = self.start_extract()
        self.start_rip(num=1)
        self.assertEqual(len(self.backups()), 2)
        backup = first.backup_path
        self.run_app(self.quit)
        self.assertEqual(self.backups(), [backup])
        self.assertEqual(self.files(), [backup.parent.name])

    def test_insert(self) -> None:
        """Discs are ignored when quitting"""

        RUNNING.set()
        self.watchdog.HANDLE_INSERT.emit(self.disc())
        self.assertEqual(self.watchdog._mounted, [])


@unittest.skipUnless(sys.platform.startswith('linux'), 'Fakes need linux')
class TestQuitWindows(QuitCase):
    """Quit while a window is open"""

    def test_options(self) -> None:
        handler = self.insert(self.disc(TITLES))
        self.wait_for(lambda: handler.options, 'options window')
        self.run_app(self.quit)
        self.assertEqual(self.calls(' backup '), 0)

    def test_tagging(self) -> None:
        self.editor(self.insert(self.disc()), TITLES)
        self.run_app(self.quit)
        self.eject.assert_not_called()

    def test_are_you_sure(self) -> None:
        """Tags are not saved if question was not answered"""

        editor = self.editor(self.insert(self.disc()), TITLES)
        self.patch(
            mock.patch.object(QtWidgets.QMessageBox, 'question', QUESTION),
        )
        self.quit_during(editor.rip_but.click)
        self.assertEqual(list(self.dbdir.iterdir()), [])

    def test_tagging_from_backup(self) -> None:
        handler = self.insert(self.disc())
        self.editor(handler, TITLES).backup_then_tag()
        self.wait_for(lambda: handler.backup_path, 'backup')
        self.run_app(self.quit)
        self.assertEqual(len(self.backups()), 1)
        self.eject.assert_not_called()

    def test_backup_exists(self) -> None:
        dev = self.disc(TITLES, dvd=True)
        hashid = disc_hash.DiscHasher(self.mounts[dev]).get_hash()
        folder = self.outdir / f'{dev.name}_{hashid}'
        folder.mkdir()
        (folder / ripper.BACKUP_FILE).write_text('backup')
        handler = self.insert(dev)
        self.wait_for(lambda: handler.options, 'options window')
        self.answer(lambda dialog: self.quit())
        self.run_app(lambda: self.rip(handler))
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.calls('mkvmerge') + self.calls(' mkv '), 0)

    def test_cancel_question(self) -> None:
        handler = self.start_rip()
        self.quit_during(self.progress.get_widget(handler.dev).cancel)
        self.assertEqual(self.files(), [])

    def test_hash_failure(self) -> None:
        dev = self.disc()
        self.mounts.clear()
        opened = []

        def exec_(dialog: dialogs.DiscHashFailure) -> int:
            opened.append(dialog)
            QtCore.QTimer.singleShot(0, self.quit)
            return QtWidgets.QDialog.exec_(dialog)

        self.patch(mock.patch.object(dialogs.DiscHashFailure, 'exec_', exec_))
        self.run_app(lambda: self.insert(dev))
        self.assertEqual(len(opened), 1)

    def test_rip_dialogs(self) -> None:
        """Results of rips that finished before quitting"""

        for name in ('RipSuccess', 'RipFailure'):
            with self.subTest(name=name):
                RUNNING.clear()
                self.new_tray()
                dialog = getattr(dialogs, name)(Path('/dev/sr0'), Path('a'))
                self.quit_during(
                    lambda: QtWidgets.QDialog.exec_(dialog),
                )

    def test_unsaved_settings(self) -> None:
        """Changes in the settings window are not saved by quitting"""

        self.wait_for(SETTINGS_FILE.exists, 'settings')

        def change() -> None:
            QtCore.QTimer.singleShot(
                0,
                lambda: SETTINGS.update(convention='plex', no_save=True),
            )
            self.tray.settings_widget()

        self.quit_during(change)
        saved = json.loads(SETTINGS_FILE.read_text())
        self.assertEqual(saved['convention'], 'video_utils')


@unittest.skipUnless(sys.platform.startswith('linux'), 'Fakes need linux')
class TestQuitQuestion(QuitCase):

    def test_yes(self) -> None:
        asked = self.ask(QtWidgets.QMessageBox.Yes)
        self.start_rip()
        self.run_app(self.tray.quit)
        self.assertEqual(len(asked), 1)
        self.assertIn('cancelled', asked[0])
        self.assertEqual(self.files(), [])

    def test_no(self) -> None:
        """Rip carries on"""

        asked = self.ask(QtWidgets.QMessageBox.No)
        handler = self.start_rip()
        self.tray.quit()
        self.assertEqual(len(asked), 1)
        self.assertFalse(RUNNING.is_set())
        self.flag('hold_makemkvcon', False)
        self.finish(handler)
        self.assertEqual(len(self.videos()), 2)

    def test_nothing_to_cancel(self) -> None:
        asked = self.ask(QtWidgets.QMessageBox.No)
        self.tray.quit()
        self.assertNotIn('cancelled', asked[0])

    def test_extracting(self) -> None:
        """Extracting titles counts as a rip"""

        asked = self.ask(QtWidgets.QMessageBox.No)
        handler = self.start_extract()
        self.tray.quit()
        self.assertIn('cancelled', asked[0])
        self.flag('hold_mkvmerge', False)
        self.finish(handler)

    def test_ask_once(self) -> None:
        """Quit is clicked again while the question is open"""

        asked = self.ask(QtWidgets.QMessageBox.No, lambda: self.tray.quit())
        self.tray.quit()
        self.assertEqual(len(asked), 1)
        self.tray.quit()
        self.assertEqual(len(asked), 2)

    def test_quit_during_question(self) -> None:
        self.quit_during(self.tray.quit)

    def test_settings_not_saved(self) -> None:
        self.ask(QtWidgets.QMessageBox.No)
        self.wait_for(SETTINGS_FILE.exists, 'settings')
        SETTINGS.update(convention='plex', no_save=True)
        self.tray.quit()
        saved = json.loads(SETTINGS_FILE.read_text())
        self.assertEqual(saved['convention'], 'video_utils')

    def test_missing_folders(self) -> None:
        """Do not ask about the second folder, or quitting, after abort"""

        asked = self.ask(QtWidgets.QMessageBox.No)
        for path in (self.outdir, self.dbdir):
            path.rmdir()
        missing = mock.Mock(return_value=0)
        self.patch(
            mock.patch.object(dialogs.MissingDirDialog, 'exec_', missing),
        )
        self.run_app(lambda: None)  # Folders are checked on start
        missing.assert_called_once()
        self.assertEqual(asked, [])

    def test_save_during_remote_warning(self) -> None:
        """Settings can be saved while the warning is open"""

        def exec_(dialog: settings.RemoteDirDialog) -> int:
            SETTINGS.save()
            return 0

        SETTINGS.save()
        self.patch(
            mock.patch.object(settings, 'is_remote_path', return_value=True),
            mock.patch.object(settings.RemoteDirDialog, 'exec_', exec_),
        )
        SETTINGS.load()
        self.addCleanup(setattr, SETTINGS, '_is_remote', False)


def press_enter(dialog: QtWidgets.QDialog) -> None:
    """Press the enter key without choosing a button first"""

    QtTest.QTest.keyClick(
        dialog.focusWidget() or dialog,
        QtCore.Qt.Key_Return,
    )


@unittest.skipUnless(sys.platform.startswith('linux'), 'Fakes need linux')
class TestFinishedBackups(QuitCase):
    """Question about backups that are finished and being used"""

    def answer_backups(self, *actions: Callable) -> list[str]:
        """
        Say yes to quitting and answer the real question about backups

        Arguments:
            actions (Callable): Functions that are given the dialog. The first
                is used the first time that it is opened, and so on

        Returns:
            list: Text in each dialog that is opened; updated when opened

        """

        self.ask(QtWidgets.QMessageBox.Yes)
        actions = list(actions)
        opened = []

        def exec_(dialog: dialogs.FinishedBackups) -> int:
            labels = dialog.findChildren(QtWidgets.QLabel)
            opened.append('\n'.join(label.text() for label in labels))
            action = actions.pop(0)
            QtCore.QTimer.singleShot(0, lambda: action(dialog))
            return QtWidgets.QDialog.exec_(dialog)

        self.patch(mock.patch.object(dialogs.FinishedBackups, 'exec_', exec_))
        return opened

    def test_keep(self) -> None:
        opened = self.answer_backups(click('Keep'))
        handler = self.start_extract()
        backup = handler.backup_path
        self.run_app(self.tray.quit)
        self.assertEqual(len(opened), 1)
        self.assertIn(str(backup.parent), opened[0])
        self.assertEqual(self.backups(), [backup])

    def test_enter_keeps(self) -> None:
        """Keep is the default, so that enter never deletes a backup"""

        self.answer_backups(press_enter)
        self.start_extract()
        self.run_app(self.tray.quit)
        self.assertEqual(len(self.backups()), 1)

    def test_delete(self) -> None:
        self.answer_backups(click('Delete'))
        self.start_extract()
        with self.assertLogs('automakemkv', 'DEBUG') as logs:
            self.run_app(self.tray.quit)
        self.assertEqual(self.files(), [])
        # Log must not read as if something was left behind
        output = '\n'.join(logs.output)
        self.assertIn('Removing temporary directory', output)
        self.assertNotIn('Leaving directory', output)

    def test_delete_while_tagging(self) -> None:
        opened = self.answer_backups(click('Delete'))
        handler = self.insert(self.disc())
        self.editor(handler, {0: ''}).backup_then_tag()
        self.wait_for(lambda: handler.backup_path, 'backup')
        self.run_app(self.tray.quit)
        self.assertEqual(len(opened), 1)
        self.assertEqual(self.files(), [])

    def test_delete_only_listed(self) -> None:
        """Backups that are not being used are not listed or deleted"""

        other = self.outdir / 'sr0_OTHER' / ripper.BACKUP_FILE
        other.parent.mkdir()
        other.write_text('backup')
        opened = self.answer_backups(click('Delete'))
        self.start_extract()
        self.run_app(self.tray.quit)
        self.assertNotIn('OTHER', opened[0])
        self.assertEqual(self.backups(), [other])

    def test_cancel(self) -> None:
        """Rip carries on, and is asked again the next time"""

        closes = (click('Cancel'), press_escape, QtWidgets.QDialog.close)
        opened = self.answer_backups(*closes)
        handler = self.start_extract()
        for i in range(len(closes)):
            self.tray.quit()
            self.assertEqual(len(opened), i + 1)
            self.assertFalse(RUNNING.is_set())
            self.assertEqual(len(self.backups()), 1)

        self.flag('hold_mkvmerge', False)
        self.finish(handler)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertEqual(self.backups(), [])

    def test_unfinished(self) -> None:
        """Not asked about an unfinished backup, which is always deleted"""

        opened = self.answer_backups()
        self.start_rip()
        self.run_app(self.tray.quit)
        self.assertEqual(opened, [])
        self.assertEqual(self.files(), [])

    def test_two_drives(self) -> None:
        """Only the finished backup is listed"""

        opened = self.answer_backups(click('Keep'))
        first = self.start_extract()
        second = self.start_rip(num=1)
        folders = [str(obj.tmpdir) for obj in (first, second)]
        backup = first.backup_path
        self.run_app(self.tray.quit)
        self.assertIn(folders[0], opened[0])
        self.assertNotIn(folders[1], opened[0])
        self.assertEqual(self.backups(), [backup])

    def test_backup_finishes_while_asking(self) -> None:
        """Was not listed, so is kept"""

        first = self.start_extract()
        second = self.start_rip(num=1)

        def action(dialog: QtWidgets.QDialog) -> None:
            self.flag('hold_makemkvcon', False)
            self.wait_for(lambda: second.backup_path, 'second backup')
            click('Delete')(dialog)

        self.answer_backups(action)
        self.assertIsNotNone(first.backup_path)
        self.run_app(self.tray.quit)
        self.assertEqual(self.backups(), [second.backup_path])

    def test_extraction_finishes_while_asking(self) -> None:
        handler = self.start_extract()

        def action(dialog: QtWidgets.QDialog) -> None:
            self.flag('hold_mkvmerge', False)
            self.finish(handler)
            click('Delete')(dialog)

        self.answer_backups(action)
        self.run_app(self.tray.quit)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertEqual(self.backups(), [])

    def test_no_cleanup(self) -> None:
        """Backups are never deleted, so there is nothing to ask"""

        self.watchdog._cleanup = False
        opened = self.answer_backups()
        self.start_extract()
        self.run_app(self.tray.quit)
        self.assertEqual(opened, [])
        self.assertEqual(len(self.backups()), 1)

    def test_quit_again(self) -> None:
        """Quit is clicked again while the question is open"""

        def action(dialog: QtWidgets.QDialog) -> None:
            self.tray.quit()
            click('Keep')(dialog)

        opened = self.answer_backups(action)
        self.start_extract()
        self.run_app(self.tray.quit)
        self.assertEqual(len(opened), 1)

    def test_signal_while_asking(self) -> None:
        """Quit without waiting for an answer and keep the backup"""

        self.answer_backups(lambda dialog: RUNNING.set())
        self.start_extract()
        self.run_app(self.tray.quit)
        self.assertEqual(len(self.backups()), 1)

    def test_delete_fails(self) -> None:
        """App still quits if a backup can not be deleted"""

        self.answer_backups(click('Delete'))
        self.start_extract()
        with (
            mock.patch.object(
                ripper.shutil,
                'rmtree',
                side_effect=PermissionError('Not allowed'),
            ),
            self.assertLogs('automakemkv', 'WARNING') as logs,
        ):
            self.run_app(self.tray.quit)
        self.assertIn('Not allowed', '\n'.join(logs.output))
        self.assertEqual(len(self.backups()), 1)

    def test_size(self) -> None:
        """Backups are a directory for Blu-ray, but a single file for DVD"""

        file = self.root / 'image.iso'
        file.write_bytes(b'x' * 2_000)
        folder = self.root / 'bluray'
        (folder / 'BDMV').mkdir(parents=True)
        for name in ('a', 'b'):
            (folder / 'BDMV' / name).write_bytes(b'x' * 1_500)
        self.assertEqual(utils.get_size(file), 2_000)
        self.assertEqual(utils.get_size(folder), 3_000)


@unittest.skipUnless(sys.platform.startswith('linux'), 'Uses SIGHUP')
class TestSignals(QuitCase):
    """Quit using Ctrl-C and others that ask the app to stop"""

    def setUp(self) -> None:
        super().setUp()
        for name in SIGNALS:
            signum = getattr(signal, name)
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))

    def test_signals(self) -> None:
        for name in SIGNALS:
            with self.subTest(name=name):
                RUNNING.clear()
                self.new_tray()
                main.handle_signals()
                self.editor(self.insert(self.disc(num=1)), TITLES)
                self.run_app(
                    lambda: os.kill(os.getpid(), getattr(signal, name)),
                )
                self.mounts.clear()
                for path in self.root.glob('mount*'):
                    path.rename(self.root / f'old_{name}')

    def ctrl_c(self, thread: QtCore.QThread) -> None:
        """
        Press Ctrl-C in a terminal, which also stops the running program

        Arguments:
            thread (QThread): Thread that is running the program

        """

        def action() -> None:
            os.kill(os.getpid(), signal.SIGINT)
            thread.proc.send_signal(signal.SIGINT)

        main.handle_signals()
        self.run_app(action)

    def test_ctrl_c_during_backup(self) -> None:
        self.ctrl_c(self.start_rip().ripper)
        self.assertEqual(self.files(), [])
        self.eject.assert_not_called()

    def test_ctrl_c_during_extract(self) -> None:
        """Next title is not extracted"""

        self.ctrl_c(self.start_extract().extractor)
        self.assertEqual(self.calls('mkvmerge'), 1)
        self.assertEqual(len(self.backups()), 1)

    def test_ignored_signal(self) -> None:
        """Keep running if started with nohup and the terminal is closed"""

        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        main.handle_signals()
        self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)
        self.assertNotEqual(
            signal.getsignal(signal.SIGTERM),
            signal.SIG_DFL,
        )
