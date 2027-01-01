"""
Tests for handling discs, from inserting a disc to the final files

"""

import os
import shutil
import subprocess
import sys
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from PyQt5 import QtCore, QtTest, QtWidgets

from automakemkv import MKVMERGE, SETTINGS, disc_hash, makemkv, ripper, utils
from automakemkv.ui import metadata
from automakemkv.watchdogs import RUNNING

from .disc_case import DiscCase

MAIN = 'tmdb603..mkv'
EXTRA = 'tmdb603.Making Of-other.mkv'
TITLES = {0: '', 2: 'Making Of'}
VIDEOS = {MAIN: 'title 0', EXTRA: 'title 2'}


def click(text: str) -> Callable:
    """Get function to click the button with the given text in a dialog"""

    def action(dialog: QtWidgets.QDialog) -> None:
        buttons = {
            button.text(): button for button in dialog.buttonBox.buttons()
        }
        buttons[text].click()

    return action


def press_escape(dialog: QtWidgets.QDialog) -> None:
    """Press the escape key in a dialog"""

    QtTest.QTest.keyClick(dialog, QtCore.Qt.Key_Escape)


class TestRip(DiscCase):

    def test_single_title(self) -> None:
        dev = self.disc({1: ''}, dvd=True)
        handler = self.insert(dev)
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.videos(), {MAIN: 'title 1'})
        # Temporary directory is removed
        self.assertEqual([path.name for path in self.outdir.iterdir()], [MAIN])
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

    def test_drive_lookup(self) -> None:
        """Looking for the drive is slow, so must not freeze the app"""

        threads = []

        def lookup(thread: makemkv.MakeMKVThread) -> dict:
            threads.append(threading.current_thread())
            return {'/dev/fakesr0': '0'}

        self.patch(
            mock.patch.object(makemkv.MakeMKVThread, '_dev_to_disc', lookup),
        )
        handler = self.insert(self.disc(TITLES))
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertEqual(len(threads), 1)
        self.assertIsNot(threads[0], threading.main_thread())

    def test_copy_to_other_filesystem(self) -> None:
        """Temporary files are deleted after they are copied"""

        self.watchdog._cleanup = False
        self.patch(
            mock.patch.object(
                ripper.ExtractFromBluRay,
                'on_same_filesystem',
                return_value=False,
            ),
        )
        handler = self.insert(self.disc(TITLES))
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertEqual(list(self.outdir.glob('*/*.mkv')), [])


