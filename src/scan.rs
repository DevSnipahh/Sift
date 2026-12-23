use super::*;
use crate::{
    compare::{decode, jpeg, Template},
    web::{discover, family, parse, Client},
};
use rusqlite::{params, Connection};
use sha2::{Digest, Sha256};
use std::time::Instant;
pub fn log(v: &mut V, line: String) {
    let logs = v["log"].as_array_mut().unwrap();
    logs.insert(0, json!(line));
    logs.truncate(150);
}
pub fn inc(v: &mut V, key: &str, count: u64) {
    v[key] = json!(num(v, key) + count)
}
pub fn enqueue(db: &Connection, id: &str, url: &str, page: &str, kind: i32) -> Result<u64> {
    if kind == 1 {
        db.execute(
            "INSERT OR IGNORE INTO sources VALUES(?,?,?)",
            params![id, url, page],
        )?;
    }
    Ok(db.execute(
        "INSERT OR IGNORE INTO queue(s,kind,url,page) VALUES(?,?,?,?)",
        params![id, kind, url, page],
    )? as u64)
}
pub fn target(folder: &Path, v: &V) -> Result<Option<image::DynamicImage>> {
    if v["size"].is_null() {
        return Ok(None);
    }
    let mut im = decode(&fs::read(folder.join("reference.png"))?)?;
    if let Some(a) = v["crop"].as_array() {
        ensure!(a.len() == 4, "Invalid crop");
        let p = a
            .iter()
            .map(|n| n.as_u64().unwrap_or(u64::MAX).min(u32::MAX as u64) as u32)
            .collect::<Vec<_>>();
        ensure!(
            p[0] < p[2] && p[1] < p[3] && p[2] <= im.width() && p[3] <= im.height(),
            "Invalid bounds"
        );
        im = im.crop_imm(p[0], p[1], p[2] - p[0], p[3] - p[1]);
    }
    Ok(Some(im))
}
fn rank(v: &mut V, score: f32) {
    let best = v["best_score"].as_f64().unwrap_or(-1.);
    if score as f64 > best {
        v["best_score"] = json!(score)
    }
    if score >= 90. && !truth(v, "extended") {
        v["found"] = json!(true);
    }
}
fn persist(
    db: &Connection,
    dir: &Path,
    v: &mut V,
    item: &Item,
    quality: u8,
    template: Option<&Template>,
) -> Result<()> {
    let id = string(v, "id");
    let digest = &item.digest;
    if item.duplicate {
        db.execute(
            "INSERT OR IGNORE INTO sources SELECT s,url,? FROM photos WHERE s=? AND digest=?",
            params![item.page, id, digest],
        )?;
        return Ok(());
    }
    let im = decode(&item.bytes)?;
    let ext = image::guess_format(&item.bytes)?.extensions_str()[0];
    let (score, rect) = template
        .map(|t| t.score(&im))
        .map(|(s, b)| (Some(s), json!(b)))
        .unwrap_or((None, V::Null));
    let thumb = jpeg(&im.thumbnail(300, 300), quality)?;
    db.execute("INSERT INTO photos(s,url,page,ext,width,height,bytes,digest,family,score,box) VALUES(?,?,?,?,?,?,?,?,?,?,?)",params![id,item.url,item.page,ext,im.width(),im.height(),item.bytes.len(),digest,family(&item.url),score,rect.to_string()])?;
    let n = db.last_insert_rowid();
    fs::write(dir.join(format!("{n}.{ext}")), &item.bytes)?;
    fs::write(dir.join(format!("{n}.thumb")), thumb)?;
    if let Some(s) = score {
        rank(v, s)
    }
    inc(v, "photos", 1);
    inc(v, "bytes", item.bytes.len() as u64);
    Ok(())
}
struct Item {
    digest: String,
    duplicate: bool,
    url: String,
    page: String,
    bytes: Vec<u8>,
}
fn crawl(app: &App, id: &str, control: &Control) -> Result<()> {
    let db = store::open(&app.root)?;
    let dir = app.root.join(id);
    let mut v = store::get(&db, id)?;
    let template = target(&dir, &v)?.as_ref().map(Template::new);
    let client = Client::new();
    let start = Instant::now();
    let mut count = 0;
    let review = truth(&v, "reviewing");
    loop {
        let mode = control.load(Ordering::Acquire);
        if app.shutdown.load(Ordering::Acquire) || mode != 0 {
            store::phase(&mut v, if mode == 1 { "paused" } else { "stopped" });
            break;
        }
        if truth(&v, "found") && !truth(&v, "extended") {
            store::phase(&mut v, "found");
            break;
        }
        let current = store::get(&db, id)?;
        for k in ["workers", "delay"] {
            v[k] = current[k].clone()
        }
        if review {
            let Some((n, ext)) = store::next_review(&db, id, num(&v, "cursor") as i64)? else {
                v["reviewing"] = json!(false);
                store::phase(&mut v, "complete");
                break;
            };
            let path = dir.join(format!("{n}.{ext}"));
            match fs::read(&path)
                .map_err(anyhow::Error::from)
                .and_then(|b| decode(&b))
            {
                Ok(im) => {
                    let (s, b) = template.as_ref().context("Missing reference")?.score(&im);
                    db.execute(
                        "UPDATE photos SET score=?,box=? WHERE id=?",
                        params![s, json!(b).to_string(), n],
                    )?;
                    rank(&mut v, s)
                }
                Err(e) => log(&mut v, e.to_string()),
            }
            inc(&mut v, "review", 1);
            v["cursor"] = json!(n);
            v["image_done"] = v["review"].clone();
            v["image_remaining"] = json!(num(&v, "photos").saturating_sub(num(&v, "review")));
            store::save(&db, &v)?;
            continue;
        }
        let wait = client
            .retry
            .lock()
            .unwrap()
            .values()
            .map(|x| x.saturating_duration_since(Instant::now()))
            .max()
            .unwrap_or_default();
        if !wait.is_zero() {
            v["cooling_down"] = json!(true);
            v["retry_seconds"] = json!(wait.as_secs() + 1);
            store::save(&db, &v)?;
            thread::sleep(wait.min(Duration::from_secs(1)));
            continue;
        }
        v["cooling_down"] = json!(false);
        let prefs = store::prefs(&db)?;
        ensure!(
            fs2::available_space(&app.root)? > num(&prefs, "reserve") * 1073741824,
            "Storage reserve reached"
        );
        let max = num(&v, "limit_images");
        let maxp = num(&v, "limit_pages");
        let workers = num(&v, "workers").clamp(1, 8);
        let limit = if max == 0 {
            workers
        } else {
            workers.min(max.saturating_sub(num(&v, "requests")))
        };
        if limit == 0 {
            v["reason"] = json!("Image limit reached.");
            v["image_total"] = v["image_done"].clone();
            v["image_remaining"] = json!(0);
            store::phase(&mut v, "complete");
            break;
        }
        let site = parse(string(&v, "url"))?;
        let external = truth(&v, "external_images");
        *client.delay.lock().unwrap() =
            Duration::from_secs_f64(v["delay"].as_f64().unwrap_or(0.2).clamp(0.1, 30.));
        let pages = maxp == 0 || num(&v, "attempts") < maxp;
        let mut jobs = store::pending(&db, id, 1, limit)?;
        let mut kind = 1;
        if jobs.is_empty() && pages {
            kind = 0;
            jobs = store::pending(&db, id, kind, 1)?;
            if jobs.is_empty() {
                kind = 2;
                jobs = store::pending(&db, id, kind, 1)?;
            }
        }
        if jobs.is_empty() {
            if !pages {
                v["reason"] = json!("Page limit reached.")
            }
            v["mapping_done"] = json!(true);
            store::phase(&mut v, "complete");
            break;
        }
        v["current"] = json!(jobs[0].0);
        v["current_page"] = json!(if kind == 1 { &jobs[0].1 } else { &jobs[0].0 });
        store::save(&db, &v)?;
        let landing = kind == 0 && num(&v, "attempts") == 0 && site.path() == "/";
        let results = thread::scope(|scope| {
            jobs.iter()
                .map(|(url, _)| scope.spawn(|| client.get(&site, url, kind, external, landing)))
                .collect::<Vec<_>>()
                .into_iter()
                .map(|h| {
                    h.join()
                        .unwrap_or_else(|_| Err(anyhow::anyhow!("Worker interrupted")))
                })
                .collect::<Vec<_>>()
        });
        for ((url, page), result) in jobs.into_iter().zip(results) {
            if control.load(Ordering::Acquire) != 0 || app.shutdown.load(Ordering::Acquire) {
                break;
            }
            let digest = if kind == 1 {
                result
                    .as_ref()
                    .ok()
                    .map(|(_, bytes)| format!("{:x}", Sha256::digest(bytes)))
            } else {
                None
            };
            let duplicate = if let Some(hash) = &digest {
                db.query_row(
                    "SELECT EXISTS(SELECT 1 FROM photos WHERE s=? AND digest=?)",
                    params![id, hash],
                    |r| r.get::<_, bool>(0),
                )?
            } else {
                false
            };
            let tx = db.unchecked_transaction()?;
            let mut state = 1;
            let mut detail = String::new();
            let mut destination = String::new();
            match result {
                Err(e) if e.to_string() == "Retry later" => {
                    v["retry_host"] = json!(parse(&url)?.host_str());
                    v["retry_status"] = json!(429);
                    continue;
                }
                Err(e) => {
                    state = 2;
                    detail = e.to_string();
                }
                Ok((_, bytes)) if kind == 1 => {
                    let item = Item {
                        digest: digest.context("Missing image digest")?,
                        duplicate,
                        url: url.clone(),
                        page,
                        bytes,
                    };
                    if let Err(e) = persist(
                        &tx,
                        &dir,
                        &mut v,
                        &item,
                        num(&prefs, "quality") as u8,
                        template.as_ref(),
                    ) {
                        if e.is::<std::io::Error>() || e.is::<rusqlite::Error>() {
                            return Err(e);
                        }
                        state = 2;
                        detail = e.to_string();
                    }
                }
                Ok((base, bytes)) => {
                    if base.as_str() != url {
                        destination = base.to_string();
                        detail = "Redirect".into();
                    }
                    let first = kind == 0 && num(&v, "attempts") == 0;
                    if first {
                        v["url"] = json!(base.as_str())
                    }
                    let mut d = discover(&base, &bytes, kind, external, truth(&v, "originals"));
                    if first && truth(&v, "use_sitemap") {
                        for s in client.maps(&base) {
                            if let Ok(u) = parse(&s) {
                                if web::same(&base, &u) {
                                    d.maps.insert(u.to_string());
                                }
                            }
                        }
                    }
                    if kind == 0 {
                        if tx.execute(
                            "INSERT OR IGNORE INTO pages VALUES(?,?,?,?,?)",
                            params![
                                id,
                                base.as_str(),
                                json!(d.pages).to_string(),
                                d.pages.len(),
                                d.images.len()
                            ],
                        )? > 0
                        {
                            inc(&mut v, "pages", 1)
                        } else {
                            state = 3;
                            detail = "Merged alias".into();
                            inc(&mut v, "page_merged", 1)
                        }
                        if !destination.is_empty() && state != 3 {
                            inc(&mut v, "page_redirects", 1)
                        }
                    }
                    for p in d.pages {
                        if p != base.as_str() {
                            inc(
                                &mut v,
                                "discovered",
                                enqueue(&tx, id, &p, base.as_str(), 0)?,
                            )
                        }
                    }
                    if truth(&v, "use_sitemap") {
                        for p in d.maps {
                            enqueue(&tx, id, &p, base.as_str(), 2)?;
                        }
                    }
                    for p in d.images {
                        inc(
                            &mut v,
                            "image_total",
                            enqueue(&tx, id, &p, base.as_str(), 1)?,
                        )
                    }
                }
            }
            if state == 2 {
                if kind == 0 {
                    inc(&mut v, "page_failed", 1)
                }
                inc(&mut v, "skipped", 1);
                log(&mut v, format!("{detail} · {url}"));
            }
            if kind == 0 {
                inc(&mut v, "attempts", 1)
            }
            if kind == 1 {
                inc(&mut v, "requests", 1);
                inc(&mut v, "image_done", 1);
                count += 1;
            }
            let remaining = num(&v, "image_total").saturating_sub(num(&v, "image_done"));
            let rate = count as f64 / start.elapsed().as_secs_f64().max(1.);
            v["rate"] = json!((rate * 60.).round());
            v["image_remaining"] = json!(remaining);
            v["eta_seconds"] = if rate > 0. {
                json!((remaining as f64 / rate).ceil())
            } else {
                V::Null
            };
            tx.execute(
                "UPDATE queue SET state=?,detail=?,destination=? WHERE s=? AND kind=? AND url=?",
                params![state, detail, destination, id, kind, url],
            )?;
            store::save(&tx, &v)?;
            tx.commit()?;
            if truth(&v, "found") && !truth(&v, "extended") {
                break;
            }
        }
    }
    store::save(&db, &v)
}
pub fn start(app: Arc<App>, id: String) -> Result<()> {
    let mut runs = app.runs.lock().unwrap();
    ensure!(!runs.contains_key(&id), "Search already active");
    let control = Arc::new(AtomicUsize::new(0));
    runs.insert(id.clone(), control.clone());
    drop(runs);
    thread::spawn(move || {
        let result =
            std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| crawl(&app, &id, &control)))
                .unwrap_or_else(|_| Err(anyhow::anyhow!("Scan interrupted")));
        if let Err(e) = result {
            if let Ok(db) = store::open(&app.root) {
                if let Ok(mut v) = store::get(&db, &id) {
                    store::phase(&mut v, "failed");
                    v["error"] = json!(e.to_string());
                    log(&mut v, e.to_string());
                    let _ = store::save(&db, &v);
                }
            }
        }
        app.runs.lock().unwrap().remove(&id);
    });
    Ok(())
}
