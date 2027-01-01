import logging

import argparse
import re
import json
import zipfile
import gzip
from collections.abc import Callable
from pathlib import Path
from typing import IO


def thediscdb_to_automakemkv(
    thediscdb_path: str | Path,
    automakemkv_path: str | Path | None = None,
    update: bool = False,
) -> None:
    """
    Batch convert TheDiscDB to autoMakeMKV

    Returns:
        None.
    """

    log = logging.getLogger(__name__)

    if isinstance(thediscdb_path, str):
        thediscdb_path = Path(thediscdb_path)
    if isinstance(automakemkv_path, str):
        automakemkv_path = Path(automakemkv_path)

    # Generate path to autoMakeMKV database if not input and ensure dir exists
    if automakemkv_path is None:
        automakemkv_path = Path('~').expanduser() / '.automakemkvDB'
    if not automakemkv_path.is_dir():
        automakemkv_path.mkdir(parents=True, exist_ok=True)

    # Search for files in The Disc DB and convert each one to autoMakeMKV
    for res in find_match(thediscdb_path):
        if res is None:
            continue
        path, metadata, release, titles, mkvdump = res
        outbase = automakemkv_path / titles['ContentHash']
        metafile = outbase.with_suffix(".json")
        dumpfile = outbase.with_suffix(".info.gz")

        log.info(metafile)
        if metafile.is_file() and not update:
            log.warning(
                'Metadata file alread exists "%s"; Skipping!',
                metafile,
            )
            continue

        print('Working on:', path)
        new_meta = convert_metadata(metadata, release, titles)
        with metafile.open(mode='w') as oid:
            json.dump(new_meta, oid, indent=4)
        if mkvdump is not None:
            with dumpfile.open(mode='wb') as oid:
                oid.write(mkvdump)


def convert_metadata(
    metadata: dict,
    release: dict,
    titles: dict,
) -> dict:
    """
    Convert metadata for a single disc

    Returns:
        dict: Information for the disc in autoMakeMKV format

    """

    media_type = titles.get('Format', '').lower()
    if 'dvd' in media_type:
        media_type = 'DVD'
    elif 'uhd' in media_type:
        media_type = '4K Blu-Ray (UHD)'
    else:
        media_type = 'Blu-Ray'

    # Base disc-level metadata
    new_metadata = {
        'title': metadata.get('Title', ''),
        'year': metadata.get('Year', ''),
        'tmdb': metadata.get('ExternalIds', {}).get('Tmdb', ''),
        'tvdb': metadata.get('ExternalIds', {}).get('Tvdb', ''),
        'imdb': metadata.get('ExternalIds', {}).get('Imdb', ''),
        'isMovie': metadata.get('Type', '') == 'Movie',
        'isSeries': metadata.get('Type', '') == 'Series',
        'media_type': media_type,
        'upc': release.get('Upc', ''),
        'thediscdb': titles.get('ContentHash', ''),
    }

    # Iterate over all titles, converting to autoMakeMKV format
    new_titles = {}
    for title in titles.get('Titles', []):
        new_title = parse_title(new_metadata, title)
        if new_title is None:
            continue
        index = str(title.get('Index', ''))
        new_titles[index] = new_title

    # Inject converted titles info into dict and return
    new_metadata['titles'] = new_titles
    return new_metadata