class TestCancel(DiscCase):
    """Cancel must stop the correct rip and no others"""

    def cancel(self, handler: ripper.DiscHandler) -> None:
        """Click cancel on the progress of the disc or its backup"""

        source = handler.backup_path or handler.dev
        self.progress.get_widget(source).CANCEL.emit()

    def cancel_while_starting(
        self,
        titles: dict[int, str],
        program: str,
    ) -> None:
        """
        Cancel at the same time that a program is being started

        Arguments:
            titles (dict): Titles to rip from the disc
            program (str): Path of the program to cancel

        """

        popen = subprocess.Popen
        starting, cancelled = threading.Event(), threading.Event()

        def start(cmd: list[str], **kwargs) -> subprocess.Popen:
            if cmd[0] == program:
                starting.set()
                cancelled.wait(10)
            return popen(cmd, **kwargs)

        with (
            mock.patch.object(makemkv, 'Popen', start),
            mock.patch.object(ripper.subprocess, 'Popen', start),
        ):
            handler = self.insert(self.disc(titles))
            self.rip(handler)
            self.wait_for(starting.is_set, 'program to start')
            self.cancel(handler)
            cancelled.set()
            self.finish(handler)
        self.assertEqual(self.results[-1], 'failure')
        self.assertEqual(self.videos(), {})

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

        self.cancel(first)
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

    def test_cancel_starting_rip(self) -> None:
        self.flag('hold_makemkvcon')
        self.cancel_while_starting({0: ''}, makemkv.MAKEMKVCON)

    def test_cancel_starting_backup(self) -> None:
        self.flag('hold_makemkvcon')
        self.patch(
            mock.patch.object(
                makemkv.MakeMKVThread,
                '_dev_to_disc',
                return_value={'/dev/fakesr0': '0'},
            ),
        )
        self.cancel_while_starting(TITLES, makemkv.MAKEMKVCON)
        self.assertEqual(self.backups(), [])

    def test_cancel_starting_extract(self) -> None:
        self.flag('hold_mkvmerge')
        self.cancel_while_starting(TITLES, MKVMERGE)
        self.assertEqual(len(self.backups()), 1)

    def test_cancel_between_titles(self) -> None:
        """Titles that are done and the backup are both kept"""

        handler = self.insert(self.disc(TITLES))
        handler.SUCCESS.connect(
            lambda path: self.cancel(handler) if path.name == MAIN else None
        )
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.videos(), {MAIN: 'title 0'})
        self.assertEqual(len(self.backups()), 1)

    def click_cancel(self, action: Callable) -> ripper.DiscHandler:
        """
        Start backup, click cancel, and run action while question is open

        Arguments:
            action (Callable): Function to run; input is the open question

        Returns:
            DiscHandler: Handler for the disc

        """

        def run() -> None:
            box = QtWidgets.QApplication.activeModalWidget()
            self.questions.append(box.text())
            action(box)

        self.questions = []
        self.flag('hold_makemkvcon')
        handler = self.insert(self.disc(TITLES))
        self.rip(handler)
        self.wait_for(lambda: handler.ripper.proc, 'backup')
        QtCore.QTimer.singleShot(0, run)
        # Returns after the question is closed
        self.progress.get_widget(handler.dev).cancel_but.click()
        self.assertEqual(len(self.questions), 1)
        return handler

    def test_click_yes(self) -> None:
        handler = self.click_cancel(
            lambda box: box.button(QtWidgets.QMessageBox.Yes).click(),
        )
        self.finish(handler)
        self.assertEqual(self.results, ['failure'])
        self.assertEqual(self.backups(), [])

    def test_click_no(self) -> None:
        handler = self.click_cancel(
            lambda box: box.button(QtWidgets.QMessageBox.No).click(),
        )
        self.flag('hold_makemkvcon', False)
        self.finish(handler)
        self.assertEqual(self.videos(), VIDEOS)

    def test_backup_done_before_answer(self) -> None:
        """Question closes, as it is about a backup that is finished"""

        self.flag('hold_mkvmerge')
        handler = self.click_cancel(
            lambda box: self.flag('hold_makemkvcon', False),
        )
        self.assertEqual(self.errors, [])
        extractor = self.wait_for(lambda: handler.extractor, 'extractor')
        self.wait_for(lambda: extractor.proc, 'extraction')
        self.flag('hold_mkvmerge', False)
        self.finish(handler)
        self.assertEqual(self.videos(), VIDEOS)

    def test_cancel_next_disc(self) -> None:
        """Next disc in a drive while still extracting from the last"""

        self.flag('hold_mkvmerge')
        dev = self.disc(TITLES)
        first = self.insert(dev)
        self.rip(first)
        extractor = self.wait_for(lambda: first.extractor, 'extractor')
        proc = self.wait_for(lambda: extractor.proc, 'extraction')

        self.flag('hold_makemkvcon')
        self.mounts[dev] = self.mounts.pop(self.disc({1: 'Other'}, num=1))
        second = self.insert(dev)
        self.rip(second)
        self.wait_for(lambda: second.ripper.proc, 'second process')
        self.cancel(second)
        self.finish(second)
        self.assertIsNone(proc.poll())

        self.flag('hold_mkvmerge', False)
        self.finish(first)
        self.assertEqual(self.videos(), VIDEOS)


class TestExistingBackup(DiscCase):
    """Existing backup is offered when ripping only one title"""

    def insert_with_backup(self, dvd: bool, use: bool) -> None:
        """
        Insert disc that has a backup and rip the only title

        Arguments:
            dvd (bool): If set, then is a DVD. Otherwise, is a Blu-ray
            use (bool): If set, then use the backup. Otherwise, rip from disc

        """

        self.answer(click('Use Existing' if use else 'Rip From Disc'))
        backupdir = self.root / 'backups'
        backupdir.mkdir()
        self.patch(
            # Blu-ray backups are not put in a remote output directory
            mock.patch.object(SETTINGS, '_is_remote', True),
            mock.patch.object(SETTINGS, '_backupdir', backupdir),
        )

        dev = self.disc({1: ''}, dvd=dvd)
        hashid = disc_hash.DiscHasher(self.mounts[dev]).get_hash()
        parent = self.outdir if dvd else backupdir
        self.backup = parent / f'{dev.name}_{hashid}' / ripper.BACKUP_FILE
        if dvd:
            self.backup.parent.mkdir()
            self.backup.write_text('backup')
        else:
            playlists = self.backup / 'BDMV' / 'PLAYLIST'
            playlists.mkdir(parents=True)
            (playlists / '00001.mpls').write_text('title 1')

        self.handler = self.insert(dev)
        self.rip(self.handler)

    def use_backup(self, dvd: bool) -> None:
        """Title is from the backup, which is then deleted"""

        self.insert_with_backup(dvd, True)
        self.finish(self.handler)
        self.assertEqual(self.calls('dev:'), 0)
        self.assertEqual(self.calls(' backup '), 0)
        self.assertEqual(self.videos(), {MAIN: 'title 1'})
        self.assertEqual(self.results, ['success'])
        self.assertFalse(self.backup.exists())
        self.eject.assert_called_once()

    def rip_from_disc(self, dvd: bool) -> None:
        """Title is from the disc and the backup is kept"""

        self.insert_with_backup(dvd, False)
        self.finish(self.handler)
        self.assertEqual(self.calls('dev:'), 1)
        self.assertEqual(self.calls(' backup '), 0)
        self.assertEqual(self.videos(), {MAIN: 'title 1'})
        self.assertTrue(self.backup.exists())

    def test_use_dvd(self) -> None:
        self.use_backup(dvd=True)

    def test_use_blu_ray(self) -> None:
        self.use_backup(dvd=False)

    def test_rip_from_dvd(self) -> None:
        self.rip_from_disc(dvd=True)

    def test_rip_from_blu_ray(self) -> None:
        self.rip_from_disc(dvd=False)

    def test_cancel_rip_from_disc(self) -> None:
        """Folder is not removed, as the backup is in it"""

        self.flag('hold_makemkvcon')
        with self.assertLogs('automakemkv', 'ERROR') as logs:
            self.insert_with_backup(True, False)
            proc = self.wait_for(lambda: self.handler.ripper.proc, 'process')
            self.wait_for(
                lambda: list(self.backup.parent.glob('*.mkv')),
                'file from rip',
            )
            self.progress.get_widget(self.handler.dev).CANCEL.emit()
            self.finish(self.handler)
        self.assertIsNotNone(proc.poll())
        self.assertEqual([rec for rec in logs.records if rec.exc_info], [])
        self.assertEqual(self.results, ['failure'])
        self.assertEqual(list(self.backup.parent.iterdir()), [self.backup])

    def test_several_titles(self) -> None:
        """Backup can be replaced if it is needed"""

        dialog = ripper.BackupExists(Path('image.iso'))
        self.assertEqual(
            {button.text() for button in dialog.buttonBox.buttons()},
            {'Use Existing', 'Create New Backup'},
        )


