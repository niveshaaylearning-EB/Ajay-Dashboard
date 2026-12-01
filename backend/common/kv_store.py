"""Generic JSON-blob key-value store backed by Postgres (same DATABASE_URL /
schema as the rest of the app -- see backend/database.py).

Durability mirror for the webportal's file-based persistence: each JSON file
(portfolios.json, clients.json, watchlist.json, ...) gets one row here,
keyed by its own filename, holding its current content. The local file stays
the thing every existing load/save function actually reads and writes --
this module only (a) restores a missing file from its last-known Postgres
copy at process start (a fresh container / a new EasyPanel service with no
volume mount for that specific file), and (b) mirrors every write back to
Postgres so the next restore is current. Nothing here changes what callers
of _load_x()/_save_x() see or do.
"""
import json
from pathlib import Path

from sqlalchemy import Column, String, Text, DateTime, text
from sqlalchemy.orm import declarative_base

import database

_KVBase = declarative_base()


class KVBlob(_KVBase):
    __tablename__ = "webportal_kv_store"
    key        = Column(String, primary_key=True)   # e.g. "portfolios.json"
    data       = Column(Text, nullable=False)        # the file's exact JSON content
    updated_at = Column(DateTime, server_default=text("now()"), onupdate=text("now()"))


_KVBase.metadata.create_all(bind=database.engine)


def pg_get_raw(key: str) -> str | None:
    """Returns the stored JSON text for this key, or None if nothing is saved
    under it yet. Best-effort: a Postgres read failure is treated the same
    as "nothing saved" rather than raised, since every caller already has a
    local-file (or in-code default) fallback."""
    db = database.SessionLocal()
    try:
        row = db.get(KVBlob, key)
        return row.data if row else None
    except Exception as e:
        print(f"[kv_store] Postgres read failed for key={key}: {e}")
        return None
    finally:
        db.close()


def pg_put_raw(key: str, content: str) -> None:
    """Best-effort -- a Postgres write failure must never block the actual
    local file write it mirrors, so this never raises."""
    db = database.SessionLocal()
    try:
        row = db.get(KVBlob, key)
        if row:
            row.data = content
        else:
            db.add(KVBlob(key=key, data=content))
        db.commit()
    except Exception as e:
        print(f"[kv_store] Postgres write failed for key={key}: {e}")
        try:
            db.rollback()
        except Exception:
            pass
    finally:
        db.close()


def bootstrap_file_from_pg(file_path: Path, key: str | None = None) -> None:
    """If this JSON file doesn't exist locally (fresh container, missing
    volume mount, or a brand-new deployment) but Postgres has a copy under
    this key, restore it to disk before anything else tries to read it.
    Never overwrites a file that's already present -- the local file, when
    it exists, is always trusted as current; Postgres is purely the
    backstop for when it's missing. Call once per file, right after that
    file's Path is defined at module import time."""
    if file_path.exists():
        return
    content = pg_get_raw(key or file_path.name)
    if content is None:
        return
    try:
        file_path.write_text(content, encoding="utf-8")
        print(f"[kv_store] Restored {file_path.name} from Postgres ({len(content)} bytes)")
    except Exception as e:
        print(f"[kv_store] Could not restore {file_path.name} from Postgres: {e}")
