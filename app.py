"""Sift web application. Only listens on this computer."""
from __future__ import annotations

import argparse
import os,subprocess,shutil,json
import media_files
from workspaces import atomic

def desktop(url):
    for base in ("ProgramFiles(x86)","ProgramFiles","LOCALAPPDATA"):
        for browser in ("Microsoft/Edge/Application/msedge.exe","Google/Chrome/Application/chrome.exe"):
            path=Path(os.environ.get(base,"C:/Program Files"))/browser
            if path.is_file():
                subprocess.Popen([str(path),"--app="+url,"--window-size=1440,960"])
                return
    webbrowser.open(url)

import io
import logging
import math
import threading
import time
import webbrowser
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file, redirect, g
from werkzeug.local import LocalProxy
from waitress import create_server
from werkzeug.exceptions import HTTPException

from crawler import normalize_url
from engine import Job, jpeg
from matcher import suggest_crop
from media_files import decode, validate_reference
from workspaces import Library, StoreLock, default_store
from browser_import import PUBLIC_ROUTES,connect

SAMPLE_SITE = "https://example.org/"
MAX_BODY = 24 * 1024**2


def speed_settings(body):
    workers = int(body.get("workers", 5))
    delay = float(body.get("delay", 0.12))
    if not 1 <= workers <= 8 or not math.isfinite(delay) or not 0.1 <= delay <= 30:
        abort(400, "Choose 1 to 8 downloads and 0.1 to 30 seconds between request starts.")
    return workers, delay


class State:
    def __init__(self, url=SAMPLE_SITE):
        self.url = url
        self.image = None
        self.suggestion = None
        self.crop = None
        self.job = None
        self.lock = threading.RLock()
        self.shutdown = threading.Event()

    def load(self, source):
        image = decode(source)[0]
        validate_reference(image)
        suggestion = suggest_crop(image)
        self.image, self.suggestion, self.crop = image, suggestion, None

    def info(self):
        return dict(url=self.url, size=self.image.size if self.image else None,
                    face=self.suggestion, crop=self.crop)

    def reference(self):
        if self.image is None:
            return None
        return self.image.crop(self.crop) if self.crop else self.image


