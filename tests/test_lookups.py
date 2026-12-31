"""
Tests for looking up discs, drives, and mount points

"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from automakemkv import makemkv, settings, utils

DRIVES = 'DRV:0,2,999,1,"BD","DISC","/dev/sr0"\n'


class LookupCase(unittest.TestCase):

    def setUp(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name).resolve()


@unittest.skipUnless(sys.platform.startswith('linux'), 'Only used on linux')
class TestDiscID(LookupCase):

    def setUp(self) -> None:
        super().setUp()
        self.dev = self.root / 'sr0'
        self.dev.touch()
        self.uuids = self.root / 'disk' / 'by-uuid'
        self.uuids.mkdir(parents=True)

    def test_relative_link(self) -> None:
        """Links in /dev/disk are relative to the directory they are in"""

        (self.uuids / 'DISC_ID').symlink_to('../../sr0')
        self.assertEqual(utils.get_discid(self.dev, self.uuids), 'DISC_ID')

    def test_not_found(self) -> None:
        self.assertIsNone(utils.get_discid(self.dev, self.uuids))


class TestRemotePath(LookupCase):

    def setUp(self) -> None:
        super().setUp()
        self.nas = self.root / 'nas'
        (self.nas / 'videos').mkdir(parents=True)
        (self.root / 'nas2').mkdir()
        self.mounts = self.root / 'mounts'
        self.mounts.write_text(
            f"/dev/sda1 {self.root} ext4 rw 0 0\n"
            f"server:/share {self.nas} nfs4 rw 0 0\n"
        )

    def is_remote(self, path: Path) -> bool:
        """Check if path is in a remote mount of the fake mounts file"""

        return settings.check_mounts_file(str(self.mounts), path)

    def test_in_mount(self) -> None:
        self.assertTrue(self.is_remote(self.nas))
        self.assertTrue(self.is_remote(self.nas / 'videos'))

    def test_contains_mount(self) -> None:
        """Directory that contains a remote mount is not remote"""

        self.assertFalse(self.is_remote(self.root))

    def test_similar_name(self) -> None:
        self.assertFalse(self.is_remote(self.root / 'nas2'))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Only on linux')
    def test_gvfs(self) -> None:
        gvfs = Path(f"/run/user/{os.getuid()}/gvfs")
        with mock.patch.object(
            settings,
            'check_mounts_file',
            return_value=False,
        ):
            self.assertTrue(settings.is_remote_path_linux(gvfs / 'share'))
            self.assertFalse(settings.is_remote_path_linux(self.root))


class TestDrive(unittest.TestCase):

    def setUp(self) -> None:
        patch = mock.patch.object(makemkv, 'Popen')
        self.popen = patch.start()
        self.popen.return_value.communicate.return_value = (DRIVES, None)
        self.addCleanup(patch.stop)

    def test_found(self) -> None:
        """Path of the drive must match text from makemkvcon"""

        thread = makemkv.MakeMKVThread('backup', dev=Path('/dev/sr0'))
        thread.makemkvcon()
        self.assertEqual(thread.source, ['disc', '0'])
        self.assertIn('disc:0', self.popen.call_args.args[0])

    def test_not_found(self) -> None:
        thread = makemkv.MakeMKVThread('backup', dev=Path('/dev/sr1'))
        with self.assertLogs('automakemkv', 'CRITICAL'):
            thread.makemkvcon()
        self.popen.assert_called_once()  # Only to list the drives
        self.assertIsNone(thread.proc)

    def test_timeout(self) -> None:
        """Use drives that were listed before running out of time"""

        self.popen.return_value.communicate.side_effect = [
            subprocess.TimeoutExpired('makemkvcon', 60),
            (f'{DRIVES}DRV:1', None),  # Cut short as was stopped
        ]
        thread = makemkv.MakeMKVThread('backup', dev=Path('/dev/sr0'))
        thread.makemkvcon()
        self.popen.return_value.kill.assert_called_once()
        self.assertEqual(thread.source, ['disc', '0'])

    def test_wrong_source(self) -> None:
        with self.assertLogs('automakemkv', 'CRITICAL'):
            thread = makemkv.MakeMKVThread('backup', iso=Path('image.iso'))
        self.assertIsNone(thread.source)
        thread.cancel()  # Must not raise error
