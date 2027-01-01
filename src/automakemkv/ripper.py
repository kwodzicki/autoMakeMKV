"""
Utilities for ripping titles

"""

import logging
import re
import copy
import shutil
import subprocess
from pathlib import Path
from threading import Event

from PyQt5 import QtCore

from . import SETTINGS
from . import MKVMERGE
from . import utils
from . import disc_hash
from . import makemkv
from . import path_utils
from .ui import metadata
from .ui.dialogs import BackupExists, DiscHashFailure
from .watchdogs import RUNNING

SIZE_POLL = 10
PLAYLIST_DIR = ('BDMV', 'PLAYLIST')
PLAYLIST_EXT = '.mpls'
STREAM_DIR = ('BDMV', 'STREAM')
STREAM_EXT = '.m2ts'
BACKUP_FILE = 'image.iso'
BUFFER_SIZE = 2**20 * 25
PROGRESS_REG = re.compile(r'Progress:\s*(\d+)%')  # From mkvmerge

# Temporary directories being used by a DiscHandler. Only use in main thread
IN_USE: set[Path] = set()

MAKEMKV_SETTINGS = utils.load_makemkv_settings()


class DiscHandler(QtCore.QObject):
    """
    Handle new disc event

    """

    # Path of the output file to be created
    FAILURE = QtCore.pyqtSignal(object)
    SUCCESS = QtCore.pyqtSignal(object)

    FINISHED = QtCore.pyqtSignal()
    EJECT_DISC = QtCore.pyqtSignal()
    IDENTIFIED = QtCore.pyqtSignal()  # Hash of the disc is known, or failed

    DISC_METADATA_DIALOG = QtCore.pyqtSignal(bool)
    # Path of the previous output file, or None if first title
    EXTRACT_TITLE = QtCore.pyqtSignal(object)

    def __init__(
        self,
        dev: Path,
        root: Path,
        progress,
        cleanup: bool = True,
        **kwargs,
    ):
        """
        Arguments:
            dev (Path): Dev device
            root (Path) : Location of the 'by-uuid' directory
                where discs are mounted. This is used to
                get the unique ID of the disc.

        """

        super().__init__()
        self.log = logging.getLogger(__name__)

        # Must be connected first, so is run before others are told of finish
        self.FINISHED.connect(self.release_tmpdir)
        self.DISC_METADATA_DIALOG.connect(self.disc_metadata_dialog)
        self.EXTRACT_TITLE.connect(self.extract_title)

        self._backup = False
        self._cancelled = False
        self._delay_eject = False  # used during backup then tag

        self._paths = {}
        self._npaths = 0
        self._nfail = 0

        # False once the disc is out of the drive. The drive must not be used
        # after that, as there may be a different disc in it
        self.has_disc = True
        self.is_bluray = False
        self.backup_path = None
        self.mnt = None

        self.dev = dev
        self.root = root
        self.progress = progress
        self.progress.CANCEL.connect(self.cancel)

        self.cleanup = cleanup

        self.disc_hasher = None
        self.options = None
        self.metadata = None
        self.question = None  # About an existing backup
        self.ripper = None
        self.extractor = None

        self.info = None
        self.discInfo = None
        self.titles = None

        # To handle windows mount points, use drive split. Will be
        # empty on linux/mac. Append monotonic time to directory to
        # help ensure not collisions
        if self.dev.drive == '':
            tmppath = self.dev.name
        else:
            tmppath = self.dev.drive.rstrip(":") + "_drive"

        self._tmpdir = {
            'extract': SETTINGS.outdir / tmppath,
            'backup': SETTINGS.tmpdir / tmppath,
        }
        self.tmpdir = None  # Set when a rip starts or a backup is used

        self.hashid = None

        # This is pretty quick
        self.discid = utils.get_discid(self.dev, self.root)

        # Finding mount point can take a little bit, so we do in thread.
        # On windows, this thread should finish right away
        self.dev_to_mnt = utils.DevToMount(self.dev)
        self.dev_to_mnt.FINISHED.connect(self.found_mount_point)
        self.dev_to_mnt.start()

    @property
    def paths(self) -> dict:
        return self._paths

    @paths.setter
    def paths(self, val):
        self._paths = val
        self._npaths = len(val)

    @property
    def hash(self) -> str | None:
        return self.hashid or self.discid

    @property
    def _base_tmpdir(self) -> Path:
        """Temporary directory for the drive, without the hash of the disc"""

        if self._backup and self.is_bluray:
            return self._tmpdir['backup']
        return self._tmpdir['extract']

    def new_tmpdir(self) -> Path:
        """
        Get temporary directory for the disc that is not being used

        The same disc can be inserted again while titles are still being
        extracted from its backup, so a number is added to the name of the
        drive if needed.

        Returns:
            Path: Directory named using the drive and hash of the disc

        """

        base = self._base_tmpdir
        if self.hash is None:
            return base

        num = 1
        tmpdir = base.with_name(f"{base.name}_{self.hash}")
        while tmpdir in IN_USE:
            num += 1
            tmpdir = base.with_name(f"{base.name}-{num}_{self.hash}")
        return tmpdir

    def claim_tmpdir(self, tmpdir: Path) -> None:
        """Set temporary directory and stop other discs from using it"""

        self.release_tmpdir()
        self.tmpdir = tmpdir
        IN_USE.add(tmpdir)

    @QtCore.pyqtSlot()
    def release_tmpdir(self) -> None:
        """
        Allow other discs to use the temporary directory

        The directory is removed if there is nothing in it.

        """

        if self.tmpdir is None:
            return

        IN_USE.discard(self.tmpdir)
        try:
            self.tmpdir.rmdir()
        except FileNotFoundError:  # Already deleted or was never created
            pass
        except OSError as err:  # Has a backup in it
            self.log.debug("%s - Leaving directory: %s", self.dev, err)
        self.tmpdir = None

    def find_backup(self) -> Path | None:
        """
        Find existing backup of the disc

        The backup may have been made in any drive, but this drive is checked
        first. Backups that are being created or extracted are skipped.

        Returns:
            Path | None: Path to the backup, or None if there is not one

        """

        base = self._base_tmpdir
        tmpdirs = [
            base.with_name(f"{base.name}_{self.hash}"),
            *sorted(base.parent.glob(f"*_{self.hash}")),
        ]
        for tmpdir in tmpdirs:
            backup = tmpdir / BACKUP_FILE
            if tmpdir not in IN_USE and backup.exists():
                return backup
        return None

    @property
    def waiting(self) -> bool:
        """If waiting for the user to decide what to do with a disc"""

        if self.backup_path is not None:  # Disc is not needed
            return False
        if self.metadata is not None:
            return not self.metadata.closing
        return self.options is not None or self.question is not None

    def disc_removed(self) -> None:
        """Turn off everything that needs the disc, as it is now gone"""

        if not self.has_disc:
            return

        self.has_disc = False
        if not self.waiting:
            return

        if self.metadata is not None and self.metadata.scanning:
            # Scan can not finish, so there is nothing to tag
            self.metadata.done(metadata.IGNORE)
            return

        for window in (self.options, self.metadata, self.question):
            if window is not None:
                window.set_disc(False)

    def disc_returned(self) -> None:
        """Continue with the disc, as it was put back in the drive"""

        self.log.info("%s - Disc was put back in the drive", self.dev)
        self.has_disc = True
        for window in (self.options, self.metadata, self.question):
            if window is not None:
                window.set_disc(True)

    def disc_replaced(self) -> None:
        """Close windows that are of no use with another disc in the drive"""

        self.log.info("%s - Different disc in the drive", self.dev)
        if self.options is not None:
            self.options.done(metadata.IGNORE)
        elif self.metadata is not None:
            self.metadata.disc_replaced()

    def check_disc(self) -> bool:
        """
        Check that can use the disc; must be done before using the drive

        Returns:
            bool: True if can use the disc. If False, then there is nothing
                left to do and the handler is finished

        """

        if self.has_disc:
            return True

        self.log.info("%s - Disc is not available, ignoring", self.dev)
        self.FINISHED.emit()
        return False

    @QtCore.pyqtSlot()
    def eject(self) -> None:
        """Eject the disc, but never one that belongs to another handler"""

        if not self.has_disc:
            self.log.debug("%s - Disc is already out, not ejecting", self.dev)
            return

        self.has_disc = False
        self.EJECT_DISC.emit()

    def isRunning(self):
        """
        Check if ripping the disc or extracting titles from its backup

        """

        return self.ripper is not None or self.extractor is not None

    def use_existing_backup(self, single: bool = False) -> int:
        """
        Ask user if an existing backup, if there is one, should be used

        This also sets the temporary directory, which has the backup in it. If
        a new backup is requested, then it will replace the existing one.

        Keyword arguments:
            single (bool): If set, then only one title is to be ripped, which
                does not need a backup

        Returns:
            int: Result from the BackupExists dialog. If there is not a backup,
                then is BackupExists.USE_DISC

        """

        backup = self.find_backup()
        if backup is None:
            return BackupExists.USE_DISC

        # Must be before asking, as other discs are handled while waiting
        self.claim_tmpdir(backup.parent)
        self.question = BackupExists(backup, single=single)
        result = self.question.exec_()
        self.question = None
        if result == BackupExists.USE_DISC and single:
            self.release_tmpdir()  # Not replacing the backup, so not needed
        return result

    @property
    def threads(self) -> list[QtCore.QThread]:
        """All threads that may be running; each has a cancel method"""

        threads = (
            self.dev_to_mnt,
            self.disc_hasher,
            None if self.metadata is None else self.metadata.loadDisc,
            self.ripper,
            self.extractor,
        )
        return [thread for thread in threads if thread is not None]

    def wait(self) -> None:
        """Wait for all threads to finish"""

        for thread in self.threads:
            thread.wait()

    def close(self) -> None:
        """
        Stop everything, as the app is quitting

        This does not wait for the threads to finish. Nothing new is started
        after this, as there is no disc and the handler is cancelled.

        """

        self.has_disc = False
        self._cancelled = True
        for thread in self.threads:
            thread.cancel()

    @QtCore.pyqtSlot(object)
    def cancel(self, dev: Path):
        """
        Kill/close all objects

        This needs to accept a dev variable becasue the signal that
        triggers it comes from the main progress widget, which is not tied
        to a specific dev, but rather tracks a collection of progress
        widgets. These widgets are tracked by the source of the MakeMKV
        command; a disc/dev or a backup file. This is what is passed here
        and used to check that we are trying to cancel the correct object.

        After a disc is backed up, there may be a new disc in the drive, so
        only the source that is being used now can be cancelled.

        """

        if dev != (self.backup_path or self.dev):
            return

        # Nothing to cancel, so this is for another disc that is in the drive
        if self.waiting:
            return

        self._cancelled = True
        if self.ripper is not None:
            self.log.debug("%s - Cancelling ripper", dev)
            self.ripper.CANCEL.emit()

        if self.extractor is not None:
            self.log.debug("%s - Cancelling extractor", dev)
            self.extractor.CANCEL.emit()

    @QtCore.pyqtSlot(object)
    def found_mount_point(self, mnt: Path | None) -> None:
        """
        Callback for mount point found

        On windows, the 'dev' device is the mount point, so it takes no time
        to look that up. However, on Linux, everything is done by /dev/
        device and udev events for a disc insert can come before the disc is
        fully mounted to a path. So, there are tries/retries that occur when
        trying to deteremine the mount point from the /dev/ device. This is
        done in a QThread so as to not block GUI operations.

        When the search is finished, the objects FINISHED signal is emitted,
        calling this method to set up a DiscHash lookup.

        Arguments:
            mnt (Path | None): The mount point of the disc. If no mount
                point determined, this will be None

        """

        # Clean up the thread object for mount point lookup. The thread may
        # still be returning from run(), and deleting a running thread aborts
        self.dev_to_mnt.wait()  # Should be quick
        self.dev_to_mnt.deleteLater()
        self.dev_to_mnt = None

        if not self.check_disc():
            return

        # We compute disc hash in thread to keep the GUI alive.
        # When finished will trigger the disc_lookup method,
        # passing in the disc hash
        self.mnt = mnt
        self.disc_hasher = disc_hash.DiscHasher(self.mnt)
        self.disc_hasher.FINISHED.connect(self.disc_lookup)
        self.disc_hasher.start()

    @QtCore.pyqtSlot(str, bool)
    def disc_lookup(self, hashid: str, is_bluray: bool):
        """
        Get information about a disc

        Given the /dev path to a disc, load information from database if
        it exists or open GUI for user to input information

        Arguments:
            hashid (str) : Checksum/hash of the disc
            is_bluray (bool): Is the disc a bluray or not based on directory
                structure

        """

        if self.disc_hasher is not None:
            self.disc_hasher.wait()  # Should be quick
            self.disc_hasher.deleteLater()
            self.disc_hasher = None

        self.is_bluray = is_bluray
        # If hash is an emtpy string, then ensure that attribute is None
        self.hashid = hashid if hashid != '' else None

        # If another handler was waiting for this disc, then it takes the disc
        if self.has_disc:
            self.IDENTIFIED.emit()
        if not self.check_disc():
            return

        if self.hashid is None:
            self.log.info(
                "%s - No hash for disc, ignoring",
                self.dev,
            )
            DiscHashFailure(self.dev, self.mnt).exec_()
            self.FINISHED.emit()
            return

        # Get title informaiton for tracks to rip
        self.log.info("%s - UUID of disc: %s", self.dev, self.discid)
        self.log.info("%s - Hash of disc: %s", self.dev, self.hashid)
        info = metadata.utils.load_metadata(
            self.dev,
            discid=self.discid,
            hashid=self.hashid,
            dbdir=SETTINGS.dbdir,
        )

        # Open dics metadata GUI and register "callback" for when closes
        if info is None:
            self.DISC_METADATA_DIALOG.emit(False)
            return

        # Update mounted information and run rip_disc
        self.info = info
        self.existing_disc(metadata.RIP)

    @QtCore.pyqtSlot(int)
    def existing_disc(self, result: int):
        """
        Handler for disc that exists in database

        If a disc hash exists in the database, then this method is called
        to display a time-delayed close window prompting the user what to
        do with the disc; ignore the disc, open the metdata window to edit
        information, or save data from the disc.

        Arguments:
            result (int): Flag indicating what to do with the disc. See the
                global attributes IGNORE, SAVE, RIP, etc.

        """

        # If metadata attribute is not None, then must be new disc or
        # the user edited/updated something
        if self.metadata is not None:
            self.log.debug("%s - Cleaning up the metadata window", self.dev)
            self.info = self.metadata.info
            self.discInfo = self.metadata.discInfo
            self.titles = self.metadata.titles

            self.metadata.deleteLater()
            self.metadata = None

        # Check the "return" status of the dialog
        if result == metadata.IGNORE:
            self.log.info("%s - Ignoring disc", self.dev)
            self.FINISHED.emit()
            return

        # If we are OPENING the disc info for editing
        if result == metadata.OPEN:
            self.DISC_METADATA_DIALOG.emit(True)
            return

        # Data already saved to disc by the metadata editor
        if result == metadata.SAVE:
            self.log.info("%s - Requested metadata save and eject", self.dev)
            self.eject()
            self.FINISHED.emit()
            return

        # If we want to backup, then reopen metadata for tagging
        if result == metadata.BACKUP_THEN_TAG:
            self._backup = True
            self._delay_eject = True
            choice = self.use_existing_backup()
            if choice == BackupExists.CANCEL:
                self.log.info("%s - Ignoring disc", self.dev)
                self.FINISHED.emit()
                return

            if choice == BackupExists.USE_EXISTING:
                # If using existing, then go straight to tagging
                self.backup_then_tag(self.tmpdir / BACKUP_FILE)
                return

            if not self.check_disc():
                return

            if self.tmpdir is None:
                self.claim_tmpdir(self.new_tmpdir())

            self.ripper = RipDisc(
                self.dev,
                self.info,
                self.tmpdir / BACKUP_FILE,
                self.progress,
                eject=False,  # Do NOT eject when doing backup then tag
            )
            self.ripper.FAILURE.connect(self.FAILURE.emit)
            self.ripper.SUCCESS.connect(self.SUCCESS.emit)
            self.ripper.EJECT_DISC.connect(self.eject)
            self.ripper.FINISHED.connect(self.backup_then_tag)
            self.ripper.start()
            return

        # Initialize ripper object
        if result != metadata.RIP:
            self.log.error("%s - Unrecognized option: %d", self.dev, result)
            self.FINISHED.emit()
            return

        if self.info is None:
            self.log.error("%s - No title information found/entered", self.dev)
            self.FINISHED.emit()
            return

        self.options = metadata.ExistingDiscOptions(
            self.dev,
            self.info,
            SETTINGS.convention,
            SETTINGS.extras,
            SETTINGS.everything,
        )
        self.options.FINISHED.connect(self.handle_metadata)

    @QtCore.pyqtSlot(bool)
    def disc_metadata_dialog(self, load_existing: bool = False):

        if not self.check_disc():
            return

        # Open dics metadata GUI and register "callback" for when closes
        self.metadata = metadata.DiscMetadataEditor(
            self.dev,
            self.hashid,
            SETTINGS.dbdir,
            load_existing=load_existing,
        )
        self.metadata.FINISHED.connect(self.existing_disc)

    @QtCore.pyqtSlot(object)
    def backup_then_tag(self, backup_path: Path):
        """
        Arguments:
            backup_path (Path): Path to the disc backup

        """

        if not self.clean_ripper():
            self.log.warning("Backup failed, not opening metadata window!")
            self.FINISHED.emit()
            return

        # Titles are not extracted after cancelling, so nothing to tag
        if self._cancelled:
            self.log.info("%s - Cancelled, leaving backup", self.dev)
            self.FINISHED.emit()
            return

        self.backup_path = backup_path
        self.metadata = metadata.DiscMetadataEditor(
            self.dev,
            self.hashid,
            SETTINGS.dbdir,
            discInfo=self.discInfo,
            titles=self.titles,
            load_existing=True,
            backed_up=True,
        )
        self.metadata.FINISHED.connect(self.existing_disc)

    @QtCore.pyqtSlot(int)
    def handle_metadata(self, result: int) -> None:
        """
        Main handler for options and metadata events

        When a disc is inserted, if it is in the database and options window
        is presented asking how to handle the disc. If the disc is not in the
        database, then a dialog for tagging the disc is presented. When either
        of those windows is closed, the method is used as a callback for how
        to handle the user's selection.

        The value passed into this fuction is one of any number of integers
        (set in the metadata.py module) signaling what to do.

        Arguments:
            result (int): Return code from options or metadata dialog for how
                to process the disc

        """

        # Get convention from window; we update the attribute because
        # if they changed it and then opened to edit metadata, the
        # selection would be lost.
        convention = self.options.convention
        checked = self.options.checked
        self.log.debug("%s - Cleaning up the options window", self.dev)
        self.options.deleteLater()
        self.options = None

        # Check the "return" status of the dialog
        if result == metadata.IGNORE:
            self.log.info("%s - Ignoring disc", self.dev)
            self.FINISHED.emit()
            return

        # If we are OPENING the disc info for editing
        if result == metadata.OPEN:
            self.DISC_METADATA_DIALOG.emit(True)
            return

        # Initialize ripper object
        if result != metadata.RIP:
            self.log.error("%s - Unrecognized option: %d", self.dev, result)
            self.FINISHED.emit()
            return

        if self.info is None:
            self.log.error("%s - No title information found/entered", self.dev)
            self.FINISHED.emit()
            return

        # I got a little lazy and did not want to rewrite the outfile code.
        # So, if we have checked values, then we filter down the list of
        # titles in a copy of the info dict to only those that have been
        # checked by the user. We also set everything = True and extras = False
        # to ensure that all titles, which have been manually filtered, are
        # ripped.
        info = copy.deepcopy(self.info)
        info['titles'] = {
            key: val
            for i, (key, val) in enumerate(info['titles'].items())
            if checked[i]
        }

        # Get all paths to output files created during rip
        self.paths = dict(
            path_utils.outfile(
                SETTINGS.outdir,
                info,
                everything=True,
                extras=False,
                convention=convention,
            )
        )

        # Get list of all titles in the info dict
        title_nums = list(self.info['titles'].keys())
        for title in title_nums:
            if title not in self.paths:
                _ = self.info['titles'].pop(title)

        # If backup_path is set, then we did a backup then tag event, so disc
        # is already backed up and we need to extract titles.
        if self.backup_path is not None:
            self.rip_finished(self.backup_path)
            return

        if len(self.paths) == 0:
            self.log.warning("%s - No titles selected, ignoring", self.dev)
            self.FINISHED.emit()
            return

        # Use an existing backup, even for one title, as is faster than using
        # the disc. This must be set first as it changes where backups are
        self._backup = True
        choice = self.use_existing_backup(single=len(self.paths) == 1)
        if choice == BackupExists.CANCEL:
            self.log.info("%s - Ignoring disc", self.dev)
            self.FINISHED.emit()
            return

        if choice == BackupExists.USE_EXISTING:
            self.eject()
            self.rip_finished(self.tmpdir / BACKUP_FILE)
            return

        if not self.check_disc():
            return

        self._backup = len(self.paths) > 1
        if self.tmpdir is None:
            self.claim_tmpdir(self.new_tmpdir())

        self.log.debug(
            "%s - Creating temporary directory : '%s'",
            self.dev,
            self.tmpdir,
        )
        self.tmpdir.mkdir(parents=True, exist_ok=True)

        # Set up ripper based on single or multi-title rip
        # The FINISHED signal processing is specific to type
        # of rip
        if not self._backup:
            title, output = list(self.paths.items())[0]
            self.ripper = RipTitle(
                self.dev,
                title,
                self.info,
                output,
                self.tmpdir,
                self.progress,
            )
        else:
            self.ripper = RipDisc(
                self.dev,
                self.info,
                self.tmpdir / BACKUP_FILE,
                self.progress,
            )

        # These signals are the same for both rip types
        self.ripper.FAILURE.connect(self.FAILURE.emit)
        self.ripper.SUCCESS.connect(self.SUCCESS.emit)
        self.ripper.EJECT_DISC.connect(self.eject)
        self.ripper.FINISHED.connect(self.rip_finished)

        # Start the thread
        self.ripper.start()

    def clean_ripper(self) -> bool:
        """
        Delete the ripper, if there is one, and its progress

        There is no ripper when using an existing backup. The progress in that
        case, if any, is for another disc in the drive.

        Returns:
            bool: False if the rip failed, True otherwise

        """

        if self.ripper is None:
            return True

        self.log.debug("%s - Cleaning up the ripper thread", self.dev)
        self.ripper.wait()  # This "shouldn't" take too long
        success = self.ripper.result
        self.ripper.deleteLater()
        self.ripper = None
        self.progress.MKV_REMOVE_DISC.emit(self.dev)
        return success

    @QtCore.pyqtSlot(object)
    def rip_finished(self, backup_path: Path) -> None:
        """
        Handle cleanup/title extraction after rip

        If extracting only one title from the disc, then we just clean
        up some objects and emit a FINISHED signal. Otherwise, we need
        to extract titles from the disc backup, and so we set up an
        extractor instance and get that started.

        Arguments:
            backup_path (Path): Full path to the backup of the disc to extract
                titles from

        """

        # If RipTitle instance, then we are done
        single = isinstance(self.ripper, RipTitle)
        success = self.clean_ripper()
        if success:
            if single:
                self.FINISHED.emit()
            else:
                self.backup_path = backup_path
                # Only show progress if there are titles to extract
                if self._npaths > 0:
                    self.progress.MKV_ADD_DISC.emit(
                        backup_path,
                        self.info,
                        False,
                    )
                self.EXTRACT_TITLE.emit(None)

        # IF failed, then emit FINISHED for cleanup
        if not success:
            self.FINISHED.emit()

        # If eject was delayed, run eject now
        if self._delay_eject:
            self.log.debug('%s - Running delayed eject', self.dev)
            self.eject()

    @QtCore.pyqtSlot(object)
    def extract_title(self, previous_output: Path | None) -> None:
        """
        Handle title extraction from backup

        When extracting multiple titles from a disc, a full backup
        is done to reduce the overhead of multiple set-up scans of
        the disc. So, after backup is done, this method is triggered
        to start extraction of each title in sequence. This is done
        by connecting the FINISHED signal of each extraction object
        back to this method so that after each one finishes, we
        retrigger this method to extract the next one.

        Arguments:
            previous_output (Path | None): Full path of output file from
                previous extraction. This is None when called after the full
                disc rip, as no titles have been extracted yet

        """

        # If the extractor is defined, then ensure is stopped and delete
        if self.extractor is not None:
            self.extractor.wait()
            self.extractor.deleteLater()

        if previous_output is not None:
            self._nfail += not previous_output.exists()

        # If quitting, then the last title may have been stopped by Ctrl-C
        # before this was told to close
        if RUNNING.is_set():
            self._cancelled = True

        # If there are still titles to extract (paths left) AND we have
        # not had a cancel event
        if len(self.paths) > 0 and not self._cancelled:
            # Run title extration based on the media_type
            if self.info.get('media_type', '') == 'DVD':
                self.extractor = ExtractFromDVD(
                    self.backup_path,
                    self.paths,
                    self.tmpdir,
                    self.progress,
                )
            else:
                self.extractor = ExtractFromBluRay(
                    self.backup_path,
                    self.paths,
                    self.info,
                    self.progress
                )

            self.extractor.FAILURE.connect(self.FAILURE.emit)
            self.extractor.SUCCESS.connect(self.SUCCESS.emit)
            self.extractor.FINISHED.connect(self.extract_title)
            self.extractor.start()

            return

        # If made here, then all extractions have finished OR cancelled
        self.extractor = None
        self.progress.MKV_REMOVE_DISC.emit(self.backup_path)

        if self._cancelled:
            self.log.info(
                "%s - Cancelled, leaving temporary directory: %s",
                self.dev,
                self.tmpdir,
            )
        elif self._nfail > 0:
            self.log.warning(
                "%s - Extraction(s) failed, leaving temporary directory: %s",
                self.dev,
                self.tmpdir,
            )
        elif self._npaths == 0:
            self.log.warning(
                "%s - No titles requested, leaving temporary directory: %s",
                self.dev,
                self.tmpdir,
            )
        elif self.cleanup:
            self.remove_tmpdir()

        # Emit FINISHED to ensure cleanup of the object
        self.FINISHED.emit()

    def remove_tmpdir(self) -> None:
        """Delete the temporary directory and the backup in it"""

        self.log.debug(
            "%s - Removing temporary directory: %s",
            self.dev,
            self.tmpdir,
        )

        if self.tmpdir.is_dir():
            try:
                shutil.rmtree(self.tmpdir)
            except Exception as err:
                self.log.warning(
                    "Failed to remove directory '%s': %s",
                    self.tmpdir,
                    err,
                )
        elif self.tmpdir.is_file():
            try:
                self.tmpdir.unlink()
            except Exception as err:
                self.log.warning(
                    "Failed to remove file '%s': %s",
                    self.tmpdir,
                    err,
                )