def create_app(state=None, library=None):
    state = LocalProxy(lambda: g.search) if library else (state or State())
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=MAX_BODY, TRUSTED_HOSTS=["127.0.0.1"])

    @app.url_value_preprocessor
    def select_workspace(endpoint, args):
        if library and endpoint not in (None, "static", "searches","pair") and endpoint not in PUBLIC_ROUTES:
            key = args.pop("workspace", None) if args else None
            g.search = library.items.get(key) if key else library.default
            if not g.search:
                abort(404,"Saved search not found.")

    @app.before_request
    def local_only():
        if request.host.split(":")[0] != "127.0.0.1":
            abort(403)
        if request.endpoint in PUBLIC_ROUTES and library:
            return
        if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            if not (request.endpoint == "home" and request.method == "GET"):
                abort(403)
        if request.method == "POST":
            if request.headers.get("X-FrameScout") != "1":
                abort(403)
            if request.origin and request.origin != request.host_url.rstrip("/"):
                abort(403)

    @app.after_request
    def headers(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                       "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
                                       "form-action 'self'; img-src 'self' blob: data:",
        })
        return response

    @app.errorhandler(Exception)
    def error(exc):
        if isinstance(exc, HTTPException):
            return jsonify(error=exc.description), exc.code
        if isinstance(exc, (ValueError, KeyError, TypeError, LookupError, OSError)):
            return jsonify(error=str(exc)[:400]), 400
        logging.exception("Request failed")
        return jsonify(error="Could not process this request. Check the server window."), 500

    @app.get("/")
    def home():
        if library and request.path == "/":
            return redirect("/w/"+state.workspace+"/")
        return app.send_static_file("index.html")

    @app.route("/api/workspaces",methods=["GET","POST"])
    def searches():
        if not library:
            abort(404)
        if request.method=="POST":
            target=library.new()
            return jsonify(id=target.workspace)
        return jsonify(library.summary())

    prefs=dict(quality=86,reserve=2,workers=5,delay=0.12,originals=False)
    if library:
        prefpath=library.root/"preferences.json"
        if prefpath.exists():
            prefs.update(json.loads(prefpath.read_text()))
        def apply_prefs():
            media_files.preview_quality=prefs["quality"]
            Job.reserve=prefs["reserve"]
        apply_prefs()
    @app.route("/api/preferences",methods=["GET","POST"])
    def preferences():
        if not library:
            abort(404)
        if request.method=="POST":
            body=request.get_json()
            w,d=speed_settings(body)
            q,r=int(body["quality"]),int(body["reserve"])
            if not (35<=q<=95 and 2<=r<=500):
                abort(400,"Choose quality 35 to 95 and reserve 2 to 500 GiB.")
            with library.lock:
                prefs.update(quality=q,reserve=r,workers=w,delay=d,originals=bool(body["originals"]))
                atomic(prefpath,prefs)
                apply_prefs()
        items=[dict(id=s.workspace,url=s.url,bytes=s.job.snapshot()["bytes"] if s.job else 0) for s in library.states()]
        disk=shutil.disk_usage(library.root)
        return jsonify(prefs=prefs,items=items,free=disk.free,total=disk.total,path=str(library.root))

    measuring = threading.Lock()

    @app.post("/api/storage")
    def storage():
        if not library:
            abort(404)
        if not measuring.acquire(blocking=False):
            abort(409, "Storage measurement already in progress.")
        try:
            totals = {}
            partial = False
            for search in library.states():
                size = 0
                try:
                    if search.root.resolve().parent != library.root:
                        partial = True
                        continue
                    with os.scandir(search.root) as files:
                        for item in files:
                            if item.is_file(follow_symlinks=False):
                                size += item.stat(follow_symlinks=False).st_size
                except OSError:
                    partial = True
                totals[search.workspace] = size
            return jsonify(sizes=totals,partial=partial)
        finally:
            measuring.release()

    @app.get("/api/info")
    def info():
        data=state.info()
        if library:
            data.update(workspace=state.workspace,browser_import=True)
        return jsonify(data)

    @app.get("/api/status")
    def status():
        if library:
            return jsonify(library.status(state))
        job = state.job
        return jsonify(job.snapshot() if job else dict(
            phase="idle", running=False, paused=False, current_page="", image_total=0,
            image_done=0, image_remaining=0, mapping_done=False, eta_seconds=None,
            eta_estimate=False, rate=0))

    def get_job():
        job = state.job
        if not job or request.args.get("key", job.key) != job.key:
            abort(404, "That scan is no longer available.")
        return job

    def idle(allow_suspended=False):
        if state.job and (state.job.active() or library and not allow_suspended and
                          library.status(state)["resumable"]):
            abort(409, "Stop the current scan first.")

    @app.post("/api/reference")
    def reference():
        with state.lock:
            idle()
            try:
                state.load(io.BytesIO(request.get_data()))
            except Exception as exc:
                abort(400, "Could not read the reference. Try a clear photo between 24 px and 32 MP. "
                     + str(exc).split(" <_io")[0][:140])
            if library:
                library.save(state,image=True)
            return jsonify(state.info())

    @app.get("/api/preview")
    def preview():
        source = get_job().reference if "job" in request.args else state.image
        if not source:
            abort(404)
        return Response(jpeg(source), mimetype="image/jpeg")

    @app.post("/api/crop")
    def crop():
        with state.lock:
            idle()
            box = request.get_json().get("box")
            if box is not None:
                if not state.image or not isinstance(box, list) or len(box) != 4:
                    abort(400, "Select a reference first.")
                x, y, r, b = map(int, box)
                if not (0 <= x <= r-24 and 0 <= y <= b-24 and r <= state.image.width and b <= state.image.height):
                    abort(400, "Draw a larger rectangle inside the photo (at least 24 by 24 pixels).")
                box = x, y, r, b
            state.crop = box
            if library:
                library.save(state)
            return jsonify(state.info())

    @app.post("/api/action/<action>")
    def action(action):
        with state.lock:
            job = state.job
            if action == "shutdown":
                if job and not library:
                    job.control.stop()
                state.shutdown.set()
                return jsonify(ok=True)
            if action == "retarget" and library:

                url=normalize_url(request.get_json()["url"])
                target=library.new(url)
                with target.lock:
                    target.image=state.image.copy() if state.image is not None else None
                    target.suggestion,target.crop=state.suggestion,state.crop
                    library.save(target,image=True)
                return jsonify(id=target.workspace)
            if action == "speed":
                job = get_job()
                job.tune(*speed_settings(request.get_json()))
                if library:
                    library.save(state)
                    return jsonify(library.status(state))
                return jsonify(job.snapshot())
            if action in ("stop", "pause", "resume"):
                job=get_job()
                if library and action=="resume" and not job.active():
                    if not library.status(state)["resumable"]:
                        abort(409,"This search has finished.")
                    if job.data["phase"]=="found":
                        job.data["extended"]=True
                    job.start(review=state.reviewing, resume=True)
                else:
                    control=job.control
                    {"pause": control.pause, "resume": control.resume, "stop": control.stop}[action]()
                if library:
                    library.save(state)
                return jsonify(ok=True)
            idle(allow_suspended=action=="clear")
            if action == "remove":
                state.image = state.crop = state.suggestion = None
                if library:
                    library.save(state,image=True)
                return jsonify(state.info())
            if action == "clear":
                if library:
                    library.clear(state)
                else:
                    state.job = None
                return jsonify(ok=True)
            if action == "review":
                job = get_job()
                if state.image is None:
                    abort(400, "Add a reference first.")
                job.reference = state.reference()
                if library:
                    state.reviewing=True
                    job.data["phase"]="review"
                    library.save(state,query=True)
                job.start(review=True)
            elif action == "start":
                if library and job:
                    abort(409,"Use New search to keep this search and start another.")
                body = request.get_json()
                url = normalize_url(body["url"])
                pages = int(body.get("max_pages", 0))
                images = int(body.get("max_images", 0))
                if min(pages, images) < 0:
                    abort(400, "Search limits must be zero or greater.")
                workers, delay = speed_settings(body)
                options = dict(url=url, max_pages=pages, max_images=images,auto_backoff=bool(library),
                               external_images=body.get("external") is True,
                               use_sitemap=body.get("sitemap", True) is True,
                               use_extra_parser=body.get("use_extra_parser", True) is True,
                               originals=body.get("originals") is True,
                               workers=workers, delay=delay)
                job = Job(options, state.reference(),root=state.root) if library else Job(options,state.reference())
                state.job, state.url = job, url
                if library:
                    state.reviewing=False
                    library.save(state,query=True)
                job.start()
            else:
                abort(404)
            if library:
                library.save(state)
                return jsonify(library.status(state))
            return jsonify(job.snapshot())

    @app.get("/api/list/<kind>")
    def listing(kind):
        job = get_job()
        search = request.args.get("search", "")[:400]
        offset = max(0, int(request.args.get("offset", 0)))
        if kind == "outcomes":
            return jsonify(job.page_details(offset, 30, request.args.get("kind")))
        if kind == "pages":
            return jsonify(job.pages(offset, 30, search))
        if kind == "network":
            return jsonify(job.network(full=request.args.get("full") == "1"))
        if kind == "photos":
            return jsonify(job.photos(offset, 36, request.args.get("group") == "1",
                                      request.args.get("page", ""), search, request.args.get("ext", "")))
        abort(404)

    @app.get("/api/photo/<int:number>/<mode>")
    def photo(number, mode):
        job = get_job()
        if mode == "thumb":
            return send_file(job.root / f"{number}.thumb", mimetype="image/jpeg")
        data = job.photo(number)
        file = job.root / f"{number}.{data['ext']}"
        if mode == "info":
            return jsonify(data)
        if mode == "preview":
            return Response(jpeg(decode(file)[0]), mimetype="image/jpeg")
        if mode == "original":
            return send_file(file, as_attachment=True, mimetype="application/octet-stream",
                             download_name=f"photo-{number:06d}.{data['ext']}")
        abort(404)

    @app.get("/api/export/<kind>")
    def export(kind):
        job = get_job()
        if job.active():
            abort(409, "Finish or stop the scan before exporting.")
        outputs = {"map": (job.sitemap, "application/json", "site-map.json"),
                   "csv": (job.csv, "text/csv", "matches.csv"),
                   "zip": (job.archive, "application/zip", "sift.zip")}
        if kind not in outputs:
            abort(404)
        stream, mimetype, filename = outputs[kind]
        return Response(stream(), mimetype=mimetype, headers={
            "Content-Disposition": f'attachment; filename="{filename}"'})
    if library:
        for rule in list(app.url_map.iter_rules()):
            if rule.endpoint not in ("static","searches"):
                app.add_url_rule("/w/<workspace>"+rule.rule,rule.endpoint,
                                 app.view_functions[rule.endpoint],methods=rule.methods)
        connect(app,library)

        @app.post("/w/<workspace>/api/delete")
        def delete_search():

            body = request.get_json()
            if not isinstance(body,dict) or body.get("confirm") != state.workspace:
                abort(400, "Confirm the selected search before deleting it.")
            try:
                fallback, warning = library.delete(state._get_current_object(), body)
            except RuntimeError as exc:
                abort(409, str(exc))
            return jsonify(deleted=body["confirm"], fallback=fallback, warning=warning)
    return app


