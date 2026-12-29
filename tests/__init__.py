"""
Tests for automakemkv

Run from the top-level directory of the repository using:

    python -m unittest

The tests need no display, disc, or drive. Before automakemkv is imported, the
home directory is changed to a temporary directory and fake versions of the
makemkvcon and mkvmerge programs are placed first on the PATH. So, the tests
never touch real settings, logs, metadata, or discs.

"""

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

PROGRAMS = ('makemkvcon', 'mkvmerge')


def _isolate() -> Path:
    """
    Isolate tests from the user's files, programs, and display

    Returns:
        Path: Temporary directory used as the home directory

    """

    if 'automakemkv' in sys.modules:
        raise RuntimeError('automakemkv imported before tests were isolated')

    home = Path(tempfile.mkdtemp(prefix='automakemkv_tests_')).resolve()
    atexit.register(shutil.rmtree, home, ignore_errors=True)

    # Use the current interpreter so that starting the programs is quick
    source = Path(__file__).with_name('fake_programs.py').read_text()
    bindir = home / 'bin'
    bindir.mkdir()
    for name in PROGRAMS:
        program = bindir / name
        program.write_text(f"#!{sys.executable} -IB\n{source}")
        program.chmod(0o755)

    os.environ['HOME'] = str(home)
    os.environ['PATH'] = os.pathsep.join([str(bindir), os.environ['PATH']])
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    return home


HOME = _isolate()

# Errors are expected in some tests, so do not log them to the terminal. Must
# be imported after the tests are isolated.
from automakemkv import LOG, STREAM  # noqa: E402

LOG.removeHandler(STREAM)
