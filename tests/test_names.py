"""
Tests for output file names

The expected names are from the code before it was changed to use pathlib.

"""

import unittest
from pathlib import Path

from automakemkv import path_utils

OUTDIR = Path('/out')
MOVIE = {
    'title': 'Film',
    'year': '2001',
    'tmdb': '603',
    'tvdb': '',
    'imdb': '',
    'isMovie': True,
    'isSeries': False,
    'extra': 'edition',
    'extraTitle': '',
}
EPISODE = {
    **MOVIE,
    'title': 'Show',
    'year': '2005',
    'tmdb': '',
    'tvdb': '73244',
    'isMovie': False,
    'isSeries': True,
    'extra': '',
    'season': '6',
}


def names(convention: str, *titles: dict) -> list[str]:
    """
    Get names of output files for titles

    Arguments:
        convention (str): Naming convention to use
        *titles (dict): Metadata for each title

    Returns:
        list[str]: Output paths relative to the output directory

    """

    info = {'titles': {str(i): title for i, title in enumerate(titles)}}
    paths = path_utils.outfile(
        OUTDIR,
        info,
        everything=True,
        convention=convention,
    )
    return [path.relative_to(OUTDIR).as_posix() for _, path in paths]


class TestNames(unittest.TestCase):

    def test_video_utils_movie(self) -> None:
        self.assertEqual(
            names(
                'video_utils',
                MOVIE,
                {**MOVIE, 'extraTitle': "Director's Cut"},
                {**MOVIE, 'extra': 'other', 'extraTitle': 'Vol. 1 Making Of'},
            ),
            [
                'tmdb603..mkv',
                "tmdb603.edition-Director's Cut.mkv",
                'tmdb603.Vol. 1 Making Of-other.mkv',
            ],
        )

    def test_video_utils_series(self) -> None:
        """Each episode must have its own file"""

        self.assertEqual(
            names(
                'video_utils',
                {**EPISODE, 'episode': '2', 'episodeTitle': 'Two'},
                {**EPISODE, 'episode': '3', 'episodeTitle': 'Three'},
                {**EPISODE, 'episode': '4-5', 'episodeTitle': 'Both'},
            ),
            [
                'tvdb73244.S06E02.mkv',
                'tvdb73244.S06E03.mkv',
                'tvdb73244.S06E04-05.mkv',
            ],
        )

    def test_plex_movie(self) -> None:
        base = 'Film (2001) {tmdb-603}'
        self.assertEqual(
            names(
                'plex',
                MOVIE,
                {**MOVIE, 'extraTitle': "Director's Cut"},
                {**MOVIE, 'extra': 'other', 'extraTitle': 'Vol. 1 Making Of'},
            ),
            [
                f"Movies/{base}/{base}.mkv",
                f"Movies/{base}/{base} {{edition-Director's Cut}}.mkv",
                f"Movies/{base}/Other/Vol. 1 Making Of.mkv",
            ],
        )

    def test_plex_series(self) -> None:
        base = 'TV Shows/Show (2005) {tvdb-73244}/Season 06/Show (2005)'
        self.assertEqual(
            names(
                'plex',
                {**EPISODE, 'episode': '2', 'episodeTitle': 'Pilot. Part 1'},
                {**EPISODE, 'episode': '3', 'episodeTitle': 'Two'},
            ),
            [
                f"{base} - s06e02 - Pilot. Part 1.mkv",
                f"{base} - s06e03 - Two.mkv",
            ],
        )

    def test_plex_multiple_episodes(self) -> None:
        """Plex uses the first and last episode in the file"""

        base = 'TV Shows/Show (2005) {tvdb-73244}/Season 06/Show (2005)'
        self.assertEqual(
            names(
                'plex',
                {**EPISODE, 'episode': '4-5', 'episodeTitle': 'Both'},
                {**EPISODE, 'episode': '1-4', 'episodeTitle': 'All'},
            ),
            [
                f"{base} - s06e04-e05 - Both.mkv",
                f"{base} - s06e01-e04 - All.mkv",
            ],
        )

    def test_plex_multiple_episodes_extra(self) -> None:
        """Extras can be for more than one episode"""

        extra = {**EPISODE, 'extra': 'deleted', 'episodeTitle': 'Cut'}
        self.assertEqual(
            names(
                'plex',
                {**extra, 'episode': '4'},
                {**extra, 'episode': '4-5', 'episodeTitle': 'Both'},
            ),
            [
                'TV Shows/Show (2005) {tvdb-73244}/Season 06/Cut-deleted.mkv',
                'TV Shows/Show (2005) {tvdb-73244}/Season 06/Both-deleted.mkv',
            ],
        )
