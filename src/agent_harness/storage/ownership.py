"""Single-process ownership of a file-backed SQLite harness database."""
import fcntl
import os
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.engine import make_url


@contextmanager
def database_owner(database_url: str):
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        raise RuntimeError("run recovery currently requires a SQLite database")
    database = url.database
    if not database or database == ":memory:":
        yield
        return
    if url.query.get("mode") == "memory" or url.query.get("uri"):
        raise RuntimeError("SQLite URI databases are not supported by single-process recovery")
    lock_path = Path(database).expanduser().resolve().with_suffix(Path(database).suffix + ".owner.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"another harness process owns the database: {lock_path}") from exc
        yield
    finally:
        os.close(fd)
