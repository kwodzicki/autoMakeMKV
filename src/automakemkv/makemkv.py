"""
Utilities for running MakeMKV

"""

import logging
import re

from functools import partial
from pathlib import Path
from threading import Event
from subprocess import (
    Popen,
    PIPE,
    STDOUT,
    TimeoutExpired,
)

from PyQt5 import QtCore

from . import MAKEMKVCON
from .mkv_lookup import AP

DEVICE_MSG = 'DRV:'
PROGRESS_MSG = 'PRG'
SANITIZE = (
    DEVICE_MSG,
    'MSG:1004',
    'MSG:2003',
    'MSG:3338',
)

SPLIT = re.compile(r'(".*?"|[^,]+)')
DEFAULT_KWARGS = {
    'robot': True,
    'noscan': True,
    'minlength': 0,
    'messages': '-stdout',
    'progress': '-same',  # Write to same place as messages
}

SWITCHES = ('noscan', 'robot', 'decrypt')
SOURCES = ('iso', 'file', 'disc', 'dev')
COMMANDS = ('info', 'mkv', 'backup', 'f', 'reg')
COMPLETE_PATTERN = 'Copy Complete'
FAIL_PATTERN = 'Backup failed'
BACKUP_EXISTS_PATTERN = 'already contains a backup'
RESULTS_PREFIX = ("MSG:5004", "MSG:5037")
LOOKUP_TIMEOUT = 60.0  # Timeout to wait for list of drives