class TestBackupFolder(DiscCase):
    """Backup can be used in any drive, but only by one disc at a time"""

    def backup_from(
        self,
        num: int,
        dvd: bool = False,
        titles: dict[int, str] = TITLES,
    ) -> Path:
        """
        Create disc for the first drive and a backup of it from any drive

        Arguments:
            num (int): Number of the drive that the backup was made in

        Keyword arguments:
            dvd (bool): If set, then is a DVD. Otherwise, is a Blu-ray
            titles (dict): Number and extra name for each title on the disc

        Returns:
            Path: Folder that the backup is in

        """

        self.dev = self.disc(titles, dvd=dvd)
        hashid = disc_hash.DiscHasher(self.mounts[self.dev]).get_hash()
        folder = self.outdir / f'fakesr{num}_{hashid}'
        playlists = folder / ripper.BACKUP_FILE / 'BDMV' / 'PLAYLIST'
        if dvd:
            folder.mkdir()
            (folder / ripper.BACKUP_FILE).write_text('backup')
        else:
            playlists.mkdir(parents=True)
            for title in titles:
                name = f'{title:05d}.mpls'
                (playlists / name).write_text(f'title {title}')
        return folder

    def use_from_other_drive(self, dvd: bool) -> None:
        """Backup is used and then its folder is deleted"""

        folder = self.backup_from(1, dvd=dvd)
        handler = self.insert(self.dev)
        self.rip(handler)
        self.finish(handler)
        self.use_existing.assert_called_once()
        self.assertEqual(self.calls(' backup '), 0)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertFalse(folder.exists())

    def test_other_drive_dvd(self) -> None:
        self.use_from_other_drive(True)

    def test_other_drive_blu_ray(self) -> None:
        self.use_from_other_drive(False)

    def test_other_drive_backup_then_tag(self) -> None:
        folder = self.backup_from(1)
        handler = self.insert(self.dev)
        options = self.wait_for(lambda: handler.options, 'options')
        options.stop_timer()
        options.done(metadata.OPEN)
        self.editor(handler, TITLES).backup_then_tag()
        self.wait_for(lambda: handler.backup_path, 'backup')
        self.assertEqual(handler.backup_path.parent, folder)
        self.editor(handler, TITLES).done(metadata.IGNORE)
        self.finish(handler)
        self.assertEqual(self.calls(' backup '), 0)
        self.assertEqual(len(self.backups()), 1)

    def test_same_drive_first(self) -> None:
        other = self.backup_from(1)
        own = other.with_name(other.name.replace('fakesr1', 'fakesr0'))
        shutil.copytree(other, own)
        handler = self.insert(self.dev)
        self.rip(handler)
        self.finish(handler)
        self.assertFalse(own.exists())
        self.assertTrue(other.exists())

    def test_replace(self) -> None:
        """New backup replaces the one that the user was asked about"""

        self.answer(click('Create New Backup'))
        folder = self.backup_from(1)
        handler = self.insert(self.dev)
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.calls(str(folder / ripper.BACKUP_FILE)), 3)
        self.assertEqual(self.calls(' backup '), 1)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertEqual(self.backups(), [])

    def close_question(
        self,
        action: Callable,
        titles: dict[int, str] = TITLES,
        tag: bool = False,
    ) -> None:
        """
        Close question without choosing; is the same as ignoring the disc

        Arguments:
            action (Callable): Function to close the question

        Keyword arguments:
            titles (dict): Number and extra name for each title on the disc
            tag (bool): If set, then request a backup then tag, not a rip

        """

        folder = self.backup_from(1, titles=titles)
        self.answer(action)
        handler = self.insert(self.dev)
        if tag:
            options = self.wait_for(lambda: handler.options, 'options')
            options.stop_timer()
            options.done(metadata.OPEN)
            self.editor(handler, titles).backup_then_tag()
        else:
            self.rip(handler)
        self.finish(handler)

        self.assertEqual(self.calls(' backup '), 0)
        self.assertEqual(self.calls(' mkv '), 0)
        self.assertEqual(self.videos(), {})
        self.assertEqual(self.results, [])
        self.assertEqual(len(self.progress), 0)
        self.eject.assert_not_called()
        # Backup is not changed and can be used by the next disc
        for title in titles:
            path = f'BDMV/PLAYLIST/{title:05d}.mpls'
            text = (folder / ripper.BACKUP_FILE / path).read_text()
            self.assertEqual(text, f'title {title}')
        self.assertNotIn(folder, ripper.IN_USE)

    def test_close_several_titles(self) -> None:
        self.close_question(QtWidgets.QDialog.close)

    def test_escape_several_titles(self) -> None:
        self.close_question(press_escape)

    def test_close_one_title(self) -> None:
        self.close_question(QtWidgets.QDialog.close, titles={1: ''})

    def test_escape_one_title(self) -> None:
        self.close_question(press_escape, titles={1: ''})

    def test_close_backup_then_tag(self) -> None:
        self.close_question(QtWidgets.QDialog.close, tag=True)

    def test_escape_backup_then_tag(self) -> None:
        self.close_question(press_escape, tag=True)

    def in_use(self, num: int) -> None:
        """
        Insert same disc again while still extracting from its backup

        Arguments:
            num (int): Number of the drive that the disc is inserted in

        """

        self.flag('hold_mkvmerge')
        dev = self.disc(TITLES)
        first = self.insert(dev)
        self.rip(first)
        extractor = self.wait_for(lambda: first.extractor, 'extractor')
        self.wait_for(lambda: extractor.proc, 'extraction')

        self.flag('hold_makemkvcon')
        other = Path(f'/dev/fakesr{num}')
        self.mounts[other] = self.mounts[dev]
        second = self.insert(other)
        self.rip(second)
        self.wait_for(lambda: second.ripper.proc, 'second process')
        self.wait_for(lambda: len(self.backups()) == 2, 'second backup')
        self.use_existing.assert_not_called()
        self.progress.get_widget(other).CANCEL.emit()
        self.finish(second)
        self.assertEqual(self.backups(), [first.backup_path])

        self.flag('hold_mkvmerge', False)
        self.finish(first)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertEqual(self.backups(), [])

    def test_in_use_other_drive(self) -> None:
        self.in_use(1)

    def test_in_use_same_drive(self) -> None:
        self.in_use(0)

    def test_not_in_use_after_cancel(self) -> None:
        """Backup is offered again after the first disc is done with it"""

        self.flag('hold_mkvmerge')
        dev = self.disc(TITLES)
        handler = self.insert(dev)
        self.rip(handler)
        self.wait_for(lambda: handler.extractor, 'extractor')
        self.progress.get_widget(handler.backup_path).CANCEL.emit()
        self.finish(handler)

        self.flag('hold_mkvmerge', False)
        handler = self.insert(dev)
        self.rip(handler)
        self.finish(handler)
        self.use_existing.assert_called_once()
        self.assertEqual(self.calls(' backup '), 1)
        self.assertEqual(self.videos(), VIDEOS)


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
        self.assertEqual(added, [])

    def test_cancel_as_backup_finishes(self) -> None:
        """Backup is kept, but can not tag as titles would not be extracted"""

        self.flag('hold_makemkvcon')
        handler = self.insert(self.disc())
        self.editor(handler, TITLES).backup_then_tag()
        self.wait_for(self.backups, 'backup')
        self.flag('hold_makemkvcon', False)
        handler.ripper.wait()  # Handler has not been told of this yet
        handler.cancel(handler.dev)
        self.finish(handler)
        self.assertIsNone(handler.metadata)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(len(self.progress), 0)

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


