"""Create a consistent online SQLite backup without replacing an existing file."""
import argparse
import os
import sqlite3
import tempfile
from pathlib import Path

from sqlalchemy.engine import make_url


def backup_database(database_url: str, destination: Path):
    url = make_url(database_url)
    if url.drivername != 'sqlite+aiosqlite' or not url.database or url.database == ':memory:' or url.query:
        raise ValueError('A file-backed SQLite database URL without query parameters is required')
    source = Path(url.database).expanduser().resolve()
    destination = destination.expanduser().absolute()
    if destination.resolve() == source:
        raise ValueError('Backup destination must differ from the source database')
    if not source.is_file():
        raise FileNotFoundError(source)
    # A temporary file in the destination directory allows atomic, no-clobber publication.
    descriptor, temporary = tempfile.mkstemp(prefix='.harness-backup-', dir=destination.parent)
    os.close(descriptor)
    try:
        with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as original:
            with sqlite3.connect(temporary) as backup:
                original.backup(backup)
                if backup.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise RuntimeError('Backup integrity check failed')
        os.link(temporary, destination)
    finally:
        os.unlink(temporary)


def main():
    parser = argparse.ArgumentParser(description='Create a consistent SQLite backup.')
    parser.add_argument('destination', type=Path)
    parser.add_argument('--database-url', default=os.getenv('HARNESS_DATABASE_URL', 'sqlite+aiosqlite:///./harness.db'))
    args = parser.parse_args()
    backup_database(args.database_url, args.destination)


if __name__ == '__main__':
    main()
