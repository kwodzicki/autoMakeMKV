import logging
import os
import sys
import time
from pathlib import Path
from threading import Event

from PyQt5 import QtCore

from . import UUID_ROOT, LABEL_ROOT, HOMEDIR

TIMEOUT = 60.0  # Timeout to wait for disc to mount


def get_discid(discDev: Path, root: Path = UUID_ROOT, **kwargs) -> str | None:
    """
    Find disc UUID

    Argumnets:
        discDev (Path): Full /dev path of disc

    Keyword arguments:
        root (Path): Root path the /dev/disc-by-uuid to determine the UUID of
            the discDvev
        kwargs: Others ignored

    Returns:
        str | None

    """

    if not sys.platform.startswith('linux'):
        return

    for path in root.iterdir():
        if path.resolve() == discDev:
            return path.name

    return


class DevToMount(QtCore.QThread):

    # Path of the mount point, or None if not found
    FINISHED = QtCore.pyqtSignal(object)

    def __init__(
        self,
        dev: Path,
        root: Path = LABEL_ROOT,
        **kwargs,
    ):
        super().__init__()

        self.log = logging.getLogger(__name__)
        self.dev = dev
        self.root = root
        self.uname = os.getlogin()
        self._cancelled = Event()

    def run(self):
        self.FINISHED.emit(self.get_mount())

    def cancel(self) -> None:
        """Stop looking for the mount point"""

        self._cancelled.set()

    def get_mount(self) -> Path | None:

        if sys.platform.startswith('win'):
            return self.dev

        t1 = time.monotonic() + TIMEOUT
        self.log.debug(
            "%s - Looking for mount point in: %s",
            self.dev,
            self.root,
        )

        # While we have not timed out
        while time.monotonic() < t1 and not self._cancelled.is_set():
            path = self.iter_items()
            if path is not None:
                self.log.debug("%s - Found path: %s", self.dev, path)
                return path

            self._cancelled.wait(3.0)

        self.log.debug("%s - Failed to find mount point", self.dev)
        return None

    def iter_items(self) -> Path | None:

        # Iterate over all items in the root dir
        try:
            paths = list(self.root.iterdir())
        except Exception:
            return None

        for path in paths:
            # Get the real path of the item
            try:
                item = path.name
                path = path.resolve()
            except Exception:
                continue
            if path != self.dev:
                continue

            # We try 2 different item values; original and escaped
            for i in range(2):
                if i == 1:  # If second loop, then escape the string
                    item = item.encode().decode('unicode_escape')
                # Build full path to what should be mount path
                path = Path('/media') / self.uname / item
                try:
                    _ = list(path.iterdir())
                except Exception:
                    pass
                else:
                    return path

        return None


def get_size(path: Path) -> int:
    """
    Get size of a file, or of all files in a directory

    Arguments:
        path (Path): File or directory to get size of

    Returns:
        int: Size in bytes

    """

    if path.is_file():
        return path.stat().st_size
    return sum(
        item.stat().st_size for item in path.rglob('*') if item.is_file()
    )


def load_makemkv_settings() -> dict:
    """
    Load MakeMKV settings file

    """

    settings = {}
    file = HOMEDIR / '.MakeMKV' / 'settings.conf'
    if not file.is_file():
        return settings

    with file.open(mode='r') as iid:
        for line in iid.readlines():
            try:
                key, val = line.strip().split('=')
            except Exception:
                continue
            settings[key.strip()] = val.strip().strip('"')

    return settings