class RipTitle(makemkv.MakeMKVRip):
    """
    Extract a single title from disc

    """

    def __init__(
        self,
        dev: Path,
        title: str,
        info: dict,
        fname: Path,
        tmpdir: Path,
        progress,
    ):
        """
        Rip a given title from a disc

        Rip a title from the given disc to
        a specific output file.

        Arguments:
            title (str) : Title to rip
            output (str) : Name of the output file
            info (dict): Info about tracks on the disc; needed
                for progress window
            fname (Path): Output file name for the title

        Returns:
            bool : True if ripped, False otherwise

        """

        super().__init__(
            'mkv',
            dev=dev,
            title=title,
            output=tmpdir,
        )

        self.fname = fname
        self.info = info
        self.progress = progress
        self.connect_progress(progress, self.dev)
        self.progress.MKV_ADD_DISC.emit(self.dev, info, False)

    def run(self):
        """Run in thread"""

        try:
            self._result = self.rip()
        except Exception as err:
            self.log.exception(
                "%s - Failed to rip title: %s",
                self.source[1],
                err,
            )
            self.FAILURE.emit(self.fname)
        else:
            if self._result is True:
                self.SUCCESS.emit(self.fname)
            elif self._result is False:
                self.FAILURE.emit(self.fname)
        self.FINISHED.emit(self.fname)

    def rip(self):

        self.log.info("[%s - %s] Ripping rip title", self.dev, self.title)
        self.progress.MKV_CUR_TRACK.emit(self.dev, self.title)

        self.makemkvcon()  # Start process for rip/extract
        self.read_output()  # Wait for process to finish

        # Eject the disc
        self.EJECT_DISC.emit()

        # Get listing of files in output directory
        files = [
            item
            for item in self.output.iterdir()
            if item.suffix == '.mkv'
        ]

        # If bad return code or failure
        if self.returncode != 0 or self.failure:
            self.log.error(
                "%s - Error ripping track '%s'",
                self.dev,
                self.title,
            )
            fdirs = []
            for fname in files:
                fdir = fname.parent
                fdirs.append(fdir)
                fname.unlink()
            for fdir in set(fdirs):
                try:
                    fdir.rmdir()
                except OSError as err:  # Not empty if a backup is in it
                    self.log.debug("%s - Leaving dir: %s", self.dev, err)
                else:
                    self.log.debug("%s - Removed dir: %s", self.dev, fdir)

            return False

        if len(files) == 0:
            self.log.error(
                "%s - Something went wrong, no output file found!",
                self.dev,
            )
            return False

        if len(files) > 1:
            self.log.error("%s - Too many output files: %s", self.dev, files)
            for fname in files:
                fname.unlink()
            return False

        self.log.info(
            "%s - Renaming file '%s' ---> '%s'",
            self.dev,
            files[0],
            self.fname,
        )
        # Ensure output directory exists
        self.fname.parent.mkdir(parents=True, exist_ok=True)
        # Rename the file
        files[0].rename(self.fname)
        # kwargs_file =

        return True


