"""
Utilities for ripping titles

"""

import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from subprocess import Popen

from PyQt5 import QtCore

if sys.platform.startswith('win'):
    import ctypes

from .. import UUID_ROOT
from .. import ripper
from ..ui import dialogs

from . import RUNNING


class BaseWatchdog(QtCore.QThread):
    """
    Main watchdog for disc monitoring/ripping

    This thread will run a pyudev monitor instance, looking for changes in
    disc. On change, will spawn the DiscHandler object for handling loading
    of disc information from the database if exists, or prompting using for
    information via a GUI.

    After information is obtained, a rip of the requested/flagged tracks
    will start.

    """

    # Path of the dev device
    HANDLE_INSERT = QtCore.pyqtSignal(object)
    HANDLE_EJECT = QtCore.pyqtSignal(object)
    EJECT_DISC = QtCore.pyqtSignal()

    def __init__(
        self,
        progress,
        *args,
        root: Path = UUID_ROOT,
        cleanup: bool = True,
        **kwargs,
    ):
        super().__init__()
        self.log = logging.getLogger(__name__)

        self.HANDLE_INSERT.connect(self.handle_insert)
        self.HANDLE_EJECT.connect(self.handle_eject)

        self._cleanup = cleanup
        self._mounted = []
        self._failure = []
        self._success = []

        self.progress = progress
        self.root = root

    @property
    def ripping(self) -> bool:
        """If any disc is being ripped or has titles being extracted"""

        return any(obj.isRunning() for obj in self._mounted)

    @property
    def finished_backups(self) -> list[ripper.DiscHandler]:
        """
        Handlers that are using a finished backup, which could be deleted

        There are none if backups are never to be deleted.

        """

        return [
            obj
            for obj in self._mounted
            if obj.cleanup
            and obj.backup_path is not None
            and obj.backup_path.exists()
        ]

    def quit(self, *args, delete: Sequence[ripper.DiscHandler] = ()) -> None:
        """
        Stop looking for discs and stop everything that is running

        This waits for all threads to finish. All handlers are told to stop
        before waiting for any of them, so that they stop at the same time.

        Keyword arguments:
            delete (Sequence): Handlers to delete the backup of. Any that have
                since finished are ignored. All other finished backups are kept

        """

        RUNNING.set()
        self.wait()

        for obj in self._mounted:
            obj.close()

        for obj in self._mounted:
            self.log.info("%s - Waiting for threads to stop", obj.dev)
            obj.wait()
            if obj in delete:
                obj.remove_tmpdir()
            obj.release_tmpdir()

    @QtCore.pyqtSlot(object)
    def rip_failure(self, fname: Path):

        if RUNNING.is_set():
            return

        sender = self.sender()
        sender.wait()  # Wait for thread to finish
        dev = sender.dev
        dialog = dialogs.RipFailure(dev, fname)
        self._failure.append(dialog)
        dialog.FINISHED.connect(self._failure_closed)
        dialog.exec_()

    @QtCore.pyqtSlot(int)
    def _failure_closed(self, res: int):
        obj = self.sender()
        if obj in self._failure:
            self._failure.remove(obj)
        obj.deleteLater()

    @QtCore.pyqtSlot(object)
    def rip_success(self, fname: Path):
        """
        Display dialog to signal failed rip

        """

        if RUNNING.is_set():
            return

        sender = self.sender()
        sender.wait()  # Wait for thread to finish
        dev = sender.dev
        dialog = dialogs.RipSuccess(dev, fname)
        self._success.append(dialog)
        dialog.FINISHED.connect(self._success_closed)
        dialog.exec_()

    @QtCore.pyqtSlot(int)
    def _success_closed(self, res: int):
        obj = self.sender()
        if obj in self._success:
            self._success.remove(obj)
        obj.deleteLater()

    @QtCore.pyqtSlot()
    def rip_finished(self):
        """
        Display timed dialog to signal successful rip

        """

        sender = self.sender()
        sender.wait()  # Wait for thread to finish
        self.log.debug("%s - Processing finished event", sender.dev)
        sender.cancel(sender.dev)
        self.log.debug("%s - Sender obj   : %s", sender.dev, sender)
        self.log.debug("%s - Mounted list : %s", sender.dev, self._mounted)
        if sender in self._mounted:
            self._mounted.remove(sender)
        else:
            self.log.warning(
                "%s - Did not find sender object in _mounted",
                sender.dev,
            )

        sender.deleteLater()

    @QtCore.pyqtSlot(object)
    def handle_insert(self, dev: Path):

        if RUNNING.is_set():
            return

        # The last disc must be out, even if the drive did not report it
        self.handle_eject(dev)

        obj = ripper.DiscHandler(
            dev,
            self.root,
            self.progress,
            cleanup=self._cleanup,
        )

        obj.FAILURE.connect(self.rip_failure)
        obj.SUCCESS.connect(self.rip_success)
        obj.FINISHED.connect(self.rip_finished)
        obj.EJECT_DISC.connect(self.eject_disc)
        obj.IDENTIFIED.connect(self.disc_identified)
        self._mounted.append(obj)

    @QtCore.pyqtSlot(object)
    def handle_eject(self, dev: Path) -> None:
        """Tell handlers for the drive that their disc is out"""

        for obj in list(self._mounted):
            if obj.dev == dev:
                obj.disc_removed()

    @QtCore.pyqtSlot()
    def disc_identified(self) -> None:
        """
        Check for windows still open for discs that were in the same drive

        If the same disc was put back, then it is given back to the handler
        that is waiting for it, and the new handler is not needed.

        """

        sender = self.sender()
        for obj in list(self._mounted):
            if obj is sender or obj.dev != sender.dev or not obj.waiting:
                continue

            if obj.hashid == sender.hashid and sender.has_disc:
                sender.disc_removed()
                obj.disc_returned()
            else:
                obj.disc_replaced()

    @QtCore.pyqtSlot()
    def eject_disc(self) -> None:
        """
        Eject the disc, unless quitting

        """

        if RUNNING.is_set():
            return

        dev = self.sender().dev
        self.log.debug("%s - Ejecting disc", dev)

        if sys.platform.startswith('linux'):
            _ = Popen(['eject', dev])
        elif sys.platform.startswith('win'):
            command = f"open {dev}: type CDAudio alias drive"
            ctypes.windll.winmm.mciSendStringW(command, None, 0, None)
            ctypes.windll.winmm.mciSendStringW(
                "set drive door open",
                None,
                0,
                None,
            )
            ctypes.windll.winmm.mciSendStringW("close drive", None, 0, None)
