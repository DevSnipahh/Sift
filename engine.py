"""A single, local crawl with an on-disk image cache and a queryable site map."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from crawler import crawl, normalize_url, restore_cooldowns, _same_site
from matcher import Matcher
from media_files import decode, thumbnail


class Control:
    """Pause at the next cancellation check, while preserving the crawler's queue."""
    def __init__(self):
        self.cancel = threading.Event()
        self.gate = threading.Event()
        self.gate.set()
        self.lock = threading.Lock()
        self.paused_at = None
        self.paused_for = 0.0

    def clock(self):
        """A monotonic clock that excludes user pauses from throughput."""
        with self.lock:
            now = self.paused_at if self.paused_at is not None else time.monotonic()
            return now - self.paused_for

    def pause(self):
        with self.lock:
            if self.paused_at is None and not self.cancel.is_set():
                self.paused_at = time.monotonic()
                self.gate.clear()

    def resume(self):
        with self.lock:
            if self.paused_at is not None:
                self.paused_for += time.monotonic() - self.paused_at
                self.paused_at = None
            self.gate.set()

    def is_set(self):
        self.gate.wait()
        return self.cancel.is_set()

    def wait(self, seconds):
        self.cancel.wait(seconds)
        return self.is_set()

    def stop(self):
        self.cancel.set()
        self.resume()


def variant_key(url):
    address = urlsplit(url)
    name = re.sub(r"-\d{2,5}x\d{2,5}(?=\.[a-zA-Z]{3,5}$)", "", address.path)
    return address.netloc + name + "?" + address.query


def largest_variants(urls):
    """Keep the original, otherwise the biggest advertised size, per format and page."""
    best = {}
    for url in urls:
        family = variant_key(url)
        size = re.search(r"-(\d{2,5})x(\d{2,5})(?=\.[a-zA-Z]{3,5}$)", urlsplit(url).path)
        area = int(size[1]) * int(size[2]) if size else math.inf
        if family not in best or area > best[family][0]:
            best[family] = area, url
    return [entry[1] for entry in best.values()]


def analyze(data, matcher):
    """Decode and score outside the SQLite writer so downloads can continue."""
    photo, ext = decode(io.BytesIO(data))
    values = match_values(matcher, photo)
    return ext, photo.width, photo.height, values, thumbnail(photo)


def match_values(matcher, image):
    if matcher is None or min(image.size) < 24:
        return None, "", "null"
    result = matcher.compare(image)
    score = round(float(result.score), 2)
    if not math.isfinite(score):
        return None, "", "null"
    return score, result.method, json.dumps(result.box)


def jpeg(image, max_edge=1800):
    output = io.BytesIO()
    image = image.copy()
    image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    image.save(output, "JPEG", quality=93)
    return output.getvalue()


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS pages (id INTEGER PRIMARY KEY, url TEXT UNIQUE, links TEXT, images TEXT,
                    link_count INTEGER, image_count INTEGER);
CREATE TABLE IF NOT EXISTS photos (id INTEGER PRIMARY KEY, url TEXT UNIQUE, page TEXT, ext TEXT,
                     width INTEGER, height INTEGER, bytes INTEGER, family TEXT,
                     score REAL, method TEXT, box TEXT);
CREATE TABLE IF NOT EXISTS aliases (url TEXT PRIMARY KEY, target TEXT);
CREATE TABLE IF NOT EXISTS occurrences (page TEXT, url TEXT, PRIMARY KEY (page,url));
CREATE INDEX IF NOT EXISTS rank_idx ON photos(score DESC, id);
CREATE INDEX IF NOT EXISTS format_idx ON photos(ext);
CREATE INDEX IF NOT EXISTS family_idx ON photos(family,score DESC, width*height DESC,id);
CREATE INDEX IF NOT EXISTS urls ON occurrences(url);
CREATE INDEX IF NOT EXISTS targets ON aliases(target);
"""

SAVED_SCHEMA = """
CREATE TABLE IF NOT EXISTS page_queue (
    url TEXT PRIMARY KEY, parent TEXT, menu INTEGER DEFAULT 0,
    state INTEGER DEFAULT 0, actual TEXT);