class RipDisc(makemkv.MakeMKVRip):
    """
    Full disc backup

    """

    def __init__(
        self,
        dev: Path,
        info: dict,
        output: Path,
        progress,
        eject: bool = True,
    ):
        """
        Rip a given title from a disc

        Rip a title from the given disc to
        a specific output file.

        Arguments:
            dev (Path) : Path of disc to backup
            info (dict): Inforamtion about disc
            output (Path): File or directory to backup to
            progress (str): Main progress widget

        """

        super().__init__(
            'backup',
            dev=dev,
            decrypt=True,
            output=output,
        )

        self._eject = eject
        self.progress = progress
        self.connect_progress(progress, self.dev)
        self.progress.MKV_ADD_DISC.emit(self.dev, info, True)

    def run(self):
        """Run in thread"""

        try:
            self._result = self.rip()
        except Exception as err:
            self.log.exception(
                "%s - Failed to rip title: %s",
                self.dev,
                err,
            )
            self.FAILURE.emit(self.output)
        else:
            if self._result is True:
                self.SUCCESS.emit(self.output)
            elif self._result is False:
                self.FAILURE.emit(self.output)
        self.FINISHED.emit(self.output)

    def rip(self) -> bool:
        """
        Backup disc then extract titles

        Create a decrypted backup of the disc and then extract the requested
        titles. In most cases this will be faster than re-running makemkvcon
        for each title as there can be signifcant time spent scanning the disc
        to determine the layout of titles.

        Returns:
            bool : True if ripped, False otherwise

        """

        self.log.debug('%s - Running rip disc', self.dev)

        # If output already exists, then delete it
        if self.output.exists():
            try:
                self.output.unlink()
            except IsADirectoryError:
                shutil.rmtree(self.output)
            except FileNotFoundError:
                pass

        # Start process for backup
        self.makemkvcon()
        if self.proc is None:
            self.log.error("%s - Backup did not start", self.dev)
            return False

        self.read_output()  # Wait for process to finish

        # Eject the disc if _eject set
        if self._eject:
            self.EJECT_DISC.emit()

        # If bad return code or failure
        if self.returncode != 0 or self.failure:
            self.log.warning("%s - Error backing up disc", self.dev)

            try:
                self.output.unlink()
            except IsADirectoryError:
                shutil.rmtree(self.output)
            except FileNotFoundError:
                pass
            self.log.debug("%s - Removed dir: %s", self.dev, self.output)
            return False

        return True