class MakeMKVThread(QtCore.QThread):
    """
    Run makemkvcron and log output

    Run the makemkvcron CLI and pipe all stdout/stderr data to python log

    """

    # Path of the output file/directory; is dev device if disc scan failed
    FAILURE = QtCore.pyqtSignal(object)
    SUCCESS = QtCore.pyqtSignal(object)
    CANCEL = QtCore.pyqtSignal()
    # First is title type, second is title text
    PROGRESS_TITLE = QtCore.pyqtSignal(str, str)
    # First is title progress, second is overall progress, third is maximum
    # value for progress values
    PROGRESS_VALUE = QtCore.pyqtSignal(int, int, int)

    def __init__(
        self,
        command: str,
        title: str | None = None,
        output: Path | None = None,
        **opts,
    ):
        """
        iso: str | None = None,
        file: str | None = None,
        disc: str | None = None,
        dev: str | None = None,
        messages: str | None = None,
        progress: str | None = None,
        debug: str | bool | None = None,
        cache: int | None = None,
        minlength: int | None = None
        noscan: bool = False,
        robot: bool = False,
        decrypt: bool = False,
        directio: bool | None = None,

        """

        super().__init__()
        self.log = logging.getLogger(__name__)
        self.CANCEL.connect(self.cancel)

        self._dev = None
        self._failure = False
        self._success = False
        self._backup_exists = False
        self._cancelled = Event()

        self.command = command
        self.source = self._parse_source(opts)
        self.title = title
        self.output = output
        self.opts = opts
        self.proc = None

    def _parse_source(self, opts):
        """
        Parse source and check is valid for command

        For the 'backup' command, the source must be 'disc' or 'dev'. The disc
        id for a dev device is looked up when the command is run, as is slow.

        """

        source = None
        for key in SOURCES:
            if key not in opts:
                continue

            if source is not None:
                self.log.warning(
                    "Multiple sources defined; assuming '%s:%s'",
                    *source,
                )
                _ = opts.pop(key)
                continue

            source = [key, opts.pop(key)]

        if source is None:
            self.log.error("No source defined!")
            self.command = None
            return source

        # Set dev device path here; folling clauses may return
        if source[0] == 'dev':
            self._dev = source[1]

        # If command is NOT backup or can backup from type, then return source
        if self.command != 'backup' or source[0] in ('disc', 'dev'):
            return source

        # If made here, then don't know what to do!
        self.log.critical(
            "%s -  Cannot backup from '%s' device",
            source[1],
            source[0],
        )
        self.command = None
        return None

    def _find_disc(self) -> bool:
        """
        Change source from dev device to disc id, as is required for backup

        Returns:
            bool: True if source can be used, False if drive was not found or
                was cancelled

        """

        if self.command != 'backup' or self.source[0] != 'dev':
            return True

        lookup = self._dev_to_disc()
        dev = str(self.source[1])  # Keys are text from makemkvcon output
        if self._cancelled.is_set():
            self.log.info("%s - Cancelled while looking for drive", dev)
            return False

        if dev not in lookup:
            self.log.critical(
                "%s - Failed to find dev in disc list from makemkvcon",
                dev,
            )
            return False

        self.source = ['disc', lookup[dev]]
        return True

    def _dev_to_disc(self) -> dict[str, str]:
        """
        Get dict of dev devices to MakeMKV disc ids

        """

        self._start([MAKEMKVCON, '--robot', '--noscan', 'info', 'disc'])
        try:
            info, _ = self.proc.communicate(timeout=LOOKUP_TIMEOUT)
        except TimeoutExpired:
            self.proc.kill()
            info, _ = self.proc.communicate()
        self.proc = None  # Rip has not started

        output = {}
        for line in info.splitlines():
            if not line.startswith(DEVICE_MSG):
                continue
            vals = line.removeprefix(DEVICE_MSG).split(',')
            dev = vals[-1].strip('"')
            if dev != '':
                output[dev] = vals[0]

        return output

    def _start(self, cmd: list[str]) -> None:
        """
        Start a program so that it can be stopped by cancel()

        Arguments:
            cmd (list): Program to run and its arguments

        """

        self.proc = Popen(
            cmd,
            universal_newlines=True,
            stdout=PIPE,
            stderr=STDOUT,
        )
        # Process did not exist yet if cancelled while it was being started
        if self._cancelled.is_set():
            self.proc.kill()

    def _check_type(self, source):
        if self.source is None:
            return False
        return self.source[0] == source

    @property
    def isiso(self):
        return self._check_type('iso')

    @property
    def isfile(self):
        return self._check_type('file')

    @property
    def isdisc(self):
        return self._check_type('disc')

    @property
    def isdev(self):
        return self._check_type('dev')

    @property
    def success(self) -> bool:
        return self._success

    @property
    def failure(self) -> bool:
        return self._failure

    @property
    def dev(self):
        return self._dev

    @dev.setter
    def dev(self, val):
        self._dev = val

    @property
    def returncode(self):
        """Get returncode from processs"""

        if self.proc:
            return self.proc.returncode
        return None

    def makemkvcon(self):
        """
        Run the makemkvcon command

        """

        if self.command is None:
            return

        if self.source is None:
            self.log.error("No source defined!")
            return

        if not self._find_disc():
            return

        opts = []
        for key, val in self.opts.items():
            if key in SWITCHES:
                if val is True:
                    opts.append(f"--{key}")
            else:
                if isinstance(val, bool):
                    val = str(val).lower()
                opts.append(f"--{key}={val}")

        cmd = [
            MAKEMKVCON,
            *opts,
            self.command,
            "{}:{}".format(*self.source),
        ]
        if self.title is not None:
            cmd.append(self.title)
        if self.output is not None:
            cmd.append(str(self.output))

        self.log.debug(
            "%s - Running command : %s",
            self.source[1],
            ' '.join(cmd),
        )

        self._start(cmd)

    def run(self):
        """Method to run in thread"""

        pass

    def read_output(self) -> None:
        """
        Parse all output from the process and wait for it to finish

        Lines that can't be parsed are skipped, as the last line may be cut
        short if the process is stopped while writing.

        """

        if self.proc is None:
            return

        with self.proc:  # Closes the pipe and waits for process to finish
            for line in self.proc.stdout:
                line = line.rstrip()
                try:
                    if line.startswith(PROGRESS_MSG):
                        self.parse_progress(line)
                    else:
                        self.parse_line(line)
                except ValueError as err:
                    self.log.warning(
                        "%s - Failed to parse line '%s': %s",
                        self.source[1],
                        line,
                        err,
                    )

    def parse_progress(self, line: str) -> None:
        """
        Parse progress message and emit signal to update progress

        Arguments:
            line (str): Progress message from makemkvcon

        """

        mtype, vals = line.split(':', 1)
        if mtype == 'PRGV':
            current, total, maximum = map(int, vals.split(','))
            self.PROGRESS_VALUE.emit(current, total, maximum)
            return

        _, _, text = vals.split(',', 2)
        self.PROGRESS_TITLE.emit(mtype, text.strip('"'))

    def parse_line(self, line: str) -> None:
        """
        Parse any line that is not a progress message

        Arguments:
            line (str): Line of output from makemkvcon

        """

        self.check_result(line)

    def check_result(self, line: str) -> str:

        # If already determined success/failure, return line
        if self._success or self._failure:
            return line

        # If not a result-of-rip message, return line
        if COMPLETE_PATTERN in line:
            self._success = True
            self.log.error("%s - Rip success", self.source[1])
        elif FAIL_PATTERN in line:
            self._failure = True
            self.log.error("%s - Rip failed", self.source[1])
        elif BACKUP_EXISTS_PATTERN in line:
            self._backup_exists = True
            self.log.warning("%s - Rip failed; backup exists", self.source[1])

        return line

    @QtCore.pyqtSlot()
    def cancel(self):
        """Kill the MakeMKV Process"""
        # Must be set before checking for process; see _start()
        self._cancelled.set()
        if self.source is None:  # Never started, so nothing to kill
            return

        self.log.info('%s - Cancel request', self.source[1])
        proc = self.proc  # Thread clears this after looking for the drive
        if proc:
            self.log.info('%s - Killing process', self.source[1])
            proc.kill()


