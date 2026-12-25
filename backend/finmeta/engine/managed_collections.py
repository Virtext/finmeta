"""Which Jellyfin collections Finmeta itself created or was told to manage.

SECURITY_REVIEW N3: collection sync used to take over ANY Jellyfin
collection with a matching name (removing its members or deleting it). Now
the executor only touches a same-named collection whose Jellyfin id is in
this set; others are left alone with a warning, and the operator can hand
one over via the Collections page ("Let Finmeta manage").

Stored as ``<config_dir>/managed_collections.json`` (a sorted id list).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Dict, Iterable, Set

FILENAME = "managed_collections.json"
logger = logging.getLogger(__name__)


def load(config_dir: Path) -> Set[str]:
    p = Path(config_dir) / FILENAME
    try:
        return set(json.loads(p.read_text(encoding="utf-8"))["ids"])
    except FileNotFoundError:
        return set()
    except (ValueError, KeyError, TypeError):
        # Empty is the safe side: collections are left alone until handed over again.
        logger.error("%s is damaged: no collection counts as managed by Finmeta", p)
        return set()


def update(config_dir: Path, *, add: Iterable[str] = (), remove: Iterable[str] = ()) -> Set[str]:
    """Re-read, apply the change, write back (atomic). Re-reading keeps a
    UI change made while a run is in progress from being overwritten."""
    from finmeta.api.atomic import write_text_atomic  # lazy: finmeta.api imports the engine

    ids = (load(config_dir) | set(add)) - set(remove)
    write_text_atomic(Path(config_dir) / FILENAME,
                      json.dumps({"ids": sorted(ids)}, indent=2) + "\n")
    return ids


__all__ = ["FILENAME", "POSTERS_FILENAME", "load", "update", "load_posters", "save_posters"]


# -- Posters Finmeta set itself (operator 2026-12-01) -------------------------
# {collection id: {"tag": Jellyfin Primary image tag after our upload, "sig": what we
# drew}}. A collection whose current tag still equals ours may get a new poster when
# the design or source changes; any other tag means someone else set it -> kept.
POSTERS_FILENAME = "collection_posters.json"


def load_posters(config_dir: Path) -> Dict[str, Dict[str, str]]:
    try:
        return json.loads((Path(config_dir) / POSTERS_FILENAME).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_posters(config_dir: Path, records: Dict[str, Dict[str, str]]) -> None:
    from finmeta.api.atomic import write_text_atomic  # lazy: finmeta.api imports the engine

    write_text_atomic(Path(config_dir) / POSTERS_FILENAME,
                      json.dumps(records, indent=2, sort_keys=True) + "\n")