class ExtractFromDVD(makemkv.MakeMKVRip):
    """
    Extract a title from a DVD backup

    """

    def __init__(self, src: Path, paths: dict, tmpdir: Path, progress):
        """
        Extract a given title from a DVD backup

        Arguments:
            src (Path): Path to DVD backup iso
            paths (dict): Dictionary with keys indicating title to extract
                and values file to extract/move to
            tmpdir (Path): Temporary directory to extract titles to
            progress: Progress widget

        """

        title = tuple(paths.keys())[0]
        super().__init__(
            'mkv',
            title=title,
            iso=src,
            output=tmpdir,
        )

        self.src = src
        self.paths = paths
        self.progress = progress
        self.connect_progress(progress, self.src)

    def run(self):
        """Run in thread"""

        output = self.paths.pop(self.title)  # Remove reference to title here
        try:
            self._result = self.extract(output)
        except Exception as err:
            self.log.exception(
                "%s - Failed to rip title: %s",
                self.source[1],
                err,
            )
            self.SUCCESS.emit(output)
        else:
            if self._result is True:
                self.SUCCESS.emit(output)
            elif self._result is False:
                self.FAILURE.emit(output)

        self.FINISHED.emit(output)

    def extract(self, output: Path) -> bool | None:
        self.log.debug('%s - Running extract title', self.src)

        # Get output path for file

        if output.is_file():
            self.log.warning(
                "%s - Output file already exists, skipping: %s",
                self.src,
                output,
            )
            return

        # If progress is set, then update current track
        self.progress.MKV_CUR_TRACK.emit(self.src, self.title)

        # Start the extract process
        self.makemkvcon()
        self.read_output()  # Wait for process to finish

        # Get base name of the source file and then get all files in the
        # output directory that are NOT then source file
        fname = self.src.name
        files = [
            item
            for item in self.output.iterdir()
            if item.name != fname
        ]

        # If there was an error during extration
        if self.returncode != 0 or self.failure:
            self.log.warning(
                "%s - Failed to extract title %s from backup",
                self.src,
                self.title,
            )
            if len(files) > 0:
                for file in files:
                    file.unlink()

            return False

        # If number of files found is different that one (1)
        if len(files) != 1:
            self.log.error("%s - Too many output files!", self.src)
            for fname in files:
                fname.unlink()
            return False

        # Rename/move the extracted file to where it should be
        self.log.info(
            "%s - Renaming file '%s' ---> '%s'",
            self.src,
            files[0],
            output,
        )
        # Ensure output directory exists
        output.parent.mkdir(parents=True, exist_ok=True)

        # Rename the file
        files[0].rename(output)

        return True


