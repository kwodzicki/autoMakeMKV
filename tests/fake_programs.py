"""
Fake versions of the external programs used to rip discs

This file is copied to a program named makemkvcon and mkvmerge by the tests
package. The name of the program determines what is run.

The FAKE_DISC_DIR environment variable is the path to a directory used to
communicate with the tests. All calls are logged to calls.log and the behavior
of the programs is changed by creating (empty) files with the following names:

    - dvd : Backups are a single file, not a directory
    - no_drive : makemkvcon does not find any drives
    - fail_backup : Disc backup fails
    - hold_drives : Listing the drives does not finish until file is removed
    - hold_makemkvcon : Rips and backups do not finish until file is removed
    - hold_scan : Disc scans do not finish until file is removed
    - hold_mkvmerge : Extractions do not finish until file is removed
    - many_lines : makemkvcon writes more progress than fits in a pipe
    - partial_line : makemkvcon writes lines that are cut short, as happens
        when it is stopped while writing

"""

import os
import signal
import sys
import time
from pathlib import Path

STATE = Path(os.environ['FAKE_DISC_DIR'])
NTITLES = 3


def flag(name: str) -> bool:
    """Check if a flag file exists"""

    return (STATE / name).exists()


def message(text: str) -> None:
    """Write robot message to stdout"""

    print(text, flush=True)


def progress(hold: str) -> None:
    """
    Write robot progress, then wait for hold to be removed

    Arguments:
        hold (str): Name of the flag that stops the program from finishing

    """

    stream = sys.stdout if '--progress=-same' in sys.argv else sys.stderr
    print('PRGC:1,0,"Saving"', file=stream)
    print('PRGT:1,0,"All, titles"', file=stream)
    if flag('partial_line'):
        print('PRGV:32768,32', file=stream)
        print('PRGC:1', file=stream)
        message('TINFO:0,16')
    for value in range(0, 65536, 8 if flag('many_lines') else 32768):
        print(f'PRGV:{value},{value},65536', file=stream)
    print('PRGV:65536,65536,65536', file=stream, flush=True)
    while flag(hold):
        time.sleep(0.02)


def makemkvcon(args: list[str]) -> int:
    """
    Fake of the makemkvcon commands used by automakemkv

    Files that are created contain the number of the title they are for, so
    that the tests can check that titles end up in the correct files.

    """

    command, source, *args = [arg for arg in args if not arg.startswith('--')]
    if command == 'info' and source == 'disc':
        while flag('hold_drives'):
            time.sleep(0.02)
        if not flag('no_drive'):
            for i in range(2):
                message(f'DRV:{i},2,999,1,"BD","DISC","/dev/fakesr{i}"')
        return 0

    if command == 'info':
        progress('hold_scan')
        message('CINFO:2,0,"FAKE_DISC"')
        for i in range(NTITLES):
            message(f'TINFO:{i},16,0,"{i:05d}.mpls"')
            message(f'TINFO:{i},30,0,"Title {i}"')
            message(f'SINFO:{i},0,1,0,"Video"')
        return 0

    if command == 'mkv':
        title, outdir = args
        output = Path(outdir, f'title_t{title}.mkv')
        output.write_text('partial')
        progress('hold_makemkvcon')
        output.write_text(f'title {title}')
    elif command == 'backup':
        output = Path(args[0])
        if flag('dvd'):
            output.write_text('backup')
        else:
            playlists = output / 'BDMV' / 'PLAYLIST'
            playlists.mkdir(parents=True)
            for i in range(NTITLES):
                (playlists / f'{i:05d}.mpls').write_text(f'title {i}')
        progress('hold_makemkvcon')
        if flag('fail_backup'):
            message('MSG:5080,0,1,"Backup failed","%1"')
            return 1

    message('MSG:5036,0,1,"Copy Complete","%1"')
    return 0


def mkvmerge(args: list[str]) -> int:
    """Fake of mkvmerge; copies the playlist to the output"""

    message('Progress: 50%')
    while flag('hold_mkvmerge'):
        time.sleep(0.02)
    output = Path(args[args.index('-o') + 1])
    output.write_text(Path(args[-1]).read_text())
    message('Progress: 100%')
    return 0


if __name__ == '__main__':
    # End at once on Ctrl-C, as the real programs do
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    program = Path(sys.argv[0]).name
    with open(STATE / 'calls.log', mode='a') as oid:
        oid.write(' '.join([program, *sys.argv[1:]]) + '\n')
    sys.exit(globals()[program](sys.argv[1:]))
