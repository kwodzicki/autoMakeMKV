"""
Utilities for building file names/paths

When ripping titles, output files must match
naming convention of video_utils package
ingest. These functions ensure that the
file names match what are expected by that
program suite.

"""

from pathlib import Path

from .utils import replace_chars

EXTRA_LOOKUP = {
    'behindthescenes': 'Behind The Scenes',
    'deleted': 'Deleted Scenes',
    'featurette': 'Featurettes',
    'interview': 'Interviews',
    'scene': 'Scenes',
    'short': 'Shorts',
    'trailer': 'Trailers',
    'other': 'Other',
}


def movie(
    outdir: Path,
    info: dict,
    ext: str,
    everything: bool,
    extras: bool,
    movie_lib_name: str | None = None,
    **kwargs,
) -> Path | None:
    """
    Plex format for Movie file name

    Build a Plex-formatted file name for a Movie
    given inforamtion about the title.

    Arguments:
        outdir (Path) : Output directoy to place ripped
            file in.
        info (dict) : Information about all titles that
            should be ripped.
        ext (str) : File extension
        extras (bool) : If set, then generate file paths
            for movie 'extras'

    Returns:
        Path | None : Full path of the output file, or None if the title
            should not be ripped

    """

    movie_lib_name = movie_lib_name or 'Movies'
    base = '{title} ({year}) {{tmdb-{tmdb}}}'.format(**info)
    fpath = (
        movie_lib_name,
        base,
    )

    if info.get('extraTitle', '') != '':
        if info.get('extra', '') != 'edition' and not (everything or extras):
            return None

        if info.get('extra', '') in EXTRA_LOOKUP:
            fpath += (
                EXTRA_LOOKUP[info['extra']],
                "{extraTitle}{ext}".format(ext=ext, **info),
            )
            return outdir.joinpath(*replace_chars(*fpath))

        extraTitle = 'edition-{extraTitle}'.format(**info)
        base = f"{base} {{{extraTitle}}}"
    elif extras and not everything:
        return None

    fpath += (f"{base}{ext}",)
    return outdir.joinpath(*replace_chars(*fpath))


def series(
    outdir: Path,
    info: dict,
    ext: str,
    everything: bool,
    extras: bool,
    series_lib_name: str | None = None,
    **kwargs,
) -> Path | None:
    """
    Plex format for Series file name

    Build a Plex-formatted file name for a Series
    given inforamtion about the title.

    Arguments:
        outdir (Path) : Output directoy to place ripped
            file in.
        info (dict) : Information about all titles that
            should be ripped.
        ext (str) : File extension
        extras (bool) : If set, then generate file paths
            for movie 'extras'

    Returns:
        Path | None : Full path of the output file, or None if the title
            should not be ripped

    """

    series_lib_name = series_lib_name or 'TV Shows'
    fpath = (
        series_lib_name,
        '{title} ({year}) {{tvdb-{tvdb}}}'.format(**info)
    )

    # If a season number is defined, then add "long" season name directory
    # to the fpath
    if info.get('season', '') != '':
        fpath += (
            "Season {:02d}".format(int(info['season'])),
        )

    if info.get('extra', '') in EXTRA_LOOKUP:
        if not (everything or extras):
            return None

        if info.get('episode', '') == '':
            # If no episode number defined, then insert extras directory name
            # in path.
            fpath += (
                EXTRA_LOOKUP[info['extra']],
                "{episodeTitle}{ext}".format(ext=ext, **info),
            )
            return outdir.joinpath(*replace_chars(*fpath))

        # If here, then episode number was defined and need to append the
        # extra 'type' to the end of the file name
        fpath += (
            "{episodeTitle}-{extra}{ext}".format(ext=ext, **info),
        )
        return outdir.joinpath(*replace_chars(*fpath))
    elif extras and not everything:
        return None

    # Files with more than one episode use the first and last; e.g., e04-e05
    episodes = [int(num) for num in info['episode'].split('-')]
    episode = f"e{min(episodes):02d}"
    if len(episodes) > 1:
        episode = f"{episode}-e{max(episodes):02d}"

    base = (
        '{title} ({year})',
        f"s{int(info['season']):02d}{episode}",
        '{episodeTitle}{ext}',
    )
    fpath += (
        ' - '.join(base).format(ext=ext, **info),
    )
    return outdir.joinpath(*replace_chars(*fpath))