def click_cancel(editor: metadata.DiscMetadataEditor) -> None:
    """Click File -> Cancel in the tagging window"""

    menu = editor.layout().menuBar().actions()[0].menu()
    actions = {action.text(): action for action in menu.actions()}
    actions['&Cancel'].trigger()


class TestCloseWindow(DiscCase):
    """Handler is always done with the disc when nothing is left to do"""

    def scan(self) -> metadata.DiscMetadataEditor:
        """Insert disc and get the tagging window while disc is scanned"""

        self.flag('hold_scan')
        self.handler = self.insert(self.disc())
        editor = self.wait_for(lambda: self.handler.metadata, 'editor')
        self.wait_for(lambda: self.calls(' info dev:'), 'scan')
        return editor

    def close_during_scan(self, close: Callable) -> None:
        """
        Scan is stopped and the window is not opened again

        Arguments:
            close (Callable): Function to close the tagging window

        """

        editor = self.scan()
        proc = editor.loadDisc.proc
        close(editor)
        self.finish(self.handler)
        self.assertIsNotNone(proc.poll())
        self.assertIsNone(self.handler.metadata)
        self.assertEqual(self.calls(' info dev:'), 1)
        self.eject.assert_not_called()

    def test_close_during_scan(self) -> None:
        self.close_during_scan(QtWidgets.QDialog.close)

    def test_cancel_during_scan(self) -> None:
        self.close_during_scan(click_cancel)

    def test_scan_slow_to_stop(self) -> None:
        """Window closes right away, but disc is in use until scan stops"""

        self.patch(mock.patch.object(makemkv.MakeMKVInfo, 'cancel'))
        editor = self.scan()
        editor.close()
        self.assertFalse(editor.isVisible())
        self.assertIn(self.handler, self.watchdog._mounted)
        editor.loadDisc.cancel.assert_called_once()

        self.flag('hold_scan', False)
        self.finish(self.handler)
        self.assertEqual(self.calls(' info dev:'), 1)

    def test_cancel_after_scan(self) -> None:
        handler = self.insert(self.disc())
        click_cancel(self.editor(handler, TITLES))
        self.finish(handler)
        self.assertEqual(self.calls(' info dev:'), 1)
        self.eject.assert_not_called()

    def test_no_titles(self) -> None:
        """Nothing is ripped and an existing backup is not mentioned"""

        dev = self.disc(TITLES, dvd=True)
        hashid = disc_hash.DiscHasher(self.mounts[dev]).get_hash()
        folder = self.outdir / f'{dev.name}_{hashid}'
        folder.mkdir()
        (folder / ripper.BACKUP_FILE).write_text('backup')
        handler = self.insert(dev)
        with self.assertLogs('automakemkv', 'WARNING') as logs:
            self.rip(handler, checked=False)
            self.finish(handler)
        self.assertIn('No titles', logs.output[-1])
        self.assertEqual(self.calls(' mkv ') + self.calls(' backup '), 0)
        self.assertEqual(self.results, [])
        self.assertEqual(len(self.backups()), 1)
        self.use_existing.assert_not_called()
        self.eject.assert_not_called()

    def test_hash_fails(self) -> None:
        dialog = mock.Mock()
        self.patch(mock.patch.object(ripper, 'DiscHashFailure', dialog))
        dev = self.disc()
        self.mounts.clear()
        with self.assertLogs('automakemkv', 'ERROR'):
            handler = self.insert(dev)
            self.finish(handler)
        dialog.assert_called_once_with(dev, None)

    def test_unknown_result(self) -> None:
        """Windows closed with a result that is not one of the options"""

        for num, titles in enumerate((TITLES, None)):
            with self.subTest(titles=titles):
                handler = self.insert(self.disc(titles, num=num))
                window = self.wait_for(
                    lambda: handler.options or handler.metadata,
                    'window',
                )
                with self.assertLogs('automakemkv', 'ERROR'):
                    window.stop_timer()
                    window.done(99)
                    self.finish(handler)

    def test_no_info(self) -> None:
        handler = self.insert(self.disc(TITLES))
        self.wait_for(lambda: handler.options, 'options window')
        handler.info = None
        with self.assertLogs('automakemkv', 'ERROR'):
            self.rip(handler)
            self.finish(handler)


