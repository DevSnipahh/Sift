"""Opt-in recovery of image links omitted by the old same-host-only parser."""
import json
from urllib.parse import urlsplit
from crawler import CrawlError, _discover, _same_site, _PHOTO, _stylesheet_images


def schedule(db):
    """Only existing HTML page URLs, without walking a second link graph."""
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS external_pages(page TEXT PRIMARY KEY, checked INTEGER DEFAULT 0)")
        rows=db.execute("SELECT url FROM pages ORDER BY id").fetchall()
        db.executemany("INSERT OR IGNORE INTO external_pages(page) VALUES(?)",
                       ((u,) for (u,) in rows if not urlsplit(u).path.lower().endswith(_PHOTO)))


def store(db, page, urls):
    """Link newly found external URLs to the original page. Never store page text."""
    with db:
        row=db.execute("SELECT images FROM pages WHERE url=?",(page,)).fetchone()
        if row and urls:
            refs=json.loads(row[0])
            old=set(refs)
            refs.extend(u for u in dict.fromkeys(urls) if u not in old)
            db.execute("UPDATE pages SET images=?,image_count=? WHERE url=?",
                       (json.dumps(refs),len(refs),page))
            db.executemany("INSERT OR IGNORE INTO occurrences(page,url) VALUES(?,?)",
                           ((page,u) for u in urls))
            db.executemany("INSERT OR IGNORE INTO image_queue(url,page) VALUES(?,?)",
                           ((u,page) for u in urls))
        db.execute("UPDATE external_pages SET checked=1 WHERE page=?",(page,))


def supplement(session,downloads,checkpoint,site,report,use_extra_parser,parser):
    db=checkpoint.db
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_pages'").fetchone():
        return
    rows=db.execute("SELECT page FROM external_pages WHERE checked=0 ORDER BY rowid").fetchall()
    if not rows:
        return
    total=db.execute("SELECT COUNT(*) FROM external_pages").fetchone()[0]
    stylesheets={}
    report("mapping_done","0")
    report("status",f"Checking {len(rows):,} saved page URLs for previously excluded image hosts.")
    for i,(page,) in enumerate(rows):
        session.check()
        if not _same_site(page,site):
            continue
        urls={}
        report("checking_hosts",str(total-len(rows)+i+1))
        try:
            source,reply=session.fetch(page,"page")
            if reply.mime in ("","text/html","application/xhtml+xml"):
                doc=_discover(source,reply,use_extra_parser,parser,report)
                if "noimageindex" not in doc.directives:
                    urls.update((u,None) for u in doc.images if not _same_site(u,site))
                    for sheet in doc.stylesheets:
                        if _same_site(sheet,site):
                            extra=_stylesheet_images(session,sheet,stylesheets,report)
                            urls.update((u,None) for u in extra if not _same_site(u,site))
        except (CrawlError, ValueError) as exc:
            report("skip",f"Off-site image check failed ({exc}) - {page}")
        session.check()
        store(db,page,urls)
        for url in reversed(list(urls)):
            if url not in downloads.seen:
                downloads.seen.add(url)
                downloads.waiting.appendleft((url,page))
        report("image_total",str(downloads.count+len(downloads.waiting)))
        if i%50==0:
            report("status",f"Checking external image hosts on saved pages ({i+1:,} of {len(rows):,}).")
        yield from downloads.pump()
    report("checking_hosts","0")
    report("status","Finished checking for off-site images.")
