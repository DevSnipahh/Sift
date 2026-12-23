use super::*;
use rusqlite::{params, types::ValueRef, Connection, OptionalExtension};
pub fn open(root: &Path) -> Result<Connection> {
    let db = Connection::open(root.join("sift.db"))?;
    db.busy_timeout(Duration::from_secs(8))?;
    Ok(db)
}
pub fn init(root: &Path) -> Result<()> {
    fs::create_dir_all(root)?;
    let db = open(root)?;
    db.execute_batch("PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS searches(id TEXT PRIMARY KEY,meta TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS prefs(id INTEGER PRIMARY KEY,data TEXT);
    CREATE TABLE IF NOT EXISTS queue(s TEXT,kind INTEGER,url TEXT,page TEXT,state INTEGER DEFAULT 0,detail TEXT DEFAULT '',destination TEXT DEFAULT '',PRIMARY KEY(s,kind,url));
    CREATE INDEX IF NOT EXISTS pending ON queue(s,kind,state);
    CREATE TABLE IF NOT EXISTS pages(s TEXT,url TEXT,links TEXT,link_count INT,image_count INT,PRIMARY KEY(s,url));
    CREATE TABLE IF NOT EXISTS photos(id INTEGER PRIMARY KEY,s TEXT,url TEXT,page TEXT,ext TEXT,width INT,height INT,bytes INT,digest TEXT,family TEXT,score REAL,box TEXT,UNIQUE(s,digest));
    CREATE INDEX IF NOT EXISTS ranking ON photos(s,score DESC);
    CREATE INDEX IF NOT EXISTS groupsizes ON photos(s,family,score DESC);
    CREATE TABLE IF NOT EXISTS sources(s TEXT,url TEXT,page TEXT,PRIMARY KEY(s,url,page));
    CREATE INDEX IF NOT EXISTS bypage ON sources(s,page);
    INSERT OR IGNORE INTO prefs VALUES(1,'{\"quality\":86,\"workers\":4,\"delay\":0.2,\"originals\":false,\"reserve\":2}');")?;
    for mut item in all(&db)? {
        if truth(&item, "running") {
            phase(&mut item, "stopped");
            save(&db, &item)?;
        }
    }
    if all(&db)?.is_empty() {
        new(root, &db)?;
    }
    Ok(())
}
pub fn rows(db: &Connection, sql: &str, args: impl rusqlite::Params) -> Result<Vec<V>> {
    let mut stmt = db.prepare(sql)?;
    let names = stmt
        .column_names()
        .into_iter()
        .map(str::to_owned)
        .collect::<Vec<_>>();
    let mut q = stmt.query(args)?;
    let mut result = vec![];
    while let Some(row) = q.next()? {
        let mut v = json!({});
        for (i, key) in names.iter().enumerate() {
            v[key] = match row.get_ref(i)? {
                ValueRef::Real(x) => json!(x),
                ValueRef::Integer(x) => json!(x),
                ValueRef::Text(x) => {
                    let t = std::str::from_utf8(x)?;
                    if matches!(key.as_str(), "links" | "box" | "meta") {
                        serde_json::from_str(t)?
                    } else {
                        json!(t)
                    }
                }
                _ => V::Null,
            };
        }
        result.push(v)
    }
    Ok(result)
}
pub fn all(db: &Connection) -> Result<Vec<V>> {
    Ok(
        rows(db, "SELECT meta FROM searches ORDER BY rowid DESC", [])?
            .into_iter()
            .map(|mut x| x["meta"].take())
            .collect(),
    )
}
pub fn get(db: &Connection, id: &str) -> Result<V> {
    let data: String = db.query_row("SELECT meta FROM searches WHERE id=?", [id], |row| {
        row.get(0)
    })?;
    Ok(serde_json::from_str(&data)?)
}
pub fn save(db: &Connection, v: &V) -> Result<()> {
    ensure!(
        db.execute(
            "UPDATE searches SET meta=CASE WHEN json_extract(meta,'$.running')=1 AND json_extract(meta,'$.workers') IS NOT NULL THEN json_set(?1,'$.workers',json_extract(meta,'$.workers'),'$.delay',json_extract(meta,'$.delay')) ELSE ?1 END WHERE id=?2",
            params![v.to_string(), string(v, "id")]
        )? == 1,
        "Unknown search"
    );
    Ok(())
}
pub fn new(root: &Path, db: &Connection) -> Result<V> {
    let id = format!(
        "s{:x}",
        SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos()
    );
    fs::create_dir(root.join(&id))?;
    let item = json!({"id":id,"workspace":id,"url":"","phase":"idle","running":false,"paused":false,"resumable":false,"photos":0,"pages":0,"bytes":0,"log":[],"image_total":0,"image_done":0,"requests":0,"attempts":0,"skipped":0,"review":0,"rate":0,"has_job":false,"page_failed":0,"page_redirects":0,"page_merged":0,"discovered":0});
    db.execute(
        "INSERT INTO searches VALUES(?,?)",
        params![id, item.to_string()],
    )?;
    Ok(item)
}
pub fn phase(v: &mut V, name: &str) {
    v["phase"] = json!(name);
    v["running"] = json!(matches!(name, "scanning" | "review"));
    v["resumable"] = json!(matches!(name, "found" | "stopped" | "failed" | "paused"));
    v["paused"] = v["resumable"].clone();
    v["cooling_down"] = json!(false);
}
pub fn prefs(db: &Connection) -> Result<V> {
    let row: String = db.query_row("SELECT data FROM prefs WHERE id=1", [], |r| r.get(0))?;
    Ok(serde_json::from_str(&row)?)
}
pub fn remove(root: &Path, db: &Connection, id: &str, clear: bool) -> Result<V> {
    let v = get(db, id)?;
    ensure!(!truth(&v, "running"), "Stop the search first");
    let dir = root.join(id);
    ensure!(
        id.starts_with('s')
            && id[1..].bytes().all(|c| c.is_ascii_hexdigit())
            && dir.canonicalize()?.parent() == Some(root.canonicalize()?.as_path()),
        "Invalid directory"
    );
    let tx = rusqlite::Transaction::new_unchecked(db, rusqlite::TransactionBehavior::Immediate)?;
    for t in ["photos", "pages", "queue", "sources"] {
        tx.execute(&format!("DELETE FROM {t} WHERE s=?"), [id])?;
    }
    tx.execute("DELETE FROM searches WHERE id=?", [id])?;
    let mut fallback = all(&tx)?.into_iter().next();
    if fallback.is_none() || clear {
        fallback = Some(new(root, &tx)?);
    }
    let next = fallback.unwrap();
    tx.commit()?;
    fs::remove_dir_all(dir)?;
    Ok(json!({"fallback":next["id"],"deleted":id}))
}
pub fn photo(db: &Connection, id: &str, num: i64) -> Result<V> {
    let mut v = rows(
        db,
        "SELECT * FROM photos WHERE s=? AND id=?",
        params![id, num],
    )?
    .pop()
    .context("Photo unavailable")?;
    v["pages"] = json!(rows(
        db,
        "SELECT page FROM sources WHERE s=? AND url=?",
        params![id, string(&v, "url")]
    )?
    .iter()
    .map(|p| &p["page"])
    .collect::<Vec<_>>());
    Ok(v)
}
pub fn list(db: &Connection, id: &str, kind: &str, q: &V) -> Result<V> {
    let offset = string(q, "offset")
        .parse::<u64>()
        .unwrap_or_default()
        .min(100_000_000);
    let search = string(q, "search");
    let mut formats = vec![];
    let mut args = vec![id.to_string()];
    let (sql,page,order)=match kind{
        "network"=>return Ok(json!(rows(db,"SELECT url,image_count AS images,links FROM pages WHERE s=? ORDER BY rowid LIMIT 10000",[id])?)),
        "pages"=>{
            args.push(search.to_owned());
            ("SELECT url,link_count,image_count FROM pages WHERE s=? AND instr(lower(url),lower(?))>0".to_string(),30,"")
        },
        "outcomes"=>{
            let code=match string(q,"kind"){"failed"=>"state=2","redirects"=>"(state=3 OR destination!='')",_=>"state=0"};
            (format!("SELECT url,state,detail,destination FROM queue WHERE s=? AND kind=0 AND {code}"),30,"")
        },
        "photos"=>{
            formats=rows(db,"SELECT DISTINCT ext FROM photos WHERE s=?",[id])?.into_iter().map(|x|x["ext"].clone()).collect();
            let mut clause="s=?".to_string();
            for key in ["ext","page","search"]{
                let val=string(q,key);
                if val.is_empty(){continue}
                args.push(val.to_string());
                clause.push_str(match key{"ext"=>" AND ext=?","page"=>" AND url IN (SELECT url FROM sources WHERE s=photos.s AND page=?)",_=>" AND instr(lower(url||' '||page),lower(?))>0"});
            }
            if string(q,"group")=="1"{clause.push_str(" AND id=(SELECT b.id FROM photos b WHERE b.s=photos.s AND b.family=photos.family ORDER BY b.score DESC,b.width*b.height DESC,b.id LIMIT 1)");}
            (format!("SELECT id,url,page,ext,width,height,bytes,score,box FROM photos WHERE {clause}"),36," ORDER BY score DESC,id")
        },
        _=>bail!("Unknown list")
    };
    let total: i64 = db.query_row(
        &format!("SELECT COUNT(*) FROM ({sql})"),
        rusqlite::params_from_iter(&args),
        |r| r.get(0),
    )?;
    let items = rows(
        db,
        &format!("{sql}{order} LIMIT {page} OFFSET {offset}"),
        rusqlite::params_from_iter(&args),
    )?;
    Ok(json!({"items":items,"total":total,"formats":formats}))
}
pub fn pending(db: &Connection, id: &str, kind: i32, limit: u64) -> Result<Vec<(String, String)>> {
    let mut stmt = db.prepare(
        "SELECT url,page FROM queue WHERE s=? AND kind=? AND state=0 ORDER BY rowid LIMIT ?",
    )?;
    let rows = stmt.query_map(params![id, kind, limit], |r| Ok((r.get(0)?, r.get(1)?)))?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}
pub fn next_review(db: &Connection, id: &str, after: i64) -> Result<Option<(i64, String)>> {
    Ok(db
        .query_row(
            "SELECT id,ext FROM photos WHERE s=? AND id>? ORDER BY id LIMIT 1",
            params![id, after],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?)
}
