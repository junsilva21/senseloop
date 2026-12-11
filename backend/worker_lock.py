"""Process ownership per SQLite path and worker role, independent of SQLite transactions."""

import os
from contextlib import contextmanager
from pathlib import Path


class HistoryOwnerUnavailable(RuntimeError):
    pass


def history_owner(path: Path):
    """The periodic collector and both manual history CLIs share this lock."""
    return worker_owner(path, "history", HistoryOwnerUnavailable)


@contextmanager
def worker_owner(path: Path, role: str, error: type[RuntimeError]):
    # Never unlink the file. A new inode would allow two owners of the same role.
    target = path.resolve()
    lock_path = target.with_name(f"{target.name}.{role}-worker.lock")
    try:
        file = lock_path.open("a+b")
    except OSError:
        raise error(f"Cannot open {role} worker lock. Check directory permissions.") from None
    with file:
        try:
            if os.name == "nt":
                import msvcrt
                if file.seek(0, os.SEEK_END) == 0:
                    file.write(b"0")
                    file.flush()
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise error(f"Another {role} worker is running or the lock is unavailable.") from None
        # Do not translate an OSError raised by the protected work into a lock error.
        yield
