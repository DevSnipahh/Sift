use super::*;
use std::io::Write;
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};
pub fn send(db: &Connection, dir: &Path, id: &str, kind: &str) -> Result<Reply> {
    let map = store::rows(
        db,
        "SELECT url,links,image_count FROM pages WHERE s=?",
        [id],
    )?;
    if kind == "map" {
        return output(json!(map));
    }
    ensure!(kind == "zip" || kind == "csv", "Invalid format");
    let path = dir.join(format!(
        "export-{}.tmp",
        SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos()
    ));
    let mut zip = if kind == "zip" {
        Some(ZipWriter::new(fs::File::create(&path)?))
    } else {
        None
    };
    let opt = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
    let mut csv = String::from("Score,Image URL,Page URL,Width,Height\r\n");
    let mut stmt = db.prepare(
        "SELECT id,ext,score,url,page,width,height FROM photos WHERE s=? ORDER BY score DESC",
    )?;
    let mut rows = stmt.query([id])?;
    while let Some(row) = rows.next()? {
        let n = row.get::<_, i64>(0)?;
        let ext = row.get::<_, String>(1)?;
        let score = row
            .get::<_, Option<f64>>(2)?
            .map(|s| s.to_string())
            .unwrap_or_default();
        let url = row.get::<_, String>(3)?.replace('"', "\"\"");
        let page = row.get::<_, String>(4)?.replace('"', "\"\"");
        let (w, h) = (row.get::<_, i64>(5)?, row.get::<_, i64>(6)?);
        csv.push_str(&format!("{score},\"{url}\",\"{page}\",{w},{h}\r\n"));
        if let Some(writer) = &mut zip {
            let filename = format!("{n}.{ext}");
            writer.start_file(&filename, opt)?;
            std::io::copy(&mut fs::File::open(dir.join(filename))?, writer)?;
        }
    }
    if let Some(mut z) = zip {
        z.start_file("Photos.csv", opt)?;
        z.write_all(csv.as_bytes())?;
        z.start_file("SiteMap.json", opt)?;
        serde_json::to_writer(&mut z, &map)?;
        z.finish()?;
        return Ok(Reply::Archive(path));
    }
    Ok(data(csv.into_bytes(), "text/csv"))
}