def parse_title(disc_meta: dict, title: dict) -> dict:
    """
    Parse data from single title on disc

    For a single title on the disc, parse any metadata from the 'Item' tag
    to build out information for a title that should be extracted from the
    disk.

    Arguments:
        disc_meta (dict): Overall metadata for the disc; some of this
            information is copied to each of the titles
        title (dict): Information for a single title from the disc

    Notes:
        See the ImportBuddy docs for more information about "Types"
        https://github.com/TheDiscDb/data/wiki/Summary-File-Format

    Returns:
        dict: Information for the title in autoMakeMKV format

    """

    item = title.get('Item', None)
    if item is None:
        return None

    # Build up base 'converted' metdata for the title
    converted = {
        'title': disc_meta.get('title', ''),
        'year': disc_meta.get('year', ''),
        'tmdb': disc_meta.get('tmdb', ''),
        'tvdb': disc_meta.get('tvdb', ''),
        'imdb': disc_meta.get('imdb', ''),
        'isMovie': disc_meta['isMovie'],
        'isSeries': disc_meta['isSeries'],
        'extra': 'edition',
        'extraTitle': '',
        'Source Title Id': '',
        'Source FileName': '',
        'Segments Map': title.get('SegmentMap', ''),
        'media_type': disc_meta.get('media_type', ''),
        'upc': disc_meta.get('upc', ''),
    }

    # Key that the 'SourceFile goes under differs for DVD and Blu-Rays
    source = title.get('SourceFile', '')
    if converted['media_type'] == 'DVD':
        converted['Source Title Id'] = source
    else:
        converted['Source FileName'] = source

    # UPdate the extra tag based on title type
    ttype = item.get('Type', '')
    if ttype == 'DeletedScene':
        converted['extra'] = 'deleted'
    elif ttype == 'Trailer':
        converted['extra'] = 'trailer'
    elif ttype == 'Extra':
        converted['extra'] = 'other'

    # Extra info specific to series
    if disc_meta['isSeries']:
        converted['season'] = item.get('Season', '')
        converted['episode'] = item.get('Episode', '')
        converted['episodeTitle'] = item.get('Title', '')
        return converted

    item_title = item.get('Title', '')
    year = re.search(r'\s?\(\d{4}\)\s?', item_title)
    if year is not None:
        print(
            f'The item "{item_title}" looked to have a year '
            f'"{year.group()}". It was removed.'
        )
        item_title = [item_title[:year.start()], item_title[year.end():]]
        item_title = ' '.join([item for item in item_title if item])

    mm = re.search(r'\(([^\)]*)\)', item_title)  # Search for edition info

    # If here, then has to be a movie; update some more data
    if ttype in ('DeletedScene', 'Trailer', 'Extra'):
        converted['extraTitle'] = item_title
    elif mm is not None:
        # Title may have extra info in it (edition like Director's Cut).
        # Use regex to search for pattern, but ask user about if is edition
        # info or just part of the name
        print(
            f'The item "{item_title}" may have edition info in the title.'
        )
        print(
            f'Is the information "{mm.group(1)}" info about an edition? '
            " E.g., Director's Cut, Extended Edition, etc."
        )
        resp = input('INFO/REMOVE/ignore: ')

        item_title = item_title.replace(mm.group(0), '').rstrip()
        if resp == 'INFO':
            print("Updating information to specify edition...")
            converted['extraTitle'] = mm.group(1)
            converted['title'] = item_title
        elif resp == 'REMOVE':
            print("Removing information from name...")
            converted['title'] = item_title
        else:
            print(f"You entered '{resp}', assuming part of title.")
        print()

    return converted


def find_match(base: Path, content_hash: str | None = None) -> tuple | None:
    """
    Find disc metadata files in The Disc DB

    Walk The Disc DB directory to find all discXX.json files, where XX is a
    disc number of a given release. For each file that has a valid
    'ContentHash' key (that  matches the content_hash the user may or may not
    have provided), data from the ../release.json, ../metadata.json, and
    discXX.json files will be returned, as will the path to the MakeMKV data
    dump at discXX.txt

    Arguments:
        base (str): Path to top-level of The Disc DB

    Keyword arguments:
        content_hash (str): Specific MD5 content hash to search for in The
            Disc DB.

            If found, then only that disc's file information will be yielded.

            If not provided, then will loop over all files with a valid
            'ContentHash'.

    Returns:
        generator: Each generated value will be a:
            tuple:
                - Path to the discXX.json file
                - Data from the ../metadata.json file
                - Data from the release.json file; empty if not readable
                - Data from the discXX.json file
                - Compressed data from the discXX.txt file with MakeMKV data
                    dump; None if not readable

    """

    if base.is_dir():
        for root, dirs, items in base.walk():
            found = False
            for item in items:
                res = item_checker(_open_binary, root, item, content_hash)
                if res is None:
                    continue
                found = True
                yield res
            if not found:
                yield None

    elif base.is_file() and base.suffix == '.zip':
        with zipfile.ZipFile(base) as zipid:
            for path in map(Path, zipid.namelist()):
                yield item_checker(
                    zipid.open,
                    path.parent,
                    path.name,
                    content_hash,
                )
    else:
        raise ValueError(f"Could not determine database type: {base}")


