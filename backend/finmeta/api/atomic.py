"""Atomic text writes (CLAUDE.md §5).

``config/secrets.yml`` and ``config/auth.yml`` were written with
``Path.write_text()`` followed by a ``chmod(0o600)``, which has two problems
the engine's own media writes (``engine.executor._atomic_write``) already
avoid:

* **a permissions window** -- the file is created with the process umask
  (typically 0644) and only narrowed afterwards, so plaintext API keys and
  the admin password hash are briefly world-readable (the engine's media
  writes now share :func:`write_bytes_atomic`);
* **no atomicity** -- ``write_text`` truncates first, so a crash or a full
  disk mid-write leaves a truncated or empty file. For ``secrets.yml`` that
  silently loses every API key; for ``auth.yml`` it loses the admin password,
  which used to re-arm the unauthenticated first-run setup route (see
  ``AuthStore._load``).

:func:`write_text_atomic` fixes both, generically: create a temp file in the
target directory (``mode`` applied before any content is written, if given),
write and ``fsync`` it, then ``os.replace`` it over the target -- an atomic
rename within one filesystem, so a reader sees either the whole old file or
the whole new one. :func:`write_private_text` is the 0600 case this was
originally written for (``secrets.yml``/``auth.yml``); ``config.yml`` (audit
2026-11-11 "B7": the same ``write_text``-then-nothing pattern, so a torn
write there loses the live config and silently reverts to whatever
``config.last-good.yml`` or the template says on the next restart) uses
:func:`write_text_atomic` directly with the normal 0644 a non-secret file
should have.
"""
from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Optional

#: Owner read/write only -- both files hold credentials.
PRIVATE_MODE = 0o600


def write_bytes_atomic(path: Path, data: bytes, mode: Optional[int] = None, *,
                       fsync: bool = True) -> None:
    """Atomically write ``data`` to ``path`` (temp + fsync + ``os.replace``).

    ``mode`` (if given) is applied to the temp file via ``fchmod`` BEFORE
    any content is written, so there is never a window where partial
    content is readable at a wider mode than intended. ``None`` leaves the
    temp file as ``mkstemp`` created it (0600, NOT the umask default), so a
    caller that needs a readable file must pass ``mode``. ``fsync=False``
    keeps the atomic rename but skips the flush (frequently rewritten
    bookkeeping such as the per-file run manifest).

    The one atomic writer: the engine's media writes
    (``engine.executor._atomic_write``) use it too. Without the fsync a
    power cut right after a write could leave a zero-length file behind
    the rename (audit 2026-12-04).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".finmeta_", suffix=".tmp")
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if fsync:
                os.fsync(f.fileno())
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def fsync_path(path: Path) -> None:
    """Flush ``path`` and its directory entry to disk (a copy that must
    survive a power cut, e.g. the original kept before an overwrite)."""
    path = Path(path)
    with open(path, "rb") as f:
        os.fsync(f.fileno())
    # Directory fsync is best-effort: some filesystems reject it (EINVAL/ENOTSUP).
    try:
        dfd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError as exc:
        logging.getLogger(__name__).debug("directory fsync skipped for %s: %s", path.parent, exc)


def write_text_atomic(path: Path, text: str, mode: Optional[int] = None, *,
                      fsync: bool = True) -> None:
    """Atomically write ``text`` to ``path`` -- see :func:`write_bytes_atomic`."""
    write_bytes_atomic(path, text.encode("utf-8"), mode, fsync=fsync)


def write_private_text(path: Path, text: str, mode: int = PRIVATE_MODE) -> None:
    """Atomically write ``text`` to ``path``, never readable by anyone else."""
    write_text_atomic(path, text, mode=mode)


__all__ = ["PRIVATE_MODE", "fsync_path", "write_bytes_atomic", "write_text_atomic",
           "write_private_text"]
