"""
Compute disc hash based on contents

"""

import logging
import sys
import hashlib
from pathlib import Path
from threading import Event

from PyQt5 import QtCore

from . import HOMEDIR
ATTEMPTS = 30


class DiscHasher(QtCore.QThread):

    FINISHED = QtCore.pyqtSignal(str, bool)

    def __init__(self, root: Path | None):
        super().__init__()

        self.log = logging.getLogger(__name__)
        self.root = root
        self.is_bluray = False
        self._cancelled = Event()

    def cancel(self) -> None:
        """Stop trying to read the disc"""

        self._cancelled.set()

    def run(self):
        disc_hash = None
        try:
            disc_hash = self.get_hash()
        except Exception as err:  # Disc is unreadable or was removed
            self.log.exception("%s - Failed to hash disc: %s", self.root, err)

        if disc_hash is None:
            disc_hash = ''
        self.FINISHED.emit(disc_hash, self.is_bluray)

    def get_hash(self) -> str | None:

        if self.root is None:
            self.log.error("No mount point input!")
            return

        bluray_dir = self.root / 'BDMV' / 'STREAM'
        dvd_dir = self.root / 'VIDEO_TS'

        if bluray_dir.is_dir():
            self.log.debug('%s - is bluray', self.root)
            self.is_bluray = True
            path = bluray_dir
            ext = '.m2ts'
        elif dvd_dir.is_dir():
            self.log.debug('%s - is dvd', self.root)
            path = dvd_dir
            ext = ''
        else:
            self.log.error("%s - Could not determine bluray or dvd", self.root)
            return

        paths = [
            path
            for path in path.iterdir()
            if path.name.endswith(ext)
        ]

        sizes = None
        attempts = ATTEMPTS
        while attempts > 0 and not self._cancelled.is_set():
            attempts -= 1
            try:
                sizes = get_file_sizes(paths)
            except Exception as err:
                self.log.debug(
                    "%s - Failed to get file sizes; %d attempts remain: %s",
                    self.root,
                    attempts,
                    err,
                )
                self._cancelled.wait(2.0)
            else:
                break

        if sizes is None:
            self.log.error(
                "%s - Failed to get file sizes for hash compute!",
                self.root,
            )
            return

        content_hash = hashlib.md5()
        for item in sizes:
            content_hash.update(item)

        try:
            return content_hash.hexdigest().upper()
        except Exception as err:
            self.log.exception(
                '%s - Failed to create disc hash for "%s": %s',
                self.root,
                path,
                err,
            )


def get_file_sizes(paths: list[Path]) -> list:
    """
    Get size of files

    Need size of all files to compute hash for disc. Done in this function
    so that call can be wrapped in try/except with retries and waits between
    trys

    Paths are sorted as strings because Path sorting ignores case on Windows,
    which could change the order of the files and, therefore, the hash.

    """

    output = []
    for path in sorted(paths, key=str):
        finfo = path.stat()
        output.append(
            finfo.st_size.to_bytes(8, byteorder=sys.byteorder, signed=True)
        )
    return output


if __name__ == "__main__":

    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        'src',
        type=Path,
        help='Disc source to scan/hash',
    )

    parser.add_argument(
        'out',
        type=str,
        help='Output file base name',
    )

    parser.add_argument(
        '--outdir',
        type=Path,
        help='Output directory',
        default=HOMEDIR,
    )

    args = parser.parse_args()

    base = f"{args.out}_{sys.platform}"
    hash_file = args.outdir / f"{base}.txt"
    pick_file = args.outdir / f"{base}.pik"

    inst = DiscHasher(args.src)
    hash_str = inst.get_hash()
    print(hash_str)
    with hash_file.open(mode='w') as oid:
        oid.write(hash_str)
    # with open(pick_file, mode='wb') as oid:
    #     pickle.dump(info, oid)