def item_checker(
    opener: Callable[[str], IO[bytes]],
    root: Path,
    item: str,
    content_hash: str | None = None,
) -> tuple[Path, dict, dict, dict, bytes | None] | None:
    """
    Load all data for a disc if the item is a matching disc file

    Arguments:
        opener (Callable): Opens a file, given its path, for reading bytes
        root (Path): Directory containing the item
        item (str): Name of the file to check

    Keyword arguments:
        content_hash (str): Specific MD5 content hash the disc must have

    Returns:
        tuple | None: Path to the disc file, metadata, release, titles, and
            compressed MakeMKV data dump. None if the item is not a matching
            disc file or its metadata could not be read.

    """

    log = logging.getLogger(__name__)
    if not item.startswith('disc') or not item.endswith('.json'):
        return None

    path = root / item
    titles = _json_loader(opener, path)
    if titles is None:
        return None

    ref_hash = titles.get('ContentHash', None)
    if ref_hash is None:
        log.warning(
            'No "ContentHash" key found in "%s"; skipping',
            path,
        )
        return None

    if isinstance(content_hash, str) and ref_hash != content_hash:
        return None

    # If here, then found a match
    metadata = _json_loader(opener, root.parent / 'metadata.json')
    if metadata is None:
        log.warning('No metadata for "%s"; skipping', path)
        return None

    # Release only supplies the UPC, so can continue without it
    release = _json_loader(opener, root / 'release.json') or {}

    mkvdump = _file_loader(opener, path.with_suffix('.txt'))
    if mkvdump is not None:
        mkvdump = gzip.compress(mkvdump)

    return path, metadata, release, titles, mkvdump


def _open_binary(path: str) -> IO[bytes]:
    """
    Open file for reading bytes, to match ZipFile.open

    """

    return open(path, mode='rb')


def _file_loader(
    opener: Callable[[str], IO[bytes]],
    path: Path,
) -> bytes | None:
    """
    Load file data using opener; returns None on failure

    """

    log = logging.getLogger(__name__)
    try:
        # Names inside a zip file always use forward slashes
        with opener(path.as_posix()) as iid:
            return iid.read()
    except Exception as err:
        log.warning('Could not read file "%s": %s', path, err)
        return None


def _json_loader(
    opener: Callable[[str], IO[bytes]],
    path: Path,
) -> dict | None:
    """
    Load JSON data using opener; returns None on failure

    """

    log = logging.getLogger(__name__)
    data = _file_loader(opener, path)
    if data is None:
        return None

    try:
        return json.loads(data)
    except ValueError as err:
        log.warning('Could not parse file "%s": %s', path, err)
        return None


def cli():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        'discdb',
        type=str,
        help='Path to discdb directory or zip file from GitHub',
    )
    parser.add_argument(
        '--automakemkv',
        type=str,
        help='Path to autoMakeMKV database',
    )
    parser.add_argument(
        '-u', '--update',
        action='store_true',
        help='Set to run update for exising files',
    )

    args = parser.parse_args()
    thediscdb_to_automakemkv(
        args.discdb,
        automakemkv_path=args.automakemkv,
        update=args.update,
    )


if __name__ == "__main__":
    cli()