class ExtractFromBluRay(QtCore.QThread):
    """
    Extract title from BluRay backup

    """

    # Path of the output file
    FAILURE = QtCore.pyqtSignal(object)
    CANCEL = QtCore.pyqtSignal()
    SUCCESS = QtCore.pyqtSignal(object)
    FINISHED = QtCore.pyqtSignal(object)

    def __init__(self, src: Path, paths: dict, info: dict, progress):
        """
        Rip titles from Blu-Ray backup directory

        Blu-ray discs are backed up to a directory, not a ISO file. This
        causes some issues when rescanning the data using MakeMKV where titles
        may not be added in the same order as when accessing the disc.

        So, this method iterates over the titles to rip and and use the source
        filename (.m2ts or .mpls) and the mkvmerge command from MKVToolNix to
        'extract' the titles.

        The language settings from MakeMKV are loaded/used in this process so
        only the preferred languages end up in the output MKV file.

        Argumnets:
            paths (dict): Title numbers and output files to rip
            src (Path): Source location of the backup directory

        Returns:
            None

        """

        super().__init__()

        self.log = logging.getLogger(__name__)
        self._running = Event()
        self._running.set()

        self._result = None
        self.proc = None

        self.src = src
        self.paths = paths
        self.info = info
        self.progress = progress
        self.title = tuple(self.paths.keys())[0]

        self.CANCEL.connect(self.cancel)

    @property
    def result(self):
        return self._result

    @QtCore.pyqtSlot()
    def cancel(self):
        """Kill the mkvmerge process"""
        self.log.info('%s - Cancel request', self.src)
        # Must be cleared before checking for process; see extract()
        self._running.clear()
        if self.proc:
            self.log.info('%s - Killing process', self.src)
            self.proc.kill()

    def run(self):
        """Run thread"""

        output = self.paths.pop(self.title)  # Remove reference to title here
        try:
            self._result = self.extract(output)
        except Exception as err:
            self.log.exception(
                "%s - Failed to rip title: %s",
                self.src,
                err,
            )
            self.FAILURE.emit(output)
        else:
            if self._result is True:
                self.SUCCESS.emit(output)
            elif self._result is False:
                self.FAILURE.emit(output)

        self.FINISHED.emit(output)

    def extract(self, output: Path) -> bool | None:
        # Try to get preferred language from MakeMKV settings and set
        # lang_opts if found
        lang = MAKEMKV_SETTINGS.get('app_PreferredLanguage', None)
        if lang is not None:
            lang_opts = [
                '--default-language', lang,
                '--audio-tracks', lang,
                '--subtitle-tracks', lang,
            ]

        if output.is_file():
            self.log.warning(
                "%s - Output file already exists, skipping: %s",
                self.src,
                output,
            )
            return

        # Ensure directory for output file exists
        output.parent.mkdir(parents=True, exist_ok=True)

        # Try to get the source playlist/stream for the title
        title_src = (
            self
            .info
            .get('titles', {})
            .get(self.title, {})
            .get('Source FileName', None)
        )
        if title_src is None:
            self.log.error(
                "%s - Failed to find playlist name for title '%s', "
                "skipping.",
                self.src,
                self.title,
            )
            return False

        # Build full path to file based on extension
        if title_src.endswith(PLAYLIST_EXT):
            title_src = self.src.joinpath(*PLAYLIST_DIR, title_src)
        elif title_src.endswith(STREAM_EXT):
            title_src = self.src.joinpath(*STREAM_DIR, title_src)
        else:
            self.log.warning(
                "%s - File not currently supported: %s",
                self.src,
                title_src,
            )
            return False

        outtmp = self.src.with_suffix(".mkv")
        # Build mkvmerge command to run
        cmd = [MKVMERGE, '-o', str(outtmp)]
        if lang is not None:
            cmd.extend(lang_opts)
        cmd.append(str(title_src))

        # Set current track on progress
        self.progress.MKV_CUR_TRACK.emit(self.src, self.title)

        # Set the track progress title (PRGC) and the overall progress
        # title (PRGT); codes are from MakeMKV
        self.progress.MKV_PROGRESS_TITLE.emit(
            self.src, 'PRGC', 'Extracting title',
        )
        self.progress.MKV_PROGRESS_TITLE.emit(
            self.src, 'PRGT', 'Progress',
        )

        self.log.debug("%s - Running command: %s", self.src, cmd)
        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            # Also splits progress updates, which end with '\r'
            universal_newlines=True,
        )
        # Process did not exist yet if cancelled while it was being started
        if not self._running.is_set():
            self.proc.kill()

        with self.proc:  # Closes the pipe and waits for process to finish
            for line in self.proc.stdout:
                self.parse_line(line.rstrip())

        if self.proc.returncode != 0:
            try:
                outtmp.unlink()  # Delete the file on failure
            except Exception:
                pass
            return False

        if self.on_same_filesystem(outtmp, output):
            self.move_file(outtmp, output)
        else:
            self.copy_file(outtmp, output)

        # Check for running; will not be set if ripper cancelled
        if not self._running.is_set():
            try:
                output.unlink()  # Delete the file on failure
            except Exception:
                pass

            return False

        return True

    def parse_line(self, line: str) -> None:
        """
        Parse line from mkvmerge

        Extracting is the first half of the overall progress, as the file still
        has to be moved to its final location.

        Arguments:
            line (str): Line of output from mkvmerge

        """

        match = PROGRESS_REG.match(line)
        if match is None:
            self.log.debug("%s - %s", self.src, line)
            return

        percent = int(match.group(1))
        self.progress.MKV_PROGRESS_VALUE.emit(
            self.src,
            percent,
            percent // 2,
            100,
        )

    def move_file(self, src_f: Path, dst_f: Path) -> None:
        """
        Move file instantly to new name

        """

        # Update the track proress title
        self.progress.MKV_PROGRESS_TITLE.emit(
            self.src,
            'PRGC',
            'Moving file...',
        )
        src_f.replace(dst_f)
        self.progress.MKV_PROGRESS_VALUE.emit(self.src, 100, 100, 100)

    def copy_file(self, src_f: Path, dst_f: Path) -> None:
        """
        Copy file, with progress, to new name

        """

        # Update the track proress title
        self.progress.MKV_PROGRESS_TITLE.emit(
            self.src,
            'PRGC',
            'Copying file...',
        )

        # File move with progress
        total_size = src_f.stat().st_size
        copied = 0
        with open(src_f, mode='rb') as src, open(dst_f, mode='wb') as dst:
            while self._running.is_set():
                chunk = src.read(BUFFER_SIZE)
                if not chunk:
                    break
                copied += dst.write(chunk)

                # Compute copied percentage
                percent = (copied / total_size) * 100
                # Update the progress bars; note that overall progress is
                # half of copy progress + 50 as the MKVMERGE was the first
                # 50% of progress
                self.progress.MKV_PROGRESS_VALUE.emit(
                    self.src,
                    int(percent),
                    int(percent / 2) + 50,
                    100,
                )
        src_f.unlink()

    @staticmethod
    def on_same_filesystem(path1: Path, path2: Path) -> bool:
        """
        Return True if path1 and path2 are on the same filesystem.

        """

        if not path1.exists():
            raise FileNotFoundError(f"{path1} does not exist")

        if not path2.exists():
            path2 = path2.resolve().parent

        return path1.stat().st_dev == path2.stat().st_dev
