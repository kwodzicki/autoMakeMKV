"""
Utilities for running MakeMKV

"""

import logging
import re
import pathlib

from configparser import ConfigParser
from threading import Event
from subprocess import (
    check_output,
    Popen,
    PIPE,
    DEVNULL,
    STDOUT,
    TimeoutExpired,
    CalledProcessError,
)

import requests
from bs4 import BeautifulSoup as BS
from PyQt5 import QtCore

from . import MAKEMKV_DIR, MAKEMKVCON
from .mkv_lookup import AP

BETA_URL = 'https://forum.makemkv.com/forum/viewtopic.php?t=1053'
KEY_CHECKS = ("temporary key", "activation key")
DEVICE_MSG = 'DRV:'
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
    'progress': '-stderr',
}

SWITCHES = ('noscan', 'robot', 'decrypt')
SOURCES = ('iso', 'file', 'disc', 'dev')
COMMANDS = ('info', 'mkv', 'backup', 'f', 'reg')
COMPLETE_PATTERN = 'Copy Complete'
FAIL_PATTERN = 'Backup failed'
BACKUP_EXISTS_PATTERN = 'already contains a backup'
RESULTS_PREFIX = ("MSG:5004", "MSG:5037")


class MakeMKVThread(QtCore.QThread):
    """
    Run makemkvcron and log output

    Run the makemkvcron CLI and pipe all stdout/stderr data to python log

    """

    # Send the dev device that failed and the info about disc
    FAILURE = QtCore.pyqtSignal(str)
    SUCCESS = QtCore.pyqtSignal(str)
    CANCEL = QtCore.pyqtSignal()

    def __init__(
        self,
        command: str,
        title: str | None = None,
        output: str | None = None,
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

        self.started = Event()
        self.command = command
        self.source = self._parse_source(opts)
        self.title = title
        self.output = output
        self.opts = opts
        self.proc = None

    def _parse_source(self, opts):
        """
        Parse source and check is valid for command

        For the 'backup' command, the source must be 'disc'. So, we check
        here that were are using the disc id. If not, we can get the disc id
        from a dev device. Otherwise, have to throw and error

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

        # If command is NOT backup or the type IS disc, then return source
        if self.command != 'backup' or source[0] == 'disc':
            return source

        # If made here and is NOT dev, then don't know what to do!
        if source[0] != 'dev':
            self.log.critical(
                "%s -  Cannot backup from '%s' device",
                source[1],
                source[0],
            )
            self.command = None
            return None

        # If here, try to look up disc number from dev
        lookup = _dev_to_disc()
        dev = source[1]
        if dev not in lookup:
            self.log.critical(
                "%s - Failed to find dev in disc list from makemkvcon",
                dev,
            )
            self.command = None
            return None

        return ['disc', lookup[dev]]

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

    @property
    def stdout(self):
        if self.proc is None:
            return None

        return self.proc.stdout

    @property
    def stderr(self):
        if self.proc is None:
            return None

        return self.proc.stderr

    def makemkvcon(self):
        """
        Run the makemkvcon command

        """

        if self.command is None:
            return

        if self.source is None:
            self.log.error("No source defined!")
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
            cmd.append(self.output)

        self.log.debug(
            "%s - Running command : %s",
            self.source[1],
            ' '.join(cmd),
        )

        self.proc = Popen(
            cmd,
            universal_newlines=True,
            stdout=PIPE,
            stderr=PIPE,
        )
        self.started.set()

    def run(self):
        """Method to run in thread"""

        pass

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
        self.log.info('%s - Cancel request', self.source[1])
        if self.proc:
            self.log.info('%s - Killing process', self.source[1])
            self.proc.kill()


class MakeMKVRip(MakeMKVThread):

    FINISHED = QtCore.pyqtSignal(str)
    EJECT_DISC = QtCore.pyqtSignal()

    def __init__(self, command: str, pipe: str | None = None, **kwargs):
        kwargs = {
            **DEFAULT_KWARGS,
            **kwargs,
        }

        super().__init__(command, **kwargs)

        self._result = None

        self.pipe = pipe or 'stderr'

    @property
    def result(self):
        return self._result

    def monitor_proc(self):

        if self.proc is None:
            return

        for line in iter(self.stdout.readline, ''):
            self.log.debug(
                "%s - %s",
                self.source[1],
                line.rstrip(),
            )
            self.check_result(line)
        self.proc.wait()
        self.proc.communicate()


class MakeMKVInfo(MakeMKVThread):
    """
    Class to parse makemkvcon output

    Parses the robot output of MakeMKV to determine what titles/tracks
    have what information

    """

    SIGNAL = QtCore.pyqtSignal(str)

    def __init__(
        self,
        dev: str,
        discid: str,
        dbdir: str | None = None,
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

        Message lines are put on a Queue() object so
        that GUI is updated as scanning disc.
        Title/stream information is parsed and appended
        to a dictionary for later use.

        """

        # Start scanning disc
        self.makemkvcon()

        self.log.debug("%s - Streaming data from stdout", self.dev)
        for line in iter(self.stdout.readline, ''):
            self.parse_line(line)
            self.check_result(line)

        self.proc.wait()
        self.proc.communicate()

    def parse_line(self, line: str) -> None:
        """Parse lines from makemkvcon"""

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


def _dev_to_disc(timeout: float | int = 60.0) -> dict:
    """
    Get dict of dev devices to MakeMKV disc ids

    """

    log = logging.getLogger(__name__)

    output = {}
    try:
        info = check_output(
            [MAKEMKVCON, '--robot', '--noscan', 'info', 'disc'],
            timeout=timeout,
        )
    except TimeoutExpired as err:
        info = err.output
    except CalledProcessError as err:
        info = err.output
    except Exception as err:
        log.error("Failed to get disc ids from MakeMKV: %s", err)
        return output

    for line in info.decode().splitlines():
        if not line.startswith(DEVICE_MSG):
            continue
        info = line.strip(DEVICE_MSG).split(',')
        dev = info[-1].strip('"')
        if dev == '':
            continue
        output[dev] = info[0]

    return output


def registration_key_checker():
    """
    Check CLI works and grab beta key if it doesn't

    Meant to be run in a daily thread; checks to see that the key is valid
    and, if not, will try to pull and apply the latest beta key

    """

    log = logging.getLogger(__name__)

    if _check_reg_key():
        log.info("Valid key seems to be installed, check pass!")
        return True

    log.warning(
        "MakeMKV key is invalid or expired, attempting to grab new key"
    )

    res = False
    try:
        res = _reg_beta_key()
    except Exception as err:
        log.exception("Error while modifying key: %s", err)

    if not res:
        log.error("Failed to set new beta key!")
    return res


def _reg_beta_key():
    """
    Function to grab and apply new beta key

    This function attempts to:
        - Grab the page containing the beta key,
        - Parse the key text from the page
        - Apply it using CLI or through direct update to settings file

    """

    log = logging.getLogger(__name__)
    resp = requests.get(BETA_URL)

    if not resp.ok:
        raise ValueError("Response from beta key site NOT okay!")

    soup = BS(resp.text, 'html.parser')

    codes = soup.find_all('code')
    if len(codes) == 0:
        raise KeyError("Failed to find any <code> blocks in HTML")

    if len(codes) > 1:
        raise ValueError("Found more than one (1) <code> block in HTML")

    code = codes[0].text
    with Popen(
        [MAKEMKVCON, 'reg', code],
        stdout=PIPE,
        stderr=STDOUT,
        text=True,
    ) as proc:
        stdout, _ = proc.communicate()

    if "key not found or invalid" in stdout.lower():
        # We assume are on linux which has known issue; modify settings
        log.warning("Issues setting key through CLI; modifying settings.conf")
        if MAKEMKV_DIR is None:
            raise WindowsError(
                "We must be on windows; cannot edit registry directly!"
            )

        found = False
        key_val = f'app_Key = "{code}"'
        file = pathlib.Path(MAKEMKV_DIR, 'settings.conf')
        with file.open(mode='r', newline="") as fid:
            lines = fid.readlines()
        with file.open(mode='w', newline="") as fod:
            for line in lines:
                if line.startswith('app_Key'):
                    found = True
                    content = line.rstrip()
                    ending = line[len(content):]
                    line = f'{key_val}{ending}'
                fod.write(line)
            if not found:
                fod.write(key_val)

    return _check_reg_key()


def _check_reg_key():
    """
    Check if valid key is set

    Run the CLI and check if any of the 'expired' or 'invalid' flags appear
    """

    with Popen(
        [MAKEMKVCON, 'info', '--robot'],
        stdout=PIPE,
        stderr=STDOUT,
        text=True,
    ) as proc:
        stdout, _ = proc.communicate()

    if any(check in stdout for check in KEY_CHECKS):
        return False

    return True
