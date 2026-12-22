import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from legacy import LegacyMirror

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE pages (id INTEGER PRIMARY KEY, url TEXT UNIQUE, links TEXT, images TEXT,
                    link_count INTEGER, image_count INTEGER);
CREATE TABLE photos (id INTEGER PRIMARY KEY, url TEXT UNIQUE, page TEXT, ext TEXT,
                     width INTEGER, height INTEGER, bytes INTEGER, family TEXT,
                     score REAL, method TEXT, box TEXT);
CREATE TABLE aliases (url TEXT PRIMARY KEY, target TEXT);
CREATE TABLE occurrences (page TEXT, url TEXT, PRIMARY KEY (page,url));
CREATE INDEX rank_idx ON photos(score DESC, id);
CREATE INDEX urls ON occurrences(url);
CREATE INDEX targets ON aliases(target);
"""


class MirrorTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.src, self.dst = (Path(area.name) / x for x in ("before #", "after"))
        self.src.mkdir()
        self.dst.mkdir()
        self.writer = sqlite3.connect(self.src / "index.sqlite")
        self.writer.executescript(SCHEMA)
        self.addCleanup(self.writer.close)
        self.writer.execute("INSERT INTO pages(url) VALUES('/one')")
        self.writer.execute("INSERT INTO occurrences VALUES('/one','/a')")
        self.writer.commit()
        self.m = LegacyMirror(self.src, self.dst)
        self.target = self.dst / "index.sqlite"

    def photo(self, i, data=b"abcdef", ext="png"):
        with self.writer:
            self.writer.execute("INSERT INTO photos(id,url,ext,bytes) VALUES(?,?,?,?)",
                                (i, f"/{i}", ext, len(data)))
            self.writer.execute("INSERT OR REPLACE INTO aliases VALUES(?,?)", (f"/{i}", f"/{i}"))
            if ext == "png":
                (self.src / f"{i}.png").write_bytes(data)
                (self.src / f"{i}.thumb").write_bytes(b"thumb")

    def query(self, sql):
        with closing(sqlite3.connect(self.target)) as db:
            return db.execute(sql).fetchall()

    def test_backup_live_wal_increment_and_resume(self):
        self.photo(1)
        self.writer.execute("INSERT INTO aliases VALUES('/a','/1')")
        self.writer.commit()
        self.writer.execute("INSERT INTO aliases VALUES('/pending','/1')")
        state = self.m.sync()
        self.assertEqual(state, dict(photos=1, bytes=6, pages=1))
        self.assertEqual(self.query("SELECT count(*) FROM aliases"), [(2,)])
        self.assertEqual(self.query("PRAGMA journal_mode"), [("wal",)])
        self.assertEqual(self.query("SELECT * FROM occurrences"), [("/one", "/a")])
        self.assertFalse(self.target.samefile(self.src / "index.sqlite"))
        self.assertTrue((self.src / "1.png").samefile(self.dst / "1.png"))
        self.writer.commit()
        self.photo(2, b"photo")
        with self.writer:
            self.writer.execute("INSERT OR REPLACE INTO aliases VALUES('/a','/2')")
        self.assertEqual(self.m.sync(), dict(photos=2, bytes=11, pages=1))
        self.assertEqual(self.query("SELECT target FROM aliases WHERE url='/a'"), [("/2",)])
        self.assertEqual(self.query("SELECT count(*) FROM aliases"), [(4,)])
        with self.writer:
            self.writer.execute("INSERT INTO aliases VALUES('/another','/2')")
        resumed = LegacyMirror(self.src, self.dst)
        with patch.object(resumed, "_asset", side_effect=AssertionError):
            self.assertEqual(resumed.sync(), resumed.sync())
        self.assertEqual(self.query("SELECT count(*) FROM aliases"), [(5,)])
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])
        self.assertFalse(self.writer.execute(
            "SELECT name FROM sqlite_master WHERE name='legacy_mirror'").fetchall())

    def test_file_fallback_and_empty_schema(self):
        with closing(sqlite3.connect(self.target)) as db:
            db.executescript(SCHEMA)
        self.photo(1)
        with patch("legacy.os.link", side_effect=OSError("different volume")):
            self.assertEqual(self.m.sync()["photos"], 1)
        self.assertEqual((self.dst / "1.png").read_bytes(), b"abcdef")
        self.assertFalse((self.src / "1.png").samefile(self.dst / "1.png"))

    def test_initial_and_incremental_errors_are_retryable(self):
        self.photo(1)
        (self.src / "1.thumb").unlink()
        with self.assertRaises(FileNotFoundError):
            self.m.sync()
        self.assertFalse(self.target.exists())
        self.assertFalse((self.dst / "1.png").exists())
        (self.src / "1.thumb").write_bytes(b"ok")
        os.link(self.src / "1.png", self.dst / "1.png")
        self.m.sync()
        self.photo(2)
        self.photo(3)
        (self.src / "3.png").write_bytes(b"truncated")
        with self.assertRaises(ValueError):
            self.m.sync()
        self.assertEqual(self.query("SELECT id FROM photos"), [(1,)])
        self.assertEqual(self.query("SELECT count(*) FROM aliases"), [(1,)])
        self.assertFalse((self.dst / "2.png").exists())
        (self.src / "3.png").write_bytes(b"abcdef")
        self.assertEqual(self.m.sync()["photos"], 3)

    def test_invalid_filenames_and_unrelated_destination(self):
        self.photo(1, ext="/../outside")
        with self.assertRaises(ValueError):
            self.m.sync()
        with closing(sqlite3.connect(self.target)) as db:
            db.execute("CREATE TABLE unrelated(a INTEGER)")
        with self.assertRaisesRegex(ValueError, "different scan"):
            self.m.sync()
        with self.assertRaises(ValueError):
            LegacyMirror(self.src, self.src)

    def test_database_hardlink_rejected_and_reader_read_only(self):
        self.photo(1)
        with self.m._reader() as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("INSERT INTO pages(url) VALUES('/extra')")
        os.link(self.src / "index.sqlite", self.target)
        with self.assertRaisesRegex(ValueError, "linked destination"):
            self.m.sync()


if __name__ == "__main__":
    unittest.main()
