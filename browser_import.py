"""Opt-in extension API. Receive public addresses only, never browser sessions."""
import json
import re
import secrets
from contextlib import closing
from urllib.parse import urlsplit, parse_qsl
from flask import abort, jsonify, request
from crawler import normalize_url, _same_site, _account_or_action

EXT_ORIGIN=re.compile(r"chrome-extension://[a-p]{32}")
PUBLIC_ROUTES={"ext_searches","ext_import"}
PRIVATE_KEYS={"access_token","auth","authorization","sig","signature","token","key-pair-id",
              "x-amz-signature","x-goog-signature","session","sessionid","password","api_key"}

def _address(value):
    if not isinstance(value,str) or not value.lower().startswith(("https://","http://")):
        raise ValueError("Choose a public HTTP or HTTPS address.")
    value=normalize_url(value)
    parts=urlsplit(value)
    if _account_or_action(parts) or any(k.lower() in PRIVATE_KEYS for k,_ in parse_qsl(parts.query)):
        raise ValueError("Links containing account actions or private tokens are not accepted.")
    return value

def _used(state):
    job=state.job
    if state.reviewing and job.settings["max_images"]:


        with closing(job.connection()) as db:
            return db.execute("SELECT COUNT(*) FROM image_queue WHERE state<>3").fetchone()[0]
    return job.data["image_total"]

def _ready(state):
    job=state.job
    return bool(job and not job.active() and (not state.reviewing or job.data["phase"]=="complete")
                and (not job.settings["max_images"] or _used(state)<job.settings["max_images"]))

def _queue(library,state,page,images):
    """Update the source map and queue atomically. No fetching occurs on import."""
    if not _ready(state):
        abort(409,"Choose a saved scan with room in its image limit. Stop a running search before importing.")
    if not isinstance(images,list) or not 1<=len(images)<=500:
        abort(400,"Choose between 1 and 500 images.")
    job=state.job
    host=urlsplit(job.settings["url"]).hostname
    page=_address(page)
    if not _same_site(page,host):
        abort(400,"The open page must belong to this search's website.")
    selected={}
    for raw in images:
        try:
            url=_address(raw)
        except (ValueError,TypeError):
            continue
        if _same_site(url,host) or job.settings["external_images"]:
            selected[url]=None
    if not selected:
        abort(400,"No eligible links. Check the image addresses and off-site host setting.")
    added=0
    cap=job.settings["max_images"]
    used=_used(state)
    with closing(job.connection()) as db,db:
        row=db.execute("SELECT images FROM pages WHERE url=?",(page,)).fetchone()
        refs=json.loads(row[0]) if row else []
        known=set(refs)
        for url in selected:
            if cap and used+added>=cap:
                break
            if url not in known:
                refs.append(url)
                known.add(url)
            db.execute("INSERT OR IGNORE INTO occurrences(page,url) VALUES(?,?)",(page,url))
            if db.execute("SELECT 1 FROM aliases WHERE url=?",(url,)).fetchone():
                continue
            added+=db.execute("INSERT OR IGNORE INTO image_queue(url,page) VALUES(?,?)",(url,page)).rowcount
        db.execute("INSERT INTO pages(url,links,images,link_count,image_count) VALUES(?,'[]',?,0,?) "
                   "ON CONFLICT(url) DO UPDATE SET images=excluded.images,image_count=excluded.image_count",
                   (page,json.dumps(refs),len(refs)))


        if not db.execute("SELECT 1 FROM page_queue LIMIT 1").fetchone():
            db.execute("INSERT INTO page_queue(url,actual,state) VALUES(?,?,1)",(page,page))
        elif not row:
            db.execute("INSERT OR IGNORE INTO browser_sources VALUES(?)",(page,))

        if added:
            db.execute("INSERT OR REPLACE INTO progress(name,value) VALUES('browser_pending',1)")
    if added:
        state.reviewing=False
        job.data.update(phase="suspended",current="",current_page="",reason="",error="",review=0)
        job.logs.appendleft(f"Added {added:,} public image URLs from the browser.")
    job.restore(job.data,list(job.logs),state.reviewing)
    library.save(state)
    with closing(job.connection()) as db,db:
        db.execute("DELETE FROM progress WHERE name='browser_pending'")
    return dict(added=added,ignored=len(images)-added,url=request.host_url+"w/"+state.workspace+"/")

def connect(app,library):

    pairing={"code":""}

    @app.after_request
    def extension_headers(response):
        if request.endpoint in PUBLIC_ROUTES and EXT_ORIGIN.fullmatch(request.origin or ""):
            response.headers["Access-Control-Allow-Origin"]=request.origin
            response.headers["Vary"]="Origin"
            response.headers["Access-Control-Allow-Headers"]="Content-Type, X-FrameScout-Pair"
            response.headers["Access-Control-Allow-Methods"]="GET, POST, OPTIONS"
            response.headers["Cross-Origin-Resource-Policy"]="cross-origin"
        return response

    @app.before_request
    def paired_only():
        if request.endpoint not in PUBLIC_ROUTES:
            return
        if request.origin and not EXT_ORIGIN.fullmatch(request.origin):
            abort(403,"Use the Sift extension.")
        if request.method=="OPTIONS":
            return "",204
        key=request.headers.get("X-FrameScout-Pair","")
        if not re.fullmatch(r"[a-fA-F0-9]{16}",key) or not secrets.compare_digest(key.lower(),pairing["code"]):
            abort(403,"Pair again using Browser in Sift.")
        if request.method=="POST" and (request.content_length or 0)>5*1024*1024:
            abort(413)

    @app.post("/api/pair")
    def pair():
        with library.lock:
            if request.get_json().get("reset") or not pairing["code"]:
                pairing["code"]=secrets.token_hex(8)
            return jsonify(code=pairing["code"])

    @app.get("/api/extension/searches")
    def ext_searches():
        rows=[]
        for state in library.states():
            with state.lock:
                if not state.job:
                    continue
                snap=library.status(state)
                rows.append(dict(id=state.workspace,url=state.url,photos=snap["photos"],ready=_ready(state),
                                 external_images=snap["external_images"],phase=snap["phase"],has_job=True,
                                 paused=snap["paused"],running=snap["running"],review=state.reviewing))
        return jsonify(items=rows)

    @app.post("/api/extension/import")
    def ext_import():
        body=request.get_json()
        if not isinstance(body,dict) or not isinstance(body.get("id"),str):
            abort(400,"Select a saved search.")
        state=library.items.get(body["id"])
        if not state:
            abort(404,"Saved search not found.")
        with state.lock:
            return jsonify(_queue(library,state,body.get("page"),body.get("images")))
