"""Mirror a live, append-only FrameScout cache without touching its writer.

The original job has already finished mapping. Its media files are immutable.
Use one mirror for a destination and don't start a second download writer there.
"""
from __future__ import annotations

import filecmp
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path


_WATERMARK = """
CREATE TABLE legacy_mirror (
    source TEXT PRIMARY KEY, photo_id INTEGER, alias_id INTEGER,
    photos INTEGER, bytes INTEGER, pages INTEGER
)
"""


def _regular(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Expected a regular file for {path.name}.")
    return info


class LegacyMirror:
    def __init__(self, source: Path, root: Path):
        self.source = Path(source).resolve(strict=True)
        self.root = Path(root).resolve(strict=True)
        if self.root.is_relative_to(self.source) or self.source.is_relative_to(self.root):
            raise ValueError("The mirror needs its own independent directory.")
        self.original = self.source / "index.sqlite"
        self.database = self.root / "index.sqlite"
        self.lock = threading.Lock()

    @contextmanager
    def _reader(self):
        uri = self.original.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")


            conn.execute("BEGIN")
            conn.execute("SELECT id FROM photos LIMIT 1").fetchone()
            yield conn

    def _asset(self, name, expected, created):
        src, dst = self.source / name, self.root / name
        size = _regular(src).st_size
        if not size or (expected is not None and size != expected):
            raise ValueError(f"Incomplete source file {name}.")
        try:
            os.link(src, dst)
        except FileExistsError:


            if _regular(dst).st_size != size or not (
                    src.samefile(dst) or filecmp.cmp(src, dst, shallow=False)):
                raise ValueError(f"Conflicting destination file {name}.")
            return
        except OSError:

            with tempfile.TemporaryDirectory(dir=self.root, prefix=".copy-") as stage:
                temp = Path(stage) / name
                shutil.copyfile(src, temp)
                if _regular(temp).st_size != size or os.path.lexists(dst):
                    raise ValueError(f"Cannot safely copy {name}.")
                temp.replace(dst)
        created.append(dst)
        if _regular(dst).st_size != size:
            raise ValueError(f"Mirror size mismatch for {name}.")

    def _assets(self, rows, created):
        for number, ext, length in rows:
            if (not isinstance(number, int) or number <= 0 or not isinstance(ext, str)
                    or not re.fullmatch("[a-z0-9]{1,10}", ext) or ext == "thumb"
                    or not isinstance(length, int) or length <= 0):
                raise ValueError("Invalid media record in the old cache.")
            self._asset(f"{number}.{ext}", length, created)
            self._asset(f"{number}.thumb", None, created)

    def _initial(self, key, created):
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".checkpoint-") as stage:
            temp = Path(stage) / "index.sqlite"
            with closing(sqlite3.connect(temp, timeout=30)) as db:
                with self._reader() as old:
                    old.backup(db, pages=2048, sleep=0.05)
                db.execute("PRAGMA journal_mode=WAL")
                rows = db.execute("SELECT id,ext,bytes FROM photos ORDER BY id").fetchall()
                self._assets(rows, created)
                pages = db.execute("SELECT count(*) FROM pages").fetchone()[0]
                aid = db.execute("SELECT coalesce(max(rowid),0) FROM aliases").fetchone()[0]
                totals = len(rows), sum(row[2] for row in rows), pages
                with db:
                    db.execute(_WATERMARK)
                    db.execute("INSERT INTO legacy_mirror VALUES(?,?,?,?,?,?)",
                               (key, rows[-1][0] if rows else 0, aid, *totals))
                if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise RuntimeError("The new checkpoint is busy.")
            for suffix in ("-wal", "-shm", "-journal"):
                if os.path.lexists(str(self.database) + suffix):
                    raise RuntimeError("Close the empty destination database before importing.")

            temp.replace(self.database)
            created.clear()
            return totals

    def _increment(self, db, state, created):
        key, pid, aid, photos, size, pages = state
        with self._reader() as old:
            rows = old.execute("SELECT * FROM photos WHERE id>? ORDER BY id", (pid,)).fetchall()
            aliases = old.execute("SELECT rowid,url,target FROM aliases WHERE rowid>? ORDER BY rowid",
                                  (aid,)).fetchall()
        if not rows and not aliases:
            return photos, size, pages
        self._assets(((row["id"], row["ext"], row["bytes"]) for row in rows), created)
        photos += len(rows)
        size += sum(row["bytes"] for row in rows)
        with db:
            if rows:
                pid = rows[-1]["id"]
                fields = ",".join("?" for _ in rows[0])
                db.executemany(f"INSERT INTO photos VALUES({fields})", rows)
            if aliases:
                aid = aliases[-1][0]
                db.executemany("INSERT OR REPLACE INTO aliases(rowid,url,target) VALUES(?,?,?)",
                               aliases)
            db.execute("UPDATE legacy_mirror SET photo_id=?,alias_id=?,photos=?,bytes=? WHERE source=?",
                       (pid, aid, photos, size, key))
        created.clear()
        return photos, size, pages

    def _sync(self, key, created):
        if os.path.lexists(self.database):
            if _regular(self.database).st_nlink != 1 or self.database.samefile(self.original):
                raise ValueError("Cannot write to a linked destination database.")
            with closing(sqlite3.connect(self.database, timeout=30)) as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "legacy_mirror" in tables:
                    state = db.execute("SELECT * FROM legacy_mirror WHERE source=?", (key,)).fetchone()
                    if not state:
                        raise ValueError("This checkpoint belongs to a different source.")
                    return self._increment(db, state, created)

                allowed = {"pages", "photos", "aliases", "occurrences"}
                if not tables <= allowed or any(
                        db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in tables):
                    raise ValueError("The destination already contains a different scan.")
        return self._initial(key, created)

    def sync(self) -> dict[str, int]:
        """Publish a verified snapshot or append only newer photos and aliases."""
        with self.lock:
            info = _regular(self.original)
            key = f"{self.original}|{info.st_dev}|{info.st_ino}"
            created = []
            try:
                photos, size, pages = self._sync(key, created)
            except Exception:
                for path in created:
                    path.unlink(missing_ok=True)
                raise
            return {"photos": photos, "bytes": size, "pages": pages}
