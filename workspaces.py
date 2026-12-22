"""Independent local searches. SQLite owns the queue, JSON holds the UI and task settings."""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from PIL import Image
from engine import Job

ID = re.compile(r"FrameScout-[A-Za-z0-9_-]{6,45}")

def default_store():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else Path.home()/".local"/"share") / "FrameScout" / "Searches"

def atomic(path, data):
    tmp = path.with_suffix(path.suffix + ".next")
    with tmp.open("wb") as target:
        if isinstance(data, Image.Image):
            data.save(target, "PNG", compress_level=1)
        else:
            target.write(json.dumps(data, ensure_ascii=True).encode("utf-8"))
        target.flush()
        os.fsync(target.fileno())
    tmp.replace(path)

def _load_image(path):
    with Image.open(path) as src:
        return src.convert("RGB")

def recover_asset_queue(job, snapshot):
    """Apply a local, search-specific list of verified asset host repairs once.

    Only requeue unresolved records from the existing database. Successful
    originals and aliases remain untouched, and policy checks still run.
    """
    file=job.root/"asset-recovery.json"
    if not file.is_file() or not job.settings.get("external_images"):
        return
    plan=json.loads(file.read_text(encoding="utf-8"))
    if plan.get("id")!=job.key or plan.get("url")!=job.settings["url"]:
        return
    hosts=set(plan["hosts"])
    with closing(job.connection()) as db,db:
        found=db.execute("SELECT value FROM progress WHERE name='repaired_assets_v1'").fetchone()
        if found:
            count=found[0]
        else:
            unresolved=db.execute("SELECT q.url FROM image_queue q WHERE q.state=2 AND "
                                  "NOT EXISTS (SELECT 1 FROM aliases a WHERE a.url=q.url) AND "
                                  "NOT EXISTS (SELECT 1 FROM photos p WHERE p.url=q.url)")
            pending=[(url,) for url, in unresolved if urlsplit(url).hostname in hosts]
            count=len(pending)
            db.executemany("UPDATE image_queue SET state=0 WHERE state=2 AND url=?",pending)
            db.execute("INSERT INTO progress VALUES('repaired_assets_v1',?)",(count,))
    if count:
        note=f"Restored {count:,} unresolved image URLs after correcting asset host checks."
        if note not in snapshot.setdefault("log",[]):
            snapshot["log"].insert(0,note)
            snapshot["skipped"]=max(0,snapshot.get("skipped",0)-count)
        if snapshot.get("phase")=="complete":
            snapshot["phase"]="suspended"

class StoreLock:
    """Let another launcher reopen the active server instead of starting a second writer."""
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.mkdir(exist_ok=True, parents=True)
        self.lock = (self.path/".lock").open("a+b")
        if not self.lock.tell():
            self.lock.write(b"0")
            self.lock.flush()
        self.lock.seek(0)
        self.endpoint = self.path / ".port"
        self.owner = False

    def __enter__(self):
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
            self.owner = True
            self.endpoint.unlink(missing_ok=True)
        except OSError:
            if self.owner:
                self.lock.close()
                raise
        return self

    def __exit__(self, *exc):
        try:
            if self.owner:
                self.endpoint.unlink(missing_ok=True)
        finally:
            self.lock.close()