def enabled(buttons: list[QtWidgets.QAbstractButton]) -> set[str]:
    """Get text of all buttons that can be clicked"""

    return {
        button.text().replace('&&', 'and').replace('&', '')
        for button in buttons
        if button.isEnabled()
    }


class TestChangeDisc(DiscCase):
    """Windows never use a disc that is not the one they were opened for"""

    OPTIONS = {'Save', 'Open', 'Ignore', 'Wait'}
    EDITOR = {'Save and Eject', 'Save and Rip', 'Backup Then Tag'}

    def eject_disc(self, dev: Path) -> None:
        """Take the disc out of the drive"""

        self.watchdog.HANDLE_EJECT.emit(dev)

    def replace(self, dev: Path, eject: bool = True) -> ripper.DiscHandler:
        """
        Put a different disc in the drive

        Arguments:
            dev (Path): Drive to put the disc in

        Keyword arguments:
            eject (bool): If not set, then drive does not report the eject

        Returns:
            DiscHandler: Handler for the new disc

        """

        if eject:
            self.eject_disc(dev)
        self.first_mount = self.mounts[dev]
        self.mounts[dev] = self.mounts[self.disc(TITLES, num=1)]
        return self.insert(dev)

    def put_back(self, dev: Path) -> None:
        """Put the same disc back in the drive and wait for its hash"""

        self.finish(self.insert(dev))

    def options(self, handler: ripper.DiscHandler) -> QtWidgets.QDialog:
        """Wait for the options window"""

        return self.wait_for(lambda: handler.options, 'options window')

    def buttons(self, window: QtWidgets.QDialog) -> set[str]:
        """Get text of all buttons that can be clicked in a window"""

        if isinstance(window, metadata.ExistingDiscOptions):
            return enabled(window.button_box.buttons())
        return enabled([window.save_but, window.rip_but, window.backup_tag])

    def rips(self) -> int:
        """Get number of times that a disc was ripped or backed up"""

        return self.calls(' mkv dev:') + self.calls(' backup ')

    def backup_and_tag(self) -> metadata.DiscMetadataEditor:
        """Insert disc, back it up, and wait for it to be tagged"""

        self.dev = self.disc()
        self.first = self.insert(self.dev)
        self.editor(self.first, TITLES).backup_then_tag()
        self.wait_for(lambda: self.first.backup_path, 'backup')
        return self.editor(self.first, TITLES)

    def test_options_same_disc(self) -> None:
        """Timer and buttons are only on while the disc is in the drive"""

        dev = self.disc(TITLES)
        handler = self.insert(dev)
        options = self.options(handler)
        text = options.timeout_label.text()
        self.assertEqual(self.buttons(options), self.OPTIONS)

        self.eject_disc(dev)
        self.assertEqual(self.buttons(options), {'Ignore'})
        self.assertFalse(options._timer.isActive())
        self.assertNotEqual(options.timeout_label.text(), text)

        self.put_back(dev)
        self.assertEqual(self.watchdog._mounted, [handler])
        self.assertIs(handler.options, options)
        self.assertEqual(self.buttons(options), self.OPTIONS)
        self.assertTrue(options._timer.isActive())
        self.assertEqual(options.timeout_label.text(), text)

        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.videos(), VIDEOS)
        self.eject.assert_called_once()

    def test_options_wait(self) -> None:
        """Timer is not started again if user clicked wait"""

        dev = self.disc(TITLES)
        options = self.options(self.insert(dev))
        for button in options.button_box.buttons():
            if button.text() == 'Wait':
                button.click()
        self.eject_disc(dev)
        self.put_back(dev)
        self.assertFalse(options._timer.isActive())
        self.assertEqual(options.timeout_label.text(), '')
        options.done(metadata.IGNORE)

    def test_options_ignore(self) -> None:
        dev = self.disc(TITLES)
        handler = self.insert(dev)
        options = self.options(handler)
        self.eject_disc(dev)
        options.done(metadata.IGNORE)
        self.finish(handler)

    def options_new_disc(self, eject: bool) -> None:
        """Window closes, and only the new disc is ripped"""

        dev = self.disc({1: ''})
        first = self.insert(dev)
        self.options(first)
        second = self.replace(dev, eject=eject)
        self.finish(first)
        self.assertEqual(self.rips(), 0)
        self.rip(second)
        self.finish(second)
        self.assertEqual(self.rips(), 1)
        self.assertEqual(self.videos(), VIDEOS)
        self.eject.assert_called_once()

    def test_options_new_disc(self) -> None:
        self.options_new_disc(True)

    def test_options_eject_not_reported(self) -> None:
        self.options_new_disc(False)

    def test_new_disc_without_hash(self) -> None:
        self.patch(mock.patch.object(ripper, 'DiscHashFailure'))
        dev = self.disc(TITLES)
        first = self.insert(dev)
        self.options(first)
        self.eject_disc(dev)
        self.mounts.clear()
        with self.assertLogs('automakemkv', 'ERROR'):
            self.finish(self.insert(dev))
            self.finish(first)

    def test_editor_same_disc(self) -> None:
        """Tags are not lost and disc can be ripped once it is back"""

        dev = self.disc()
        handler = self.insert(dev)
        editor = self.editor(handler, TITLES)
        self.assertEqual(self.buttons(editor), self.EDITOR)
        self.assertTrue(editor.notice.isHidden())

        self.eject_disc(dev)
        self.assertEqual(self.buttons(editor), {'Save'})
        self.assertFalse(editor.notice.isHidden())

        self.put_back(dev)
        self.assertEqual(self.watchdog._mounted, [handler])
        self.assertEqual(self.buttons(editor), self.EDITOR)
        self.assertTrue(editor.notice.isHidden())

        editor.save(rip=True)
        self.rip(handler)
        self.finish(handler)
        self.assertEqual(self.videos(), VIDEOS)

    def test_editor_new_disc(self) -> None:
        """Tags can be saved, which does not eject the new disc"""

        dev = self.disc()
        first = self.insert(dev)
        editor = self.editor(first, TITLES)
        self.eject_disc(dev)
        text = editor.notice.text()
        second = self.replace(dev)
        self.options(second).stop_timer()
        self.assertTrue(editor.isVisible())
        self.assertEqual(self.buttons(editor), {'Save'})
        self.assertNotEqual(editor.notice.text(), text)

        editor.save()
        self.finish(first)
        self.eject.assert_not_called()
        self.assertTrue((self.dbdir / f'{first.hashid}.json').is_file())
        self.assertIn(second, self.watchdog._mounted)
        second.options.done(metadata.IGNORE)

    def test_editor_first_disc_put_back(self) -> None:
        """Disc is put back after ripping another one, which was cancelled"""

        dev = self.disc()
        first = self.insert(dev)
        editor = self.editor(first, TITLES)
        self.flag('hold_makemkvcon')
        second = self.replace(dev)
        self.rip(second)
        self.wait_for(lambda: self.progress.get_widget(dev), 'progress')
        self.progress.get_widget(dev).CANCEL.emit()
        self.finish(second)
        self.flag('hold_makemkvcon', False)
        self.results.clear()
        self.eject.reset_mock()

        self.eject_disc(dev)
        self.mounts[dev] = self.first_mount
        self.put_back(dev)
        self.assertEqual(self.buttons(editor), self.EDITOR)
        editor.save(rip=True)
        self.rip(first)
        self.finish(first)
        self.assertEqual(self.videos(), VIDEOS)
        self.assertNotIn('failure', self.results)
        self.eject.assert_called_once()

    def test_eject_during_scan(self) -> None:
        self.flag('hold_scan')
        dev = self.disc()
        handler = self.insert(dev)
        editor = self.wait_for(lambda: handler.metadata, 'editor')
        self.wait_for(lambda: self.calls(' info dev:'), 'scan')
        # No titles to save yet, and window is closed if the disc is ejected
        self.assertFalse(editor.action_save.isEnabled())
        self.eject_disc(dev)
        self.finish(handler)
        self.assertIsNotNone(editor.loadDisc.proc.poll())
        self.eject.assert_not_called()

    def test_same_disc_while_scan_stops(self) -> None:
        """Disc is not given to a window that is closing"""

        self.flag('hold_scan')
        dev = self.disc()
        with mock.patch.object(makemkv.MakeMKVInfo, 'cancel'):
            first = self.insert(dev)
            self.wait_for(lambda: self.calls(' info dev:'), 'scan')
            self.eject_disc(dev)
            second = self.insert(dev)
            self.wait_for(lambda: second.metadata, 'new window')
            self.assertIn(first, self.watchdog._mounted)
        self.flag('hold_scan', False)
        self.finish(first)
        self.assertEqual(self.buttons(self.editor(second, {})), self.EDITOR)
        second.metadata.done(metadata.IGNORE)

    def eject_while_mounting(self, eject: bool) -> None:
        """Only one window is opened for the new disc"""

        def get_mount(thread: utils.DevToMount) -> Path:
            """Get mount point after the disc is changed"""

            self.assertTrue(changed.wait(20))
            return self.mounts[thread.dev]

        changed = threading.Event()
        self.patch(mock.patch.object(utils.DevToMount, 'get_mount', get_mount))
        dev = self.disc(TITLES)
        first = self.insert(dev)
        second = self.replace(dev, eject=eject)
        changed.set()
        self.finish(first)
        self.assertIsNone(first.options)
        self.options(second).done(metadata.IGNORE)

    def test_eject_while_mounting(self) -> None:
        self.eject_while_mounting(True)

    def test_mounting_eject_not_reported(self) -> None:
        self.eject_while_mounting(False)

    def test_question_about_backup(self) -> None:
        """Existing backup can be used, but the new disc can not"""

        def action(dialog: ripper.BackupExists) -> None:
            shown.append(enabled(dialog.buttonBox.buttons()))
            self.second = self.replace(dev)
            shown.append(enabled(dialog.buttonBox.buttons()))
            click('Rip From Disc')(dialog)  # Is off, so does nothing
            shown.append(dialog.isVisible())
            click('Use Existing')(dialog)

        shown = []
        dev = self.disc({1: ''}, dvd=True)
        hashid = disc_hash.DiscHasher(self.mounts[dev]).get_hash()
        folder = self.outdir / f'{dev.name}_{hashid}'
        folder.mkdir()
        (folder / ripper.BACKUP_FILE).write_text('backup')
        self.answer(action)
        first = self.insert(dev)
        self.rip(first)
        self.finish(first)
        self.assertEqual(
            shown,
            [{'Use Existing', 'Rip From Disc'}, {'Use Existing'}, True],
        )
        self.assertEqual(self.rips(), 0)
        self.assertEqual(self.videos(), {MAIN: 'title 1'})
        self.eject.assert_not_called()
        self.options(self.second).done(metadata.IGNORE)

    def test_are_you_sure(self) -> None:
        """Window stays open if disc is changed before answering yes"""

        def question(*args) -> int:
            self.second = self.replace(dev)
            return QtWidgets.QMessageBox.Yes

        self.patch(
            mock.patch.object(QtWidgets.QMessageBox, 'question', question),
        )
        dev = self.disc()
        handler = self.insert(dev)
        editor = self.editor(handler, TITLES)
        for func in (lambda: editor.save(rip=True), editor.backup_then_tag):
            self.eject_disc(dev)
            self.mounts[dev] = self.root / 'mount0'
            self.put_back(dev)
            self.assertEqual(self.buttons(editor), self.EDITOR)
            func()
            self.assertTrue(editor.isVisible())
            self.assertIs(handler.metadata, editor)
            self.options(self.second).done(metadata.IGNORE)
            shutil.rmtree(self.root / 'mount1')
        self.assertEqual(self.rips(), 0)
        editor.done(metadata.IGNORE)

    def test_tag_backup_after_new_disc(self) -> None:
        """New disc is not ejected and can still be cancelled"""

        editor = self.backup_and_tag()
        self.flag('hold_makemkvcon')
        second = self.replace(self.dev)
        self.assertIn('Save and Rip', self.buttons(editor))
        self.rip(second)
        self.wait_for(lambda: self.progress.get_widget(self.dev), 'progress')
        editor.save(rip=True)
        self.rip(self.first)
        self.finish(self.first)
        self.assertEqual(self.videos(), VIDEOS)
        self.eject.assert_not_called()

        self.progress.get_widget(self.dev).CANCEL.emit()
        self.finish(second)

    def test_save_backup_after_new_disc(self) -> None:
        """Only saving tags does not eject the new disc either"""

        editor = self.backup_and_tag()
        second = self.replace(self.dev)
        self.options(second).stop_timer()
        editor.save()
        self.finish(self.first)
        self.eject.assert_not_called()
        second.options.done(metadata.IGNORE)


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

        drive = {linux.KEY: '/dev/sr0', linux.CDTYPE: '1'}
        events = [
            {**drive, linux.CHANGE: '1', linux.STATUS: 'complete'},
            {**drive, linux.EJECT: '1', linux.READY: '0'},  # Only a request
            {**drive, linux.READY: '0'},
        ]

        def poll(timeout: float) -> mock.Mock:
            """Get next event and stop the watchdog after the last one"""

            event = events.pop(0)
            if not events:
                RUNNING.set()
            return mock.Mock(properties=event)

        watchdog._monitor.poll = poll
        self.assertEqual(
            self.record(watchdog, watchdog.run),
            [('insert', Path('/dev/sr0')), ('eject', Path('/dev/sr0'))],
        )

    def test_windows_watchdog(self) -> None:
        """Only events for a disc that is inserted or removed are used"""

        con = mock.Mock(
            WM_DEVICECHANGE=537,
            DBT_DEVICEARRIVAL=32768,
            DBT_DEVICEQUERYREMOVE=32769,
            DBT_DEVICEREMOVECOMPLETE=32772,
            DBT_DEVTYP_VOLUME=2,
        )
        api = mock.Mock()
        api.GetVolumeInformation.return_value = ('', 0, 0, 0, 'UDF')
        file = mock.Mock(DRIVE_CDROM=5)
        file.GetDriveType.return_value = 5
        struct = mock.Mock()
        struct.UnpackDEV_BROADCAST.return_value = mock.Mock(
            devicetype=2,
            unitmask=1 << 3,  # Is the D drive
        )
        modules = {
            'win32con': con,
            'win32api': api,
            'win32file': file,
            'win32gui': mock.Mock(),
            'win32gui_struct': struct,
        }
        name = 'automakemkv.watchdogs.windows'
        self.addCleanup(sys.modules.pop, name, None)
        with mock.patch.dict(sys.modules, modules):
            from automakemkv.watchdogs import windows
            progress = mock.Mock()
            progress.winId.return_value = 1
            watchdog = windows.Watchdog(progress)

        def run() -> None:
            for event in (32768, 32769, 32772):
                watchdog.event_handler(1, con.WM_DEVICECHANGE, event, 0)

        self.assertEqual(
            self.record(watchdog, run),
            [('insert', Path('D:')), ('eject', Path('D:'))],
        )

    def record(self, watchdog: QtCore.QThread, func: Callable) -> list:
        """Get all discs that a watchdog handles while running a function"""

        events = []
        for name in ('insert', 'eject'):
            signal = getattr(watchdog, f'HANDLE_{name.upper()}')
            try:
                signal.disconnect()
            except TypeError:  # Not connected to anything
                pass
            signal.connect(
                lambda dev, name=name: events.append((name, dev))
            )
        func()
        return events
