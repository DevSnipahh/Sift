use super::*;
use rusqlite::params;
fn speed(body: &V) -> Result<()> {
    ensure!(
        (1..=8).contains(&num(body, "workers"))
            && (0.1..=30.).contains(&body["delay"].as_f64().unwrap_or_default()),
        "Choose 1 to 8 downloads and 0.1 to 30 seconds between requests"
    );
    Ok(())
}
pub fn extension(db: &Connection, path: &str, body: &V, post: bool) -> Result<Reply> {
    if path.ends_with("/searches") {
        let mut items = store::all(db)?;
        for v in &mut items {
            v["ready"] = json!(truth(v, "has_job") && !truth(v, "running"));
            v.as_object_mut().unwrap().remove("log");
        }
        return output(json!({"items":items}));
    }
    ensure!(path.ends_with("/import") && post, "Unknown import");
    let id = string(body, "id");
    let mut v = store::get(db, id)?;
    ensure!(
        !truth(&v, "running") && truth(&v, "has_job"),
        "Stop scan before importing"
    );
    let site = web::parse(string(&v, "url"))?;
    let page = web::parse(string(body, "page"))?;
    ensure!(web::same(&site, &page), "Select a page on this site");
    let images = body["images"].as_array().context("No images")?;
    ensure!(images.len() <= 500, "Choose fewer images");
    let tx = db.unchecked_transaction()?;
    let mut added = 0;
    for value in images {
        if let Ok(url) = web::parse(value.as_str().unwrap_or_default()) {
            if web::same(&site, &url) || truth(&v, "external_images") {
                added += scan::enqueue(&tx, id, url.as_str(), page.as_str(), 1)?;
            }
        }
    }
    if added > 0 {
        scan::inc(&mut v, "image_total", added);
        scan::inc(&mut v, "image_remaining", added);
        v["reviewing"] = json!(false);
        v["limit_images"] = json!(0);
        v["image_done"] = v["requests"].clone();
        if !truth(&v, "found") {
            store::phase(&mut v, "stopped")
        }
        store::save(&tx, &v)?;
    }
    tx.commit()?;
    output(json!({"added":added,"ignored":images.len() as u64-added}))
}
pub fn request(
    app: &Arc<App>,
    db: &Connection,
    mut v: V,
    path: &str,
    q: &V,
    post: bool,
    body: V,
    bytes: Vec<u8>,
) -> Result<Reply> {
    let id = string(&v, "id").to_owned();
    let dir = app.root.join(&id);
    let active = app.runs.lock().unwrap().contains_key(&id);
    let reference = dir.join("reference.png");
    if path == "preferences" {
        if post {
            speed(&body)?;
            ensure!(
                (35..=95).contains(&num(&body, "quality"))
                    && (2..=500).contains(&num(&body, "reserve")),
                "Choose thumbnail quality 35 to 95 and reserve 2 to 500 GiB"
            );
            db.execute("UPDATE prefs SET data=? WHERE id=1", [body.to_string()])?;
        }
        let items = store::all(db)?
            .iter()
            .map(|x| json!({"id":x["id"],"url":x["url"],"bytes":x["bytes"]}))
            .collect::<Vec<_>>();
        return output(
            json!({"prefs":store::prefs(db)?,"items":items,"path":app.root,"free":fs2::available_space(&app.root)?,"total":fs2::total_space(&app.root)?}),
        );
    }
    if path == "storage" && post {
        let mut sizes = json!({});
        for item in store::all(db)? {
            let key = string(&item, "id");
            let mut size = 0;
            for entry in fs::read_dir(app.root.join(key))? {
                let file = entry?;
                if file.file_type()?.is_file() {
                    size += file.metadata()?.len()
                }
            }
            sizes[key] = json!(size)
        }
        let database = fs::metadata(app.root.join("sift.db"))?.len()
            + fs::metadata(app.root.join("sift.db-wal"))
                .map(|m| m.len())
                .unwrap_or_default();
        return output(json!({"sizes":sizes,"database":database,"partial":false}));
    }
    if !post {
        match path {
            "info" => {
                v["browser_import"] = json!(app.host.ends_with(":8766"));
                return output(v);
            }
            "status" => return output(v),
            "preview" => {
                if q["job"] == "1" && dir.join("query.png").exists() {
                    return Ok(Reply::File(dir.join("query.png"), "image/png".into()));
                }
                return Ok(Reply::File(reference, "image/png".into()));
            }
            _ => {}
        }
        if let Some(kind) = path.strip_prefix("list/") {
            return output(store::list(db, &id, kind, q)?);
        }
        if let Some(kind) = path.strip_prefix("export/") {
            ensure!(!active, "Stop before exporting");
            return export::send(db, &dir, &id, kind);
        }
        if let Some((num, mode)) = path.strip_prefix("photo/").and_then(|s| s.split_once('/')) {
            let n = num.parse::<i64>()?;
            if mode == "thumb" {
                return Ok(Reply::File(
                    dir.join(format!("{n}.thumb")),
                    "image/jpeg".into(),
                ));
            }
            let item = store::photo(db, &id, n)?;
            if mode == "info" {
                return output(item);
            }
            let ext = string(&item, "ext");
            let file = dir.join(format!("{n}.{ext}"));
            if mode == "original" {
                return Ok(Reply::File(file, "application/octet-stream".into()));
            }
            if matches!(ext, "jpg" | "jpeg" | "png" | "webp" | "gif") {
                return Ok(Reply::File(
                    file,
                    format!("image/{}", if ext == "jpg" { "jpeg" } else { ext }),
                ));
            }
            return Ok(data(
                compare::jpeg(&compare::decode(&fs::read(file)?)?, 92)?,
                "image/jpeg",
            ));
        }
        bail!("Unknown route")
    }
    match path {
        "action/shutdown" => {
            app.shutdown.store(true, Ordering::Release);
            return output(json!({"ok":true}));
        }
        "action/stop" | "action/pause" => {
            if let Some(c) = app.runs.lock().unwrap().get(&id) {
                c.store(
                    if path.ends_with("pause") { 1 } else { 2 },
                    Ordering::Release,
                )
            }
            return output(json!({"ok":true}));
        }
        "action/speed" => {
            speed(&body)?;
            let tx = db.unchecked_transaction()?;
            tx.execute(
                "UPDATE searches SET meta=json_set(meta,'$.delay',?,'$.workers',?) WHERE id=?",
                params![body["delay"].as_f64(), num(&body, "workers"), id],
            )?;
            tx.commit()?;
            return output(store::get(db, &id)?);
        }
        _ => ensure!(!active, "Stop scan before changing it"),
    }
    match path {
        "delete" => {
            ensure!(
                body["confirm"] == id
                    && body["photos"] == v["photos"]
                    && body["url"] == v["url"]
                    && body["has_job"] == v["has_job"],
                "Search changed. Check it again."
            );
            return output(store::remove(&app.root, db, &id, false)?);
        }
        "action/clear" => return output(store::remove(&app.root, db, &id, true)?),
        "reference" | "crop" | "action/remove" => {
            ensure!(!truth(&v, "resumable"), "Finish the current search first");
            if path == "reference" {
                let pic = compare::decode(&bytes)?;
                v["size"] = json!([pic.width(), pic.height()]);
                v["crop"] = V::Null;
                pic.save(reference)?;
            } else if path == "crop" {
                v["crop"] = body["box"].clone();
                scan::target(&dir, &v)?;
            } else {
                v["crop"] = V::Null;
                v["size"] = V::Null;
                if reference.exists() {
                    fs::remove_file(reference)?
                }
            }
        }
        "action/start" | "action/resume" | "action/review" => {
            if path == "action/start" {
                ensure!(!truth(&v, "has_job"), "Use New search");
                speed(&body)?;
                let input = string(&body, "url").trim();
                ensure!(!input.is_empty(), "Choose a website");
                let url = if input.contains("://") {
                    web::parse(input)?
                } else {
                    web::parse(&format!("https://{input}"))?
                };
                v["url"] = json!(url.as_str());
                v["key"] = json!(id);
                v["has_job"] = json!(true);
                v["workers"] = body["workers"].clone();
                v["delay"] = body["delay"].clone();
                v["external_images"] = json!(truth(&body, "external"));
                v["originals"] = json!(truth(&body, "originals"));
                v["use_sitemap"] = json!(body["sitemap"] != false);
                v["limit_pages"] = json!(num(&body, "max_pages"));
                v["limit_images"] = json!(num(&body, "max_images"));
                scan::enqueue(db, &id, url.as_str(), url.as_str(), 0)?;
                v["discovered"] = json!(1);
            } else if path == "action/review" {
                ensure!(
                    truth(&v, "has_job") && !truth(&v, "resumable") && v["size"].is_array(),
                    "Finish your scan and add a reference"
                );
                v["reviewing"] = json!(true);
                v["image_total"] = v["photos"].clone();
                v["image_done"] = json!(0);
                v["cursor"] = json!(0);
                v["review"] = json!(0);
                v["best_score"] = V::Null;
                v["found"] = json!(false);
                v["extended"] = json!(false);
                db.execute("UPDATE photos SET score=NULL,box=NULL WHERE s=?", [&id])?;
            } else {
                ensure!(truth(&v, "resumable"), "No work to resume");
                if truth(&v, "found") {
                    v["extended"] = json!(true)
                }
            }
            if let Some(target) = scan::target(&dir, &v)? {
                target.save(dir.join("query.png"))?;
                v["matched"] = json!(true)
            }
            v["error"] = json!("");
            v["reason"] = json!("");
            let mode = if truth(&v, "reviewing") {
                "review"
            } else {
                "scanning"
            };
            store::phase(&mut v, mode);
            store::save(db, &v)?;
            scan::start(app.clone(), id)?;
            return output(v);
        }
        _ => bail!("Unknown request"),
    }
    store::save(db, &v)?;
    output(v)
}