CREATE TABLE IF NOT EXISTS image_queue (
    url TEXT PRIMARY KEY, page TEXT, state INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sitemap_images (page TEXT PRIMARY KEY, images TEXT);
CREATE TABLE IF NOT EXISTS digests (url TEXT PRIMARY KEY, digest BLOB);
CREATE TABLE IF NOT EXISTS progress (name TEXT PRIMARY KEY, value INTEGER);
CREATE TABLE IF NOT EXISTS browser_sources (page TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS page_outcomes (
    url TEXT PRIMARY KEY, kind TEXT NOT NULL, detail TEXT NOT NULL, destination TEXT);
CREATE INDEX IF NOT EXISTS page_state ON page_queue(state);
CREATE INDEX IF NOT EXISTS image_state ON image_queue(state);
"""


class _Checkpoint:
    """The queue is durable before dispatch. State 0 is pending, 1 finished,
    2 failed or duplicate, and 3 merged into an already fetched redirect."""

    def __init__(self, db):
        self.db = db

    def has_history(self):
        return bool(self.db.execute("SELECT 1 FROM page_queue LIMIT 1").fetchone())

    def stage(self, path, source, additions, sitemap, photos):
        self.staged = path, source, additions, sitemap, photos

    def commit_page(self):
        path, source, additions, sitemap, photos = self.staged
        self.db.execute("INSERT OR REPLACE INTO page_queue(url,actual,state) VALUES(?,?,1)",
                        (path, source))
        self.db.executemany("INSERT OR IGNORE INTO page_queue(url,parent,menu) VALUES(?,?,?)",
                            additions)
        self.db.executemany("INSERT OR IGNORE INTO image_queue(url,page) VALUES(?,?)", photos)
        self.db.executemany("INSERT OR REPLACE INTO sitemap_images VALUES(?,?)",
                            ((page, json.dumps(list(images))) for page, images in sitemap.items()))
        self.db.execute("DELETE FROM sitemap_images WHERE page IN (?,?)", (path, source))
        self.staged = None

    def failed_page(self, url, detail="", destination=None):
        kind = "redirect" if destination else "failed"
        with self.db:
            self.db.execute("UPDATE page_queue SET state=2 WHERE url=?", (url,))
            self.db.execute("INSERT OR REPLACE INTO page_outcomes VALUES(?,?,?,?)",
                            (url, kind, detail[:360], destination))

    def omit_page(self, url):
        with self.db:
            self.db.execute("UPDATE page_queue SET state=3 WHERE url=? AND state=0", (url,))

    def pages(self):
        visited, pending, count = set(), [], 0
        for url, parent, menu, state, actual in self.db.execute(
                "SELECT url,parent,menu,state,actual FROM page_queue ORDER BY rowid"):
            if not state:
                pending.append((url, parent, menu))
            else:
                visited.add(url)
                if actual:
                    visited.add(actual)
                count += state in (1, 2)
        sitemap = {page: dict.fromkeys(json.loads(images)) for page, images in
                   self.db.execute("SELECT page,images FROM sitemap_images")}
        return count, visited, pending, sitemap

    def images(self):
        finished = set()
        count = 0
        for url, state in self.db.execute("SELECT url,state FROM image_queue WHERE state<>0"):
            finished.add(url)
            count += state != 3
        return count, finished

    def pending_images(self):
        rows = self.db.execute("SELECT url,page FROM image_queue WHERE state=0 ORDER BY rowid")


        if not self.db.execute("SELECT 1 FROM progress WHERE name='imported'").fetchone():
            return rows
        known = {family for family, in self.db.execute("SELECT DISTINCT family FROM photos")}
        first, later = {}, []
        for url, page in rows:
            family = variant_key(url)
            if family in known:
                later.append((url,page))
                continue
            size = re.search(r"-(\d{2,5})x(\d{2,5})(?=\.[a-zA-Z]{3,5}$)", urlsplit(url).path)
            area = int(size[1]) * int(size[2]) if size else math.inf
            old = first.get(family)
            if old and old[0] >= area:
                later.append((url,page))
            else:
                if old:
                    later.append(old[1])
                first[family] = (area, (url,page))
        return (pair for batch in ((item for _, item in first.values()), later) for pair in batch)

    def finish(self, url, state=1, fallback=None):
        changed = self.db.execute("UPDATE image_queue SET state=? WHERE url=? AND state=0", (state, url))
        if not changed.rowcount and fallback and fallback != url:
            self.db.execute("UPDATE image_queue SET state=? WHERE url=? AND state=0", (state, fallback))

    def recover(self, settings, complete_map, originals):
        """Upgrade a pre-queue database and pick up newly imported page records."""
        site = urlsplit(normalize_url(settings["url"])).hostname
        with self.db as db:
            legacy = not self.has_history() and bool(db.execute("SELECT 1 FROM pages LIMIT 1").fetchone())
            if legacy:
                db.execute("INSERT OR REPLACE INTO progress VALUES('imported',?)", (int(complete_map),))
            imported = db.execute("SELECT value FROM progress WHERE name='imported'").fetchone()
            if imported:
                complete_map = complete_map or bool(imported[0])
                marker = db.execute("SELECT value FROM progress WHERE name='imported_through'").fetchone()
                through = marker[0] if marker else 0
                rows = db.execute("SELECT id,url,images,links FROM pages WHERE id>? "
                                  "AND url NOT IN (SELECT page FROM browser_sources) ORDER BY id", (through,))
            else:
                rows = db.execute("SELECT id,url,images,links FROM pages WHERE url NOT IN "
                                  "(SELECT actual FROM page_queue WHERE actual IS NOT NULL) "
                                  "AND url NOT IN (SELECT page FROM browser_sources) ORDER BY id")
            known = set()
            for through, page, images, links in rows:
                if not _same_site(page, site):
                    continue
                db.execute("INSERT INTO page_queue(url,actual,state) VALUES(?,?,1) "
                           "ON CONFLICT(url) DO UPDATE SET actual=excluded.actual,state=1 "
                           "WHERE page_queue.state=0", (page,page))
                if not complete_map:
                    db.executemany("INSERT OR IGNORE INTO page_queue(url,parent) VALUES(?,?)",
                                   ((url,page) for url in json.loads(links)
                                    if _same_site(url, site) and normalize_url(url) == url))
                urls = json.loads(images)
                if originals:
                    urls = largest_variants(urls)
                additions = []
                for url in urls:
                    if url in known or (not settings.get("external_images") and not _same_site(url, site)):
                        continue
                    try:
                        canonical = normalize_url(url)
                    except ValueError:
                        continue
                    additions.append((canonical,page))
                    known.add(canonical)
                db.executemany("INSERT OR IGNORE INTO image_queue(url,page) VALUES(?,?)", additions)
            if imported:


                db.execute("INSERT OR REPLACE INTO progress VALUES('imported_through',?)", (through,))

            db.execute("INSERT OR IGNORE INTO aliases(url,target) SELECT url,url FROM photos")
            db.execute("UPDATE image_queue SET state=? WHERE state=0 AND url IN "
                       "(SELECT a.url FROM aliases a JOIN photos p ON p.url=a.target)", (1 if legacy else 3,))
            db.execute("UPDATE page_queue SET state=3 WHERE state=0 AND url IN "
                       "(SELECT actual FROM page_queue WHERE actual IS NOT NULL)")


class Job:
    def __init__(self, settings, reference: Image.Image | None, root: Path | None = None):
        self.settings = dict(settings)
        self.originals = self.settings.pop("originals", False)
        self.workers = self.settings.setdefault("workers", 5)
        self.delay = self.settings.setdefault("delay", 0.12)
        self.settings.setdefault("use_extra_parser", True)
        self.arrivals = deque()
        self.rate_start = time.monotonic()
        self.image_source = ""
        self.reference = reference
        self.temp = (tempfile.TemporaryDirectory(prefix="FrameScout-", ignore_cleanup_errors=True)
                     if root is None else None)
        self.root = Path(self.temp.name) if self.temp else Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "index.sqlite"
        self.key = self.root.name
        with closing(sqlite3.connect(self.database)) as con:
            con.executescript(SCHEMA)
            if not self.temp:
                con.executescript(SAVED_SCHEMA)
        self.control = Control()
        self.lock = threading.RLock()
        self._families = None
        self._formats = None
        self.logs = deque(maxlen=150)
        self.data = dict(key=self.key, phase="starting", pages=0, attempts=0, discovered=1,
                         photos=0, requests=0, skipped=0, bytes=0, current="",
                         current_page="", image_total=0, image_done=0, mapping_done=False, checking_hosts=0,
                         page_redirects=0,page_merged=0,page_failed=0,best_score=None,extended=False,found=False,
                         retry_at=0, retry_host="", retry_status=0, retry_count=0, retry_hosts={},
                         error="", reason="", review=0, matched=reference is not None,
                         url=settings["url"], limit_pages=settings["max_pages"],
                         limit_images=settings["max_images"], reused=0,
                         use_extra_parser=self.settings["use_extra_parser"], originals=self.originals,
                         use_sitemap=settings.get("use_sitemap", False),
                         external_images=settings.get("external_images", False))
        self.thread = None
        self.restored = False

    def _page_totals(self, db):
        counts = dict(db.execute("SELECT state, COUNT(*) FROM page_queue GROUP BY state"))
        aliases = db.execute("SELECT COUNT(*) FROM page_outcomes r JOIN page_queue q USING(url) "
                             "WHERE q.state=2 AND r.kind='redirect'").fetchone()[0]
        with self.lock:
            self.data.update(page_merged=counts.get(3,0),page_redirects=aliases,
                             page_failed=counts.get(2,0)-aliases,
                             discovered=max(1,sum(counts.values())))
            if counts:
                self.data["attempts"]=counts.get(1,0)+counts.get(2,0)

    def page_details(self, offset, count, kind):
        with closing(self.connection()) as db:
            scope={"redirects":"(q.state=3 OR (q.state=2 AND r.kind='redirect'))",
                   "failed":"q.state=2 AND coalesce(r.kind,'')<>'redirect'",
                   "pending":"q.state=0"}.get(kind)
            if not scope or self.temp:
                return dict(total=0, items=[])
            query=" FROM page_queue q LEFT JOIN page_outcomes r USING(url) WHERE "+scope
            total=db.execute("SELECT COUNT(*)"+query).fetchone()[0]
            rows=db.execute("SELECT q.url, q.state, r.detail, r.destination"+query+
                            " ORDER BY q.rowid LIMIT ? OFFSET ?",(count,offset))
            return dict(total=total,items=[dict(row) for row in rows])

    def restore(self, data: dict, logs: list, review: bool = False):
        """Reconcile a saved snapshot with committed SQLite records, without starting."""
        if self.temp or self.active():
            raise ValueError("Restore requires an inactive saved job.")
        with self.lock, closing(sqlite3.connect(self.database)) as db:
            self.data.update({k:v for k,v in data.items() if k in self.data})
            self.logs = deque(list(logs)[:150], maxlen=150)
            count, size = db.execute("SELECT count(*),coalesce(sum(bytes),0) FROM photos").fetchone()
            pages = db.execute("SELECT count(*) FROM pages").fetchone()[0]
            self.data.update(key=self.key, photos=count, bytes=size, pages=pages)
            self.data["best_score"]=db.execute("SELECT MAX(score) FROM photos").fetchone()[0]
            checkpoint = _Checkpoint(db)
            checkpoint.recover(self.settings, self.data["mapping_done"], self.originals)
            attempted, pending = db.execute("SELECT count(*) FILTER(WHERE state IN (1,2)),"
                                            "count(*) FILTER(WHERE state=0) FROM page_queue").fetchone()
            done, queued = db.execute("SELECT count(*) FILTER(WHERE state IN (1,2)),"
                                      "count(*) FILTER(WHERE state=0) FROM image_queue").fetchone()
            cap = self.settings["max_images"]
            total = min(cap, done + queued) if cap else done + queued
            mapped = bool(attempted and not pending or cap and total >= cap or
                          self.settings["max_pages"] and attempted >= self.settings["max_pages"])
            self.data.update(attempts=attempted, requests=done, discovered=max(1,attempted+pending),
                             image_total=max(total,done), image_done=done, mapping_done=mapped)
            self._page_totals(db)
            if (self.data["best_score"] or 0)>=90 and not self.data["extended"] and not review:
                self.data.update(phase="found",found=True)
            if review:
                row = db.execute("SELECT value FROM progress WHERE name='review'").fetchone()
                reviewed = (db.execute("SELECT count(*) FROM photos WHERE id<=?",row).fetchone()[0]
                            if row else 0)
                self.data.update(review=reviewed, image_total=count, image_done=reviewed, mapping_done=True)
            if self.settings.get("auto_backoff"):
                if self.data["retry_at"] and not self.data["retry_hosts"]:
                    host = self.data["retry_host"] or urlsplit(self.settings["url"]).hostname
                    self.data["retry_host"] = host.lower().removeprefix("www.")
                    self.data["retry_hosts"] = {self.data["retry_host"]: [
                        self.data["retry_at"], self.data["retry_status"] or 429,
                        self.data["retry_count"] or 1]}
                restore_cooldowns(self.data["retry_hosts"])
            self.restored = True

    def on_retry(self, host, deadline, status, count):
        """Publish host deadlines without touching SQLite from a fetch thread."""
        with self.lock:
            hosts = self.data["retry_hosts"].copy()
            old = hosts.get(host)
            if deadline:
                hosts[host] = [deadline, status, count]
                if not old or old[2] != count:
                    seconds = max(0, math.ceil(deadline - time.time()))
                    self.logs.appendleft(f"{host} returned HTTP {status}. Waiting {seconds:,} seconds before retrying.")
            elif old:
                del hosts[host]
                self.logs.appendleft(f"Cooldown ended for {host}. Continuing at a reduced rate.")
            else:
                return

            if hosts:
                active, (until, code, rounds) = min(hosts.items(), key=lambda entry: entry[1][0])
            else:
                active, until, code, rounds = "", 0, 0, 0
            self.data.update(retry_hosts=hosts, retry_at=until, retry_host=active,
                             retry_status=code, retry_count=rounds)

    def snapshot(self):
        with self.lock:
            now = self.control.clock()
            while self.arrivals and self.arrivals[0] < now - 60:
                self.arrivals.popleft()
            phase = self.data["phase"]
            running = self.active()
            paused = running and not self.control.gate.is_set()
            deadline = self.data["retry_at"]
            seconds = max(0, math.ceil(deadline - time.time())) if deadline else 0
            cooling = bool(running and phase == "scanning" and seconds and not self.control.cancel.is_set())
            remaining = max(0, self.data["image_total"] - self.data["image_done"])


            span = min(60, max(1.0, now - self.rate_start))
            rate = len(self.arrivals) * 60 / span
            eta = None
            if phase == "complete":
                eta = 0
            elif (running and phase in ("scanning", "review") and not paused and not cooling
                  and not self.control.cancel.is_set() and remaining and rate):
                eta = math.ceil(remaining * 60 / rate)
            return dict(self.data, log=list(self.logs), running=running,
                        workers=self.workers, delay=self.delay, rate=round(rate),
                        cooling_down=cooling, retry_seconds=seconds,
                        paused=paused, image_remaining=remaining, eta_seconds=eta,
                        eta_estimate=not self.data["mapping_done"] and phase == "scanning")

    def finished_image(self):
        with self.lock:
            now = self.control.clock()
            self.data["image_done"] += 1
            self.arrivals.append(now)
            while self.arrivals and self.arrivals[0] < now - 60:
                self.arrivals.popleft()

    def speed(self):
        with self.lock:
            return self.workers, self.delay

    def tune(self, workers, delay):
        with self.lock:
            self.workers, self.delay = workers, delay
            self.logs.appendleft(f"Download settings changed to {workers} workers, "
                                 f"{delay:g} s between request starts.")

    def active(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, review=False, resume=False):
        if self.active():
            raise ValueError("A task is already running.")
        if resume and not self.temp and not self.restored:
            self.restore(self.data, self.logs, review)
        self.restored = False
        self.control = Control()
        with self.lock:
            self.arrivals.clear()
            self.rate_start = self.control.clock()
            self.image_source = ""
            self.data.update(phase="review" if review else "scanning", error="", reason="",
                             current="", current_page="", checking_hosts=0, matched=self.reference is not None)
            if not resume:
                self.data.update(image_total=self.data["photos"] if review else 0,
                                 image_done=0, mapping_done=review, review=0,best_score=None,found=False,extended=False)
        self.thread = threading.Thread(target=self._work, args=(review,resume), daemon=True)
        self.thread.start()

    def report(self, kind, message):
        with self.lock:
            if kind=="landing":
                self.settings["url"]=self.data["url"]=message
            elif kind == "discovered":
                self.data["discovered"] = max(self.data["discovered"], int(message))
            elif kind == "image_total":
                self.data["image_total"] = int(message)
            elif kind == "checking_hosts":
                self.data["checking_hosts"] = int(message)
            elif kind in ("page_merged","page_redirects","page_failed"):
                self.data[kind] += 1
            elif kind == "image_source":
                self.image_source = message
            elif kind == "image_done":
                self.finished_image()
            elif kind == "skip_silent":
                self.data["skipped"] += 1
            elif kind == "mapping_done":
                self.data["mapping_done"] = message == "1"
            elif kind == "reused":
                return
            elif kind in ("image", "page"):
                self.data["requests" if kind == "image" else "attempts"] += 1
                self.data["current"] = message
                self.data["current_page"] = self.image_source if kind == "image" else message
            else:
                if kind == "skip":
                    self.data["skipped"] += 1
                elif "limit reached" in message.lower():
                    self.data["reason"] = message
                else:
                    self.data["current"] = message
                self.logs.appendleft(message[:600])

    def _work(self, review, resume):
        try:
            matcher = Matcher(self.reference) if self.reference is not None else None
            with closing(sqlite3.connect(self.database)) as db:
                db.execute("PRAGMA synchronous=NORMAL")
                db.execute("CREATE INDEX IF NOT EXISTS family_idx ON photos(family,score DESC, width*height DESC,id)")
                if review:
                    self._review(db, matcher, resume)
                else:
                    try:
                        self._scan(db, matcher)
                    finally:
                        if not self.temp:
                            self._page_totals(db)
            with self.lock:
                self.data["phase"] = "found" if self.data["found"] and not self.data["extended"] else "stopped" if self.control.cancel.is_set() else "complete"
        except Exception as exc:
            with self.lock:
                self.data.update(phase="failed", error=str(exc)[:600] or type(exc).__name__)
        finally:
            self.control.resume()

    def _scan(self, db, matcher):
        checkpoint = None if self.temp else _Checkpoint(db)
        known_pages = {r[0] for r in db.execute("SELECT url FROM pages")}
        existing = dict(db.execute("SELECT a.url,a.target FROM aliases a JOIN photos p ON p.url=a.target"))
        hashes, by_size = {}, {}
        if existing:
            query = ("SELECT id,ext,url,bytes,digest FROM photos LEFT JOIN digests USING(url)"
                     if checkpoint else "SELECT id,ext,url,bytes,NULL FROM photos")
            reused = 0
            for number, ext, url, size, digest in db.execute(query):
                if self.control.is_set():
                    return
                reused += 1
                if digest is None:
                    by_size.setdefault(size, []).append((number, ext, url))
                else:
                    hashes[digest] = url
            with self.lock:
                self.data["reused"] = reused
            self.report("status", f"Reusing {reused:,} saved images and checking for new links.")

        def load_digests(size):


            rows = by_size.pop(size, None)
            if not rows:
                return {}
            found = {}
            updates = []
            for number, ext, url in rows:
                if self.control.is_set():
                    break
                try:
                    with (self.root / f"{number}.{ext}").open("rb") as file:
                        digest = hashlib.file_digest(file, "sha256").digest()
                except OSError as exc:
                    self.report("skip", f"Could not check the saved image ({exc}) - {url}")
                    continue
                found[digest] = url
                updates.append((url, digest))
            if checkpoint and updates:
                with db:
                    db.executemany("INSERT OR REPLACE INTO digests VALUES(?,?)", updates)
            return found

        def graph(page, links, images):
            with db:
                if checkpoint and page in known_pages:


                    previous = db.execute("SELECT images FROM pages WHERE url=?", (page,)).fetchone()
                    if previous:
                        seen = set(images)
                        images = images + [u for u in json.loads(previous[0]) if u not in seen]
                    db.execute("DELETE FROM browser_sources WHERE page=?", (page,))
                db.execute("INSERT INTO pages(url,links,images,link_count,image_count) "
                           "VALUES(?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET links=excluded.links,"
                           "images=excluded.images,link_count=excluded.link_count,image_count=excluded.image_count",
                           (page, json.dumps(links), json.dumps(images),
                                                  len(links), len(images)))
                db.executemany("INSERT OR IGNORE INTO occurrences(page,url) VALUES(?,?)",
                               ((page, url) for url in images))
                if checkpoint:
                    checkpoint.commit_page()
            known_pages.add(page)
            with self.lock:
                self.data["pages"] = len(known_pages)

        def alias(original, resolved):
            with db:
                db.execute("INSERT OR REPLACE INTO aliases VALUES(?,?)", (original, resolved))

        def progress(kind, message):
            if checkpoint and kind in ("image_done", "image_merged"):
                with db:
                    checkpoint.finish(message, 2 if kind == "image_done" else 3)
            if kind != "image_merged":
                self.report(kind, message)

        def persist(item, future):


            try:
                save_comparison(item, future)
            finally:
                self.finished_image()

        def save_comparison(item, future):
            try:
                ext, width, height, values, preview = future.result()
            except Exception as exc:
                reason = str(exc).split(" <_io")[0][:140] or "Unsupported image"
                self.report("skip", f"{reason} - {item.url}")
                if checkpoint:
                    with db:
                        checkpoint.finish(item.requested_url, 2, item.url)
                return
            if shutil.disk_usage(self.root).free < getattr(self,"reserve",2) * 1024**3:
                self.control.stop()
                raise RuntimeError("Storage reserve reached. Export the partial results.")
            with db:
                cur = db.execute("INSERT OR IGNORE INTO photos(url,page,ext,width,height,bytes,"
                                 "family,score,method,box) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                 (item.url, item.page_url, ext, width, height, len(item.data),
                                  variant_key(item.url), *values))
                if checkpoint:
                    checkpoint.finish(item.requested_url, 1, item.url)
                if not cur.rowcount:
                    return
                number = cur.lastrowid
                (self.root / f"{number}.{ext}").write_bytes(item.data)
                (self.root / f"{number}.thumb").write_bytes(preview)
                db.executemany("INSERT OR REPLACE INTO aliases VALUES(?,?)",
                               [(item.url, item.url), (item.requested_url or item.url, item.url)])
                if checkpoint:
                    db.execute("INSERT OR REPLACE INTO digests VALUES(?,?)",
                               (item.url, hashlib.sha256(item.data).digest()))
            with self.lock:
                if self._families is not None:
                    self._families.add(variant_key(item.url))
                if self._formats is not None:
                    self._formats.add(ext)
                self.data["photos"] += 1
                self.data["bytes"] += len(item.data)
                if values[0] is not None:
                    self.data["best_score"]=max(values[0],self.data["best_score"] or 0)
                    if values[0]>=90 and not self.temp:
                        self.data["found"]=True
                        if not self.data["extended"]:
                            self.control.stop()

        stream = crawl(**self.settings, stop=self.control, report=progress, graph=graph,
                       aliases=alias, speed=self.speed, existing=existing, cached_hashes=hashes,
                       checkpoint=checkpoint, suspend_on_limit=True,
                       on_retry=self.on_retry,
                       load_digests=load_digests if by_size else None,
                       prioritize=largest_variants if self.originals else None)
        pending = deque()

        with ThreadPoolExecutor(2, thread_name_prefix="compare") as pool, closing(stream):
            try:
                for item in stream:
                    pending.append((item, pool.submit(analyze, item.data, matcher)))
                    while pending and (len(pending) >= 3 or pending[0][1].done()):
                        persist(*pending.popleft())
                    if self.control.is_set():
                        break
            finally:
                while pending:
                    persist(*pending.popleft())

    def _review(self, db, matcher, resume):

        cursor = (db.execute("SELECT value FROM progress WHERE name='review'").fetchone()
                  if resume and not self.temp else None)
        if cursor is None:
            with db:
                db.execute("UPDATE photos SET score=NULL,method='',box='null'")
                if not self.temp:
                    db.execute("INSERT OR REPLACE INTO progress VALUES('review',0)")
        rows = db.execute("SELECT id,url,ext,page FROM photos ORDER BY id").fetchall()
        with self.lock:
            self.data["image_total"] = len(rows)
        for i, url, ext, page in rows:
            if cursor and i <= cursor[0]:
                continue
            if self.control.is_set():
                return
            with self.lock:
                self.data.update(current=url, current_page=page or "")
            try:
                img = decode(self.root / f"{i}.{ext}")[0]
                score, method, box = match_values(matcher, img)
                with db:
                    db.execute("UPDATE photos SET score=?,method=?,box=? WHERE id=?",
                               (score, method, box, i))
                    if not self.temp:
                        db.execute("UPDATE progress SET value=? WHERE name='review'",(i,))
                if score is not None:
                    with self.lock:
                        self.data["best_score"]=max(score,self.data["best_score"] or 0)
                        if score>=90 and not self.temp:
                            self.data["found"]=True
                            if not self.data["extended"]:
                                self.control.stop()
            except Exception as exc:
                self.report("skip", f"Could not compare {url} ({exc})")
                if not self.temp:
                    with db:
                        db.execute("UPDATE progress SET value=? WHERE name='review'",(i,))
            with self.lock:
                self.data["review"] += 1
                self.finished_image()

    def connection(self):
        db = sqlite3.connect(self.database)
        db.row_factory = sqlite3.Row
        return db

    def photos(self, offset, count, grouping, page, search, ext):
        where = ["1=1"]
        args = []
        if page:
            where.append("url IN (SELECT target FROM occurrences JOIN aliases USING(url) WHERE page=?)")
            args.append(page)
        if search:
            where.append("(instr(lower(url),?) OR instr(lower(page),?))")
            args.extend([search.lower(), search.lower()])
        if ext:
            where.append("ext=?")
            args.append(ext)
        group = ("row_number() OVER (PARTITION BY family ORDER BY score DESC, width*height DESC,id)"
                 if grouping else "1")
        sql = f"SELECT * FROM (SELECT *,{group} AS seq FROM photos WHERE {' AND '.join(where)}) WHERE seq=1"
        with closing(self.connection()) as db:
            if grouping and not args:


                sql = ("SELECT p.*,1 AS seq FROM photos p WHERE p.id=(SELECT id FROM photos"
                       " WHERE family=p.family ORDER BY score DESC,width*height DESC,id LIMIT 1)")
            if grouping and not args:


                with self.lock:
                    if self._families is None:
                        self._families={r[0] for r in db.execute("SELECT DISTINCT family FROM photos INDEXED BY family_idx")}
                    total=len(self._families)
            elif not args:
                total=db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
            else:
                count_expr = "DISTINCT family" if grouping else "*"
                total = db.execute(f"SELECT count({count_expr}) FROM photos WHERE {' AND '.join(where)}",
                                   args).fetchone()[0]
            rows = db.execute(sql + " ORDER BY score DESC, id LIMIT ? OFFSET ?", args+[count, offset])
            data = [dict(row) for row in rows]
            with self.lock:
                if self._formats is None:
                    self._formats={row[0] for row in db.execute("SELECT DISTINCT ext FROM photos")}
                formats=sorted(self._formats)
        for item in data:
            item["box"] = json.loads(item["box"])
            del item["family"], item["seq"]
        return dict(total=total, items=data, formats=formats)

    def photo(self, number):
        with closing(self.connection()) as db:
            photo = db.execute("SELECT * FROM photos WHERE id=?", (number,)).fetchone()
            if photo is None:
                raise LookupError("Image is unavailable.")
            result = dict(photo)
            result["box"] = json.loads(result["box"])
            query = ("SELECT DISTINCT page FROM aliases JOIN occurrences USING(url) "
                     "WHERE target=? ORDER BY page")
            result["pages"] = [row[0] for row in db.execute(query, (result["url"],))]
            return result

    def pages(self, offset, count, search):
        with closing(self.connection()) as db:
            query = " FROM pages" + (" WHERE instr(lower(url),?)" if search else "")
            args = (search.lower(),) if search else ()
            total = db.execute("SELECT count(*)"+query, args).fetchone()[0]
            rows = db.execute("SELECT url,image_count,link_count"+query+" ORDER BY id LIMIT ? OFFSET ?",
                              (*args, count, offset))
            return dict(total=total, items=[dict(row) for row in rows])

    def network(self, full=False):
        with closing(self.connection()) as db:
            if full:

                db.execute("BEGIN")
                nodes = [[url, count, []] for url, count in
                         db.execute("SELECT url,image_count FROM pages ORDER BY id")]
                indices = {node[0]: i for i, node in enumerate(nodes)}
                for node, (links,) in zip(nodes, db.execute("SELECT links FROM pages ORDER BY id")):
                    node[2] = [indices[dest] for dest in json.loads(links) if dest in indices]
                return {"nodes": nodes}
            records = db.execute("SELECT url,links,image_count FROM pages ORDER BY id LIMIT 300").fetchall()
        urls = {row[0] for row in records}
        return [dict(url=url, links=[dest for dest in json.loads(links) if dest in urls], images=count)
                for url, links, count in records]

    def sitemap(self):
        yield b'{"start":' + json.dumps(self.settings["url"]).encode() + b',"pages":['
        with closing(self.connection()) as db:
            for n, (page, links, images) in enumerate(db.execute("SELECT url,links,images FROM pages")):
                record = ('{"url":'+json.dumps(page)+',"links":'+links+',"images":'+images+'}')
                yield (("," if n else "") + record).encode()
        yield b"]}"

    def csv(self):
        out = io.StringIO(newline="")
        write = csv.writer(out).writerow
        write(["Rank", "Score (0-100)", "Source page", "Image URL", "Width", "Height",
               "Comparison", "Matched box (left top right bottom)", "ZIP filename"])
        yield out.getvalue().encode("utf-8-sig")
        with closing(self.connection()) as db:
            for rank, row in enumerate(db.execute("SELECT * FROM photos ORDER BY score DESC,id"), start=1):
                out.seek(0)
                out.truncate(0)
                write([rank, row["score"], row["page"], row["url"], row["width"], row["height"],
                       row["method"], " ".join(map(str, json.loads(row["box"]) or ())),
                       f"images/{row['id']:06d}.{row['ext']}"])
                yield out.getvalue().encode()

    def archive(self):

        sink = _ZipSink()
        with zipfile.ZipFile(sink, "w", allowZip64=True) as archive:
            for name, stream in (("matches.csv", self.csv()), ("site-map.json", self.sitemap())):
                with archive.open(name, "w", force_zip64=True) as output:
                    for part in stream:
                        output.write(part)
                        if len(sink.buffer) >= 131072:
                            yield sink.drain()
                yield sink.drain()
            with closing(self.connection()) as db:
                for number, ext in db.execute("SELECT id,ext FROM photos ORDER BY id"):
                    filename = self.root / f"{number}.{ext}"
                    with archive.open(f"images/{number:06d}.{ext}", "w") as output, filename.open("rb") as src:
                        while chunk := src.read(262144):
                            output.write(chunk)
                            yield sink.drain()
                    yield sink.drain()
        yield sink.drain()


class _ZipSink:
    def __init__(self):
        self.buffer = bytearray()

    def write(self, data):
        self.buffer.extend(data)
        return len(data)

    def drain(self):
        payload = bytes(self.buffer)
        self.buffer.clear()
        return payload

    def flush(self):
        pass