def main():
    parser = argparse.ArgumentParser(description="Search the images on a public website.")
    parser.add_argument("--url")
    parser.add_argument("--data-dir",type=Path,default=default_store())
    parser.add_argument("--temporary",action="store_true",help="Run one disposable local test session.")
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    url=normalize_url(args.url or SAMPLE_SITE)
    if args.temporary:
        state=State(url)
        if args.reference:
            state.load(args.reference)
        return serve(state,args.port,open_browser=not args.no_browser)
    with StoreLock(args.data_dir) as lock:
        if not lock.owner:
            for _ in range(120):
                if lock.endpoint.exists():
                    port=int(lock.endpoint.read_text())
                    address=f"http://127.0.0.1:{port}/"
                    print("Sift is already running at",address)
                    if not args.no_browser:
                        desktop(address)
                    return
                time.sleep(.25)
            raise RuntimeError("Another instance is opening the saved searches.")
        library=Library(lock.path,State)
        if not library.default or args.reference or args.url:
            library.new(url,args.reference)
        serve(library,args.port,open_browser=not args.no_browser,endpoint=lock.endpoint)


def serve(state, port=8765, open_browser=False,endpoint=None):
    library=state if isinstance(state,Library) else None
    app = create_app(state,library=library)
    options = dict(host="127.0.0.1", threads=6, max_request_body_size=MAX_BODY+1024)
    try:
        server = create_server(app, port=port, **options)
    except OSError:
        server = create_server(app, port=0, **options)
    url = f"http://127.0.0.1:{server.effective_port}/"
    print(f"\n  Sift is running at {url}\n  Keep this window open. Press Ctrl+C to exit.\n", flush=True)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    if endpoint:
        endpoint.write_text(str(server.effective_port))
    if open_browser:
        desktop(url)
    try:
        while thread.is_alive() and not state.shutdown.wait(0.5):
            if library:
                library.flush()
    except KeyboardInterrupt:
        pass
    finally:
        if library:
            library.close()
        elif state.job:
            state.job.control.stop()
            state.job.thread.join(timeout=10)

        if state.shutdown.is_set():
            time.sleep(0.35)
        server.close()
        if not library and state.job and not state.job.active():
            state.job.temp.cleanup()


if __name__ == "__main__":
    main()
