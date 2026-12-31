"""
Tests for disc hashes

The expected hashes are from the code before it was changed to use pathlib. If
these change, then discs will no longer match their saved metadata.

"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from automakemkv.disc_hash import DiscHasher

DVD = {'VIDEO_TS.IFO': 10, 'VTS_01_0.BUP': 30, 'VTS_01_1.VOB': 200}
BLURAY = {'00000.m2ts': 50, '00001.m2ts': 100, 'notes.txt': 7}


class TestDiscHash(unittest.TestCase):

    def setUp(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)

    def hasher(self, subdir: str, sizes: dict[str, int]) -> DiscHasher:
        """
        Create fake disc and hasher for it

        Arguments:
            subdir (str): Directory, on the disc, to create files in
            sizes (dict): Name and size of each file to create

        Returns:
            DiscHasher: Hasher for the fake disc

        """

        path = self.root / subdir
        path.mkdir(parents=True)
        for name, size in sizes.items():
            (path / name).write_bytes(b'x' * size)
        return DiscHasher(self.root)

    def test_dvd(self) -> None:
        hasher = self.hasher('VIDEO_TS', DVD)
        self.assertEqual(
            hasher.get_hash(),
            '649C7D0919998DC296F6669054517CB3',
        )
        self.assertFalse(hasher.is_bluray)

    def test_different_dvd(self) -> None:
        hasher = self.hasher('VIDEO_TS', {**DVD, 'VIDEO_TS.IFO': 11})
        self.assertEqual(
            hasher.get_hash(),
            '38690201983264B41D3DD18AA1D75BD0',
        )

    def test_bluray(self) -> None:
        """Only the stream files are used in the hash"""

        hasher = self.hasher('BDMV/STREAM', BLURAY)
        self.assertEqual(
            hasher.get_hash(),
            '6BBD906900C676AC2CB299EB8FF129D7',
        )
        self.assertTrue(hasher.is_bluray)

    def test_not_video_disc(self) -> None:
        self.assertIsNone(DiscHasher(self.root).get_hash())

    def test_unreadable_disc(self) -> None:
        """Disc is pulled out as its files are listed"""

        hasher = self.hasher('VIDEO_TS', DVD)
        results = []
        hasher.FINISHED.connect(lambda *args: results.append(args))
        with (
            mock.patch.object(Path, 'iterdir', side_effect=OSError('Gone')),
            self.assertLogs('automakemkv', 'ERROR'),
        ):
            hasher.run()
        self.assertEqual(results, [('', False)])

    def test_no_mount_point(self) -> None:
        self.assertIsNone(DiscHasher(None).get_hash())
