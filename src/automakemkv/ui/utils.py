import logging
import sys
import re
import json
from pathlib import Path

if sys.platform.startswith('win'):
    import wmi
    import pythoncom

from .. import DBDIR

EXT = '.json'

TRACKSIZE_AP = 11  # Number used for track size in TINFO from MakeMKV
TRACKSIZE_REG = re.compile(
    rf"TINFO:(\d+),{TRACKSIZE_AP},\d+,\"(\d+)\"",
)


def load_metadata(
    dev: Path,
    discid: str | None = None,
    hashid: str | None = None,
    fpath: Path | None = None,
    dbdir: Path | None = None,
) -> dict | None:
    """
    Load data from given disc or file

    """

    log = logging.getLogger(__name__)
    dbdir = dbdir or DBDIR

    if fpath is None:
        fpath = db_migrate(dev, discid, hashid, dbdir)

    log.debug("%s - Path to database file : %s", dev, fpath)
    if fpath.is_file():
        with fpath.open(mode='r') as fid:
            return json.load(fid)


def db_migrate(
    dev: Path,
    discid: str | None,
    hashid: str,
    dbdir: Path | None,
) -> Path:

    log = logging.getLogger(__name__)
    if discid is None:
        log.debug("%s - No 'discid', using new hash", dev)
        return file_from_id(hashid, dbdir)

    old_path = file_from_id(discid, dbdir)
    new_path = file_from_id(hashid, dbdir)

    if not old_path.is_file():
        log.debug("%s - No old metadata to migrate, using new hash", dev)
        return new_path

    if new_path.is_file():
        log.debug("%s - New hash exists, using it", dev)
        return new_path

    log.debug("%s - Migrating data: %s --> %s", dev, old_path, new_path)

    # Read in old json file
    with open(old_path, mode='r') as iid:
        data = json.load(iid)

    # Insert new hash into json
    data['thediscdb'] = hashid

    # Write out data to new file
    with open(new_path, mode='w') as oid:
        json.dump(data, oid, indent=4)

    return new_path


def save_metadata(
    info: dict,
    hashid: str,
    fpath: Path | None = None,
    replace: bool = False,
    dbdir: Path | None = None,
) -> bool:
    """
    Save disc metadata to JSON file

    Arguments:
        info (dict) : Information from GUI about what tracks/titles to rip

    Keyword argumnets:
        hashid (str) : Unique disc ID

    """

    dbdir = dbdir or DBDIR

    if fpath is None:
        fpath = file_from_id(hashid, dbdir)

    if fpath.is_file() and not replace:
        return False

    info['hashID'] = hashid
    with open(fpath, 'w') as fid:
        json.dump(info, fid, indent=4)

    return True


def file_from_id(discid: str, dbdir: Path | None = None) -> Path:

    return (dbdir or DBDIR) / f"{discid}.json"


def get_vendor_model(path: Path) -> tuple[str, str]:

    vendor = model = ''
    if sys.platform.startswith('linux'):
        vendor, model = linux_vendor_model(path)
    elif sys.platform.startswith('win'):
        pythoncom.CoInitialize()
        try:
            vendor, model = windows_vendor_model(path)
        except Exception:
            pass
        finally:
            pythoncom.CoUninitialize()
    return vendor, model


def linux_vendor_model(path: Path) -> tuple[str, str]:
    """
    Get the vendor and model of drive

    """

    path = Path('/sys/class/block/') / path.name / 'device'

    vendor = path / 'vendor'
    if vendor.is_file():
        with vendor.open(mode='r') as iid:
            vendor = iid.read()
    else:
        vendor = ''

    model = path / 'model'
    if model.is_file():
        with model.open(mode='r') as iid:
            model = iid.read()
    else:
        model = ''

    return vendor.strip(), model.strip()


def windows_vendor_model(path: Path) -> tuple[str, str]:

    c = wmi.WMI()
    for cd in c.Win32_CDROMDrive():
        if cd.Drive != str(path):
            continue
        return cd.Name, ''

    return '', ''
