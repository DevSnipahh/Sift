use super::*;
use rusqlite::params;
fn transfer(from: &Path, to: &Path) -> Result<()> {
    ensure!(
        from.symlink_metadata()?.file_type().is_file(),
        "Not a regular photo"
    );
    if fs::hard_link(from, to).is_err() {
        fs::copy(from, to)?;
    }
    Ok(())
}
pub fn run(root: &Path, source: &Path) -> Result<()> {
    ensure!(!source.join(".port").exists(), "Shut down Sift 1.x first");
    let source = source.canonicalize()?;
    ensure!(source != root.canonicalize()?, "Use separate directories");
    let mut db = store::open(root)?;
    let mut files = vec![];
    for entry in fs::read_dir(&source)? {
        let entry = entry?;
        let path = entry.path();
        if entry.file_type()?.is_dir()
            && entry
                .file_name()
                .to_string_lossy()
                .starts_with("FrameScout-")
            && path.join("workspace.json").is_file()
        {
            files.push(path)
        }
    }
    ensure!(!files.is_empty(), "No version 1 searches found");
    for path in files {
        let legacy = path.file_name().unwrap().to_string_lossy();
        let data: V = serde_json::from_slice(&fs::read(path.join("workspace.json"))?)?;
        if db.query_row(
            "SELECT EXISTS(SELECT 1 FROM searches WHERE json_extract(meta,'$.legacy_id')=?)",
            [legacy.as_ref()],
            |r| r.get::<_, bool>(0),
        )? {
            continue;
        }
        let tx = db.transaction()?;
        let mut v = store::new(root, &tx)?;
        let id = string(&v, "id").to_owned();
        let dir = root.join(&id);
        let result = (|| -> Result<()> {
            v["legacy_id"] = json!(legacy);
            v["url"] = data["url"].clone();
            for name in ["reference.png", "query.png"] {
                let p = path.join(name);
                if p.exists() {
                    ensure!(p.symlink_metadata()?.is_file(), "Invalid reference");
                    fs::copy(&p, dir.join(name))?;
                    if name == "reference.png" {
                        let (w, h) = image::image_dimensions(&p)?;
                        v["size"] = json!([w, h]);
                        v["crop"] = data["crop"].clone();
                    }
                }
            }
            if data["settings"].is_object() {
                let old = Connection::open_with_flags(
                    path.join("index.sqlite"),
                    rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
                )?;
                let opts = &data["settings"];
                for k in [
                    "workers",
                    "delay",
                    "originals",
                    "external_images",
                    "use_sitemap",
                ] {
                    v[k] = opts[k].clone()
                }
                v["limit_pages"] = opts["max_pages"].clone();
                v["limit_images"] = opts["max_images"].clone();
                v["key"] = json!(id);
                v["has_job"] = json!(true);
                v["matched"] = json!(data["query"] == true);
                let mut stmt=old.prepare("SELECT p.id,p.url,p.page,p.ext,p.width,p.height,p.bytes,p.family,p.score,p.box,lower(hex(d.digest)) FROM photos p LEFT JOIN digests d ON p.url=d.url")?;
                let mut photos = stmt.query([])?;
                while let Some(row) = photos.next()? {
                    let oldid = row.get::<_, i64>(0)?;
                    let ext = row.get::<_, String>(3)?;
                    ensure!(
                        ext.bytes().all(|c| c.is_ascii_alphanumeric()),
                        "Invalid image extension"
                    );
                    let mut digest = row.get::<_, String>(10)?;
                    if digest.is_empty() {
                        digest = format!("legacy-{oldid}")
                    }
                    let score = row.get::<_, Option<f64>>(8)?;
                    let bytes = row.get::<_, u64>(6)?;
                    let url = row.get::<_, String>(1)?;
                    let family = row
                        .get::<_, Option<String>>(7)?
                        .unwrap_or_else(|| web::family(&url));
                    tx.execute("INSERT INTO photos(s,url,page,ext,width,height,bytes,digest,family,score,box) VALUES(?,?,?,?,?,?,?,?,?,?,?)",params![id,url,row.get::<_,String>(2)?,ext,row.get::<_,i64>(4)?,row.get::<_,i64>(5)?,bytes,digest,family,score,row.get::<_,Option<String>>(9)?])?;
                    let n = tx.last_insert_rowid();
                    for suffix in [ext.as_str(), "thumb"] {
                        transfer(
                            &path.join(format!("{oldid}.{suffix}")),
                            &dir.join(format!("{n}.{suffix}")),
                        )?;
                    }
                    scan::inc(&mut v, "photos", 1);
                    scan::inc(&mut v, "bytes", bytes);
                    if score.unwrap_or(-1.) > v["best_score"].as_f64().unwrap_or(-1.) {
                        v["best_score"] = json!(score)
                    }
                }
                for (sql,insert) in [
                    ("SELECT url,links,link_count,image_count FROM pages ORDER BY id","INSERT INTO pages VALUES(?,?,?,?,?)"),
                    ("SELECT url,parent,state,actual FROM page_queue","INSERT INTO queue(s,kind,url,page,state,destination) VALUES(?,0,?,?,?,?)"),
                    ("SELECT url,page,state FROM image_queue","INSERT INTO queue(s,kind,url,page,state) VALUES(?,1,?,?,?)"),
                    ("SELECT coalesce(a.target,o.url),o.page FROM occurrences o LEFT JOIN aliases a USING(url)","INSERT OR IGNORE INTO sources VALUES(?,?,?)")
                ]{
                    let mut stmt=old.prepare(sql)?;
                    let n=stmt.column_count();
                    let mut records=stmt.query([])?;
                    let mut target=tx.prepare(insert)?;
                    while let Some(row)=records.next()?{
                        target.raw_bind_parameter(1,&id)?;
                        for i in 0..n{target.raw_bind_parameter(i+2,row.get::<_,rusqlite::types::Value>(i)?)?;}
                        target.raw_execute()?;
                    }
                }
                let snap = &data["snapshot"];
                for k in [
                    "pages",
                    "attempts",
                    "requests",
                    "image_total",
                    "image_done",
                    "image_remaining",
                    "discovered",
                    "page_redirects",
                    "page_failed",
                    "page_merged",
                    "skipped",
                    "mapping_done",
                    "extended",
                ] {
                    if !snap[k].is_null() {
                        v[k] = snap[k].clone()
                    }
                }
                let found =
                    v["best_score"].as_f64().unwrap_or_default() >= 90. && !truth(&v, "extended");
                v["found"] = json!(found);
                store::phase(
                    &mut v,
                    if found {
                        "found"
                    } else if snap["phase"] == "complete" {
                        "complete"
                    } else {
                        "stopped"
                    },
                );
            }
            store::save(&tx, &v)?;
            Ok(())
        })();
        if let Err(e) = result {
            if dir.canonicalize()?.parent() == Some(root.canonicalize()?.as_path()) {
                fs::remove_dir_all(&dir)?;
            }
            return Err(e);
        }
        tx.commit()?;
        println!("Imported {legacy} into {id}: {} photos", num(&v, "photos"));
    }
    Ok(())
}
