import logging
from logging.handlers import RotatingFileHandler

import os
import sys
import shutil
from pathlib import Path
from importlib.metadata import metadata as pkg_metadata

from . import settings

LINESEP = os.linesep

UUID_ROOT = Path("/dev/disk/by-uuid")
LABEL_ROOT = Path("/dev/disk/by-label")

NAME = 'autoMakeMKV'

PKG_DIR = Path(__file__).resolve().parent
RESOURCES = PKG_DIR / 'resources'

HOMEDIR = Path('~').expanduser()
OUTDIR = HOMEDIR / 'Videos'
DBDIR = HOMEDIR / f".{__name__}DB"

TRAY_ICON = RESOURCES / "tray_icon.png"
if sys.platform.startswith('linux'):
    APPDIR = HOMEDIR / 'Library' / 'Application Support' / __name__
    MAKEMKVCON = shutil.which('makemkvcon')
    MKVMERGE = shutil.which('mkvmerge')
    APP_ICON = RESOURCES / "app_icon_linux.png"
elif sys.platform.startswith('win'):
    APPDIR = HOMEDIR / 'AppData' / 'Local' / __name__
    SEARCH_DIRS = [
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", r"C:\Users\%USERNAME%\AppData\Local"),
        os.environ.get("ProgramData", r"C:\ProgramData"),
    ]

    makemkv_search_paths = []
    mkvmerge_search_paths = []
    for root in SEARCH_DIRS:
        root = Path(root)
        makemkv_search_paths.append(str(root / 'MakeMKV'))
        mkvmerge_search_paths.append(str(root / 'MKVToolNix'))

    makemkv_search_paths = os.pathsep.join(makemkv_search_paths)
    mkvmerge_search_paths = os.pathsep.join(mkvmerge_search_paths)

    MAKEMKVCON = shutil.which('makemkvcon64', path=makemkv_search_paths)
    MKVMERGE = shutil.which('mkvmerge', path=mkvmerge_search_paths)
    APP_ICON = RESOURCES / "app_icon_windows.png"
else:
    raise Exception(
        f"System platform '{sys.platform}' not currently supported"
    )

LOGDIR = APPDIR / 'logs'

APPDIR.mkdir(parents=True, exist_ok=True)
LOGDIR.mkdir(parents=True, exist_ok=True)

TEST_DATA_FILE = APPDIR / 'testing.txt'
SETTINGS_FILE = APPDIR / 'settings.json'

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.DEBUG)

STREAM = logging.StreamHandler()
STREAM.setLevel(logging.WARNING)
STREAM.setFormatter(
    logging.Formatter(
        '%(asctime)s [%(levelname).4s] (%(thread)d) %(message)s'
    )
)

ROTFILE = RotatingFileHandler(
    LOGDIR / f"{__name__}.log",
    maxBytes=500*2**10,
    backupCount=5,
)
ROTFILE.setLevel(logging.INFO)
ROTFILE.setFormatter(
    logging.Formatter(
        '%(asctime)s [%(levelname).4s] (%(thread)d) '
        '{%(name)s.%(funcName)s} %(message)s'
    )
)

LOG.addHandler(STREAM)
LOG.addHandler(ROTFILE)

# Package-wide user settings object
SETTINGS = settings.Settings(SETTINGS_FILE, OUTDIR, DBDIR, NAME)

meta = pkg_metadata(__name__)
__version__ = meta.json['version']
__url__ = meta.json['project_url'][0].split(',')[1].strip()

del meta