class Library:
    def __init__(self, path, create_state):
        self.root = Path(path).resolve()
        self.root.mkdir(exist_ok=True, parents=True)
        self.create_state = create_state
        self.lock = threading.RLock()
        self.shutdown = threading.Event()
        self.items = {}
        self.default = None
        for file in self.root.glob("FrameScout-*/workspace.json"):
            try:
                if not ID.fullmatch(file.parent.name) or file.parent.resolve().parent != self.root:
                    continue
                state = self.load(file)
                self.items[state.workspace] = state
            except Exception:
                logging.exception("Could not load saved search %s. The data was left intact.",file.parent)
        if self.items:
            self.default = max(self.items.values(),key=lambda x:x.created)

    def bind(self, state, root, created=None):
        state.workspace, state.root = root.name, root
        state.shutdown = self.shutdown
        state.created = created or time.time_ns()
        state.reviewing = False
        state.saved_phase = None
        state.last_write = 0
        return state

    def new(self, url="", reference=None):
        with self.lock:
            folder = self.root/("FrameScout-"+secrets.token_hex(8))
            folder.mkdir()
            state = self.bind(self.create_state(url),folder)
            if reference:
                state.load(reference)
            self.save(state,image=True)
            self.items[state.workspace] = state
            self.default = state
            return state

    def load(self, file):
        record = json.loads(file.read_text(encoding="utf-8"))
        state = self.bind(self.create_state(record["url"]),file.parent,record["created"])
        if record.get("image"):
            state.image = _load_image(state.root/"reference.png")
            state.crop, state.suggestion = record.get("crop"),record.get("face")
        if record.get("settings"):
            if not (state.root/"index.sqlite").is_file():
                raise ValueError("Missing database")
            state.reviewing = record.get("reviewing",False)
            query = _load_image(state.root/"query.png") if record["query"] else None
            job = Job(dict(record["settings"],auto_backoff=True),query,root=state.root)
            snap = record["snapshot"]
            if snap.get("phase") not in ("failed","complete","stopped","found"):
                snap["phase"]="suspended"
            if not state.reviewing:
                recover_asset_queue(job,snap)
            with closing(job.connection()) as db:
                if db.execute("SELECT value FROM progress WHERE name='browser_pending'").fetchone():
                    state.reviewing=False
                    snap.update(phase="suspended",error="",reason="",review=0)
            job.restore(snap,snap.get("log",[]),state.reviewing)
            state.job = job
            state.saved_phase = job.data["phase"]
            if snap["phase"]=="suspended" or (state.root/"asset-recovery.json").exists():
                self.save(state)
                (state.root/"asset-recovery.json").unlink(missing_ok=True)
                with closing(job.connection()) as db,db:
                    db.execute("DELETE FROM progress WHERE name='browser_pending'")
        return state

    def save(self, state, image=False, query=False):
        with state.lock:
            job = state.job
            record = dict(url=state.url,created=state.created,face=state.suggestion,
                          crop=state.crop,image=state.image is not None,reviewing=state.reviewing)
            if image and state.image is not None:
                atomic(state.root/"reference.png",state.image)
            if job:
                snap = job.snapshot()
                state.url=record["url"]=snap["url"]
                if query and job.reference is not None:
                    atomic(state.root/"query.png",job.reference)
                record.update(query=job.reference is not None,snapshot=snap,
                              settings=dict(job.settings,originals=job.originals))
                record["settings"].update(workers=snap["workers"],delay=snap["delay"])
            atomic(state.root/"workspace.json",record)
            state.last_write=time.monotonic()
            state.saved_phase=record.get("snapshot",{}).get("phase")
            if image and state.image is None:
                (state.root/"reference.png").unlink(missing_ok=True)

    def clear(self,state):
        with state.lock:
            if state.job and state.job.active():
                raise ValueError("Stop this search before deleting it.")
            root = state.root
            if (not ID.fullmatch(root.name) or root.resolve()!=root or
                    root.parent != self.root or root.name!=state.workspace):
                raise ValueError("Invalid search directory.")
            removed=self.root/(".cleared-"+secrets.token_hex(10))
            root.rename(removed)
            root.mkdir()
            state.job=state.image=state.crop=state.suggestion=None
            state.reviewing=False
            state.url=""
            self.save(state)
            shutil.rmtree(removed)

    def delete(self, state, expected=None):
        """Detach one idle workspace atomically before removing its cached files."""
        with self.lock, state.lock:
            key, root = state.workspace, state.root
            if self.items.get(key) is not state:
                raise RuntimeError("This search is no longer available.")
            if state.job and state.job.active():
                raise RuntimeError("Stop this search before deleting it. A paused scan can still be running.")
            if expected is not None:
                facts = dict(url=state.url, has_job=state.job is not None,
                             photos=state.job.data["photos"] if state.job else 0)
                if any(expected.get(k,v) != v for k,v in facts.items()):
                    raise RuntimeError("This search changed. Reopen the search list and check it before deleting.")

            if (not ID.fullmatch(key) or root != self.root/key or root.is_symlink()
                    or root.resolve(strict=True) != root or not (root/"workspace.json").is_file()):
                raise ValueError("Invalid search directory.")
            removed = self.root/(".deleting-"+secrets.token_hex(16))
            root.rename(removed)
            try:
                if len(self.items) == 1:
                    self.new()
            except Exception:
                removed.rename(root)
                raise
            del self.items[key]
            if self.default is state:
                self.default = max(self.items.values(), key=lambda s:s.created)
            fallback = self.default.workspace
            state.job = state.image = state.crop = state.suggestion = None


        try:
            shutil.rmtree(removed)
        except OSError:
            logging.exception("Could not remove all files in %s",removed)
            return fallback, f"Search removed, but some files could not be deleted from {removed}."
        return fallback, ""

    def states(self):
        with self.lock:
            return sorted(self.items.values(),key=lambda x:-x.created)

    @staticmethod
    def status(state):
        job = state.job
        if not job:
            return dict(phase="idle",paused=False,running=False,resumable=False,rate=0)
        snap=job.snapshot()
        resumable=not snap["running"] and snap["phase"]!="complete"
        snap.update(resumable=resumable,paused=snap["paused"] or resumable)
        return snap

    def summary(self):
        rows=[]
        for state in self.states():
            with state.lock:
                s=self.status(state)
                rows.append(dict(id=state.workspace,url=state.url,size=state.image.size if state.image else None,
                                 photos=s.get("photos",0),best_score=s.get("best_score"),phase=s["phase"],paused=s["paused"],running=s["running"],
                                 resumable=s["resumable"],cooling_down=s.get("cooling_down",False),
                                 has_job=state.job is not None,legacy=False))
        return dict(items=rows,path=str(self.root))

    def flush(self, force=False):
        for state in self.states():
            with state.lock:
                j=state.job
                if j and (force or state.saved_phase!=j.data["phase"] or
                          j.active() and time.monotonic()-state.last_write>5):
                    try:
                        self.save(state)
                    except OSError:
                        logging.exception("Cannot save progress.")
                        j.control.pause()
                        with j.lock:
                            j.data["error"]="Cannot save progress. Check disk space before resuming."

    def close(self):
        self.shutdown.set()
        jobs=[s.job for s in self.states() if s.job and s.job.active()]
        for job in jobs:
            job.control.stop()
        for job in jobs:
            job.thread.join()
        self.flush(True)
