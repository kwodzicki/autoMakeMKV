"""
Tests for converting TheDiscDB to autoMakeMKV

"""

import contextlib
import gzip
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path, PureWindowsPath

from automakemkv import thediscdb_utils

DUMP = 'TINFO:0,2,0,"Amélie"\r\n'.encode()


class TestTheDiscDB(unittest.TestCase):

    def setUp(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.discdb = self.root / 'data-main'

    def add_disc(self, name: str, **changes: bytes | None) -> None:
        """
        Add disc to the fake database

        Arguments:
            name (str): Name of the disc; is also used for the hash

        Keyword arguments:
            **changes: New contents for the metadata, release, disc01, or dump
                file. If None, then the file is not created.

        """

        disc = {
            'ContentHash': name,
            'Format': 'Blu-ray',
            'Titles': [
                {
                    'Index': 0,
                    'SourceFile': '00001.mpls',
                    'Item': {'Type': 'MainMovie', 'Title': 'Amélie'},
                },
            ],
        }
        metadata = {'Title': 'Amélie', 'Year': 2001, 'Type': 'Movie'}
        contents = {
            'metadata': json.dumps(metadata, ensure_ascii=False).encode(),
            'release': b'{"Upc": "123"}',
            'disc01': json.dumps(disc, ensure_ascii=False).encode(),
            'dump': DUMP,
            **changes,
        }

        release = self.discdb / 'movie' / name / '2001-blu-ray'
        release.mkdir(parents=True)
        paths = {
            'metadata': release.parent / 'metadata.json',
            'release': release / 'release.json',
            'disc01': release / 'disc01.json',
            'dump': release / 'disc01.txt',
        }
        for key, path in paths.items():
            if contents[key] is not None:
                path.write_bytes(contents[key])

    def zip_discdb(self) -> Path:
        """Create zip file of the fake database"""

        path = self.root / 'data-main.zip'
        with zipfile.ZipFile(path, mode='w') as zipid:
            for item in sorted(self.discdb.rglob('*')):
                zipid.write(item, item.relative_to(self.root))
        return path

    def convert(self, src: Path) -> dict[str, dict | bytes]:
        """
        Convert fake database

        Arguments:
            src (Path): Directory or zip file to convert

        Returns:
            dict: Name and contents of each file created

        """

        outdir = Path(tempfile.mkdtemp(dir=self.root))
        with contextlib.redirect_stdout(io.StringIO()):
            thediscdb_utils.thediscdb_to_automakemkv(src, outdir)
        return {
            path.name: (
                json.loads(path.read_text())
                if path.suffix == '.json' else
                gzip.decompress(path.read_bytes())
            )
            for path in outdir.iterdir()
        }

    def convert_both(self) -> dict[str, dict | bytes]:
        """Convert from directory and zip file, which must be the same"""

        output = self.convert(self.discdb)
        self.assertEqual(output, self.convert(self.zip_discdb()))
        return output

    def test_convert(self) -> None:
        self.add_disc('GOOD')
        output = self.convert_both()
        self.assertEqual(set(output), {'GOOD.json', 'GOOD.info.gz'})
        self.assertEqual(output['GOOD.info.gz'], DUMP)
        self.assertEqual(output['GOOD.json']['title'], 'Amélie')
        self.assertEqual(output['GOOD.json']['upc'], '123')

    def test_unreadable_metadata(self) -> None:
        """Skip the disc, but still convert the others"""

        self.add_disc('BAD', metadata=b'{bad')
        self.add_disc('GOOD')
        self.add_disc('MISSING', metadata=None)
        with self.assertLogs('automakemkv', 'WARNING'):
            output = self.convert_both()
        self.assertEqual(set(output), {'GOOD.json', 'GOOD.info.gz'})

    def test_unreadable_release(self) -> None:
        """Keep the disc as the release only has the UPC"""

        self.add_disc('BAD', release=b'{bad')
        self.add_disc('MISSING', release=None)
        with self.assertLogs('automakemkv', 'WARNING'):
            output = self.convert_both()
        for name in ('BAD', 'MISSING'):
            self.assertEqual(output[f'{name}.json']['upc'], '')
            self.assertEqual(output[f'{name}.info.gz'], DUMP)

    def test_missing_dump(self) -> None:
        """Keep the disc, but do not create an empty dump file"""

        self.add_disc('MISSING', dump=None)
        with self.assertLogs('automakemkv', 'WARNING'):
            output = self.convert_both()
        self.assertEqual(set(output), {'MISSING.json'})

    def test_windows_path_in_zip(self) -> None:
        """Names in zip files use forward slashes on all systems"""

        self.add_disc('GOOD')
        root = PureWindowsPath('data-main', 'movie', 'GOOD', '2001-blu-ray')
        with zipfile.ZipFile(self.zip_discdb()) as zipid:
            res = thediscdb_utils.item_checker(zipid.open, root, 'disc01.json')
        self.assertIsNotNone(res)
        self.assertEqual(res[1]['Title'], 'Amélie')