class MakeMKVRip(MakeMKVThread):

    # Path of the output file/directory
    FINISHED = QtCore.pyqtSignal(object)
    EJECT_DISC = QtCore.pyqtSignal()

    def __init__(self, command: str, **kwargs):
        kwargs = {
            **DEFAULT_KWARGS,
            **kwargs,
        }

        super().__init__(command, **kwargs)

        self._result = None

    @property
    def result(self):
        return self._result

    def connect_progress(self, progress, source: Path) -> None:
        """
        Send progress of this thread to the main progress widget

        Arguments:
            progress: Main progress widget
            source (Path): The disc or backup that the progress is for

        """

        self.PROGRESS_TITLE.connect(
            partial(progress.MKV_PROGRESS_TITLE.emit, source)
        )
        self.PROGRESS_VALUE.connect(
            partial(progress.MKV_PROGRESS_VALUE.emit, source)
        )

    def parse_line(self, line: str) -> None:
        """Log line and check it for the result of the rip"""

        self.log.debug("%s - %s", self.source[1], line)
        super().parse_line(line)


class MakeMKVInfo(MakeMKVThread):
    """
    Class to parse makemkvcon output

    Parses the robot output of MakeMKV to determine what titles/tracks
    have what information

    """

    SIGNAL = QtCore.pyqtSignal(str)

    def __init__(
        self,
        dev: Path,
        discid: str,
        dbdir: Path | None = None,
        **kwargs,
    ):
        kwargs = {
            **DEFAULT_KWARGS,
            **kwargs,
            'dev': dev,
        }

        super().__init__(
            "info",
            **kwargs,
        )

        self.dev = dev
        self.discid = discid

        self.discInfo = {}
        self.titles = {}

    def run(self):
        """
        Run as separate thread

        This thread will start the makemkvcon process
        and iterate over the output from the command
        line by line, parsing each line.

        Messages and progress are sent using signals so
        that GUI is updated as scanning disc.
        Title/stream information is parsed and appended
        to a dictionary for later use.

        """

        try:
            self.makemkvcon()  # Start scanning disc
            self.read_output()
        except Exception as err:
            self.log.exception("%s - Failed to scan disc: %s", self.dev, err)
            self.FAILURE.emit(self.dev)

    def parse_line(self, line: str) -> None:
        """Parse lines from makemkvcon"""

        super().parse_line(line)

        infoType, *data = line.strip().split(':')
        data = ':'.join(data)

        if infoType == 'MSG':
            _, _, _, val, *_ = SPLIT.findall(data)
            self.SIGNAL.emit(val.strip('"'))
        elif infoType == 'CINFO':
            cid, _, val = SPLIT.findall(data)
            if cid in AP:
                self.discInfo[AP[cid]] = val.strip('"')
        elif infoType == 'TINFO':
            title, tid, _, val = SPLIT.findall(data)
            if title not in self.titles:
                self.titles[title] = {'streams': {}}
            if tid in AP:
                self.titles[title][AP[tid]] = val.strip('"')
        elif infoType == 'SINFO':
            title, stream, sid, _, val = SPLIT.findall(data)
            # If title not in the titles object, then add emtpy dict
            if title not in self.titles:
                self.titles[title] = {}
            # If 'streams' not in title object, then add empty dict
            if 'streams' not in self.titles[title]:
                self.titles[title]['streams'] = {}

            # Get the 'streams' object for given title
            tt = self.titles[title]['streams']
            if stream not in tt:
                tt[stream] = {}
            if sid in AP:
                tt[stream][AP[sid]] = val.strip('"')
