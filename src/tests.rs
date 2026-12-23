use super::*;
use crate::{
    scan::{enqueue, target},
    store::*,
};
use rusqlite::params;
struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let d = std::env::temp_dir().join(format!(
            "sift-test-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&d).unwrap();
        init(&d).unwrap();
        Self(d)
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
#[test]
fn saves_queue_and_recovers_interrupted_work() -> Result<()> {
    let f = Fixture::new();
    let db = open(&f.0)?;
    let mut v = all(&db)?.remove(0);
    let id = string(&v, "id").to_owned();
    phase(&mut v, "scanning");
    save(&db, &v)?;
    assert_eq!(enqueue(&db, &id, "https://a.example/", "", 0)?, 1);
    assert_eq!(enqueue(&db, &id, "https://a.example/", "", 0)?, 0);
    init(&f.0)?;
    assert!(truth(&get(&db, &id)?, "resumable"));
    assert_eq!(pending(&db, &id, 0, 2)?.len(), 1);
    Ok(())
}
#[test]
fn preferences_are_durable() -> Result<()> {
    let f = Fixture::new();
    let db = open(&f.0)?;
    let mut initial = prefs(&db)?;
    initial["quality"] = json!(52);
    db.execute("UPDATE prefs SET data=?", [initial.to_string()])?;
    drop(db);
    assert_eq!(prefs(&open(&f.0)?)?["quality"], 52);
    Ok(())
}
#[test]
fn photo_groups_page_filters_and_delete() -> Result<()> {
    let f = Fixture::new();
    let db = open(&f.0)?;
    let first = all(&db)?.remove(0);
    let id = string(&first, "id");
    let second = new(&f.0, &db)?;
    for x in 1..=4 {
        db.execute("INSERT INTO photos(s,url,page,family,score,digest,ext) VALUES(?,?,'page','same',?,?,'jpg')",params![id,format!("photo{x}"),x,x])?;
    }
    assert_eq!(
        list(&db, id, "photos", &json!({"group":"1"}))?["items"][0]["score"],
        4.
    );
    assert_eq!(
        list(&db, id, "photos", &json!({"search":"photo2"}))?["total"],
        1
    );
    remove(&f.0, &db, id, false)?;
    assert_eq!(all(&db)?.len(), 1);
    assert!(f.0.join(string(&second, "id")).is_dir());
    Ok(())
}
#[test]
fn crop_validation() -> Result<()> {
    let f = Fixture::new();
    image::DynamicImage::new_rgb8(48, 48).save(f.0.join("reference.png"))?;
    let mut v = json!({"size":[48,48],"crop":[5,7,30,40]});
    assert_eq!(target(&f.0, &v)?.unwrap().width(), 25);
    v["crop"] = json!([0, 0, 100, 100]);
    assert!(target(&f.0, &v).is_err());
    Ok(())
}
#[test]
fn sitemaps_and_media_sources() -> Result<()> {
    let site = web::parse("https://a.example/")?;
    let d = web::discover(
        &site,
        b"<sitemapindex><sitemap><loc>https://a.example/map.xml</loc></sitemap></sitemapindex>",
        2,
        false,
        false,
    );
    assert!(d.maps.contains("https://a.example/map.xml"));
    let api=web::discover(&site,br#"[{"source_url":"https://a.example/a.png","media_details":{"sizes":{"small":{"source_url":"https://cdn.example/a.png"}}}}]"#,2,true,false);
    assert_eq!(api.images.len(), 2);
    Ok(())
}
#[test]
fn review_stops_at_match_and_extends() -> Result<()> {
    let f = Fixture::new();
    let db = open(&f.0)?;
    let mut v = all(&db)?.remove(0);
    let id = string(&v, "id").to_owned();
    let app = Arc::new(App {
        root: f.0.clone(),
        runs: Mutex::new(HashMap::new()),
        shutdown: AtomicBool::new(false),
        writes: Mutex::new(()),
        pair: Mutex::new(String::new()),
        host: "127.0.0.1:8766".into(),
    });
    let im = image::DynamicImage::ImageRgb8(image::RgbImage::from_fn(64, 64, |x, y| {
        image::Rgb([(x * 4) as u8, (y * 4) as u8, 84])
    }));
    for name in ["reference.png", "1.png", "2.png"] {
        im.save(f.0.join(&id).join(name))?;
    }
    db.execute(
        "INSERT INTO photos(id,s,ext) VALUES(1,?1,'png'),(2,?1,'png')",
        [&id],
    )?;
    v["size"] = json!([64, 64]);
    v["has_job"] = json!(true);
    v["photos"] = json!(2);
    save(&db, &v)?;
    for (action, phase, done) in [
        ("action/review", "found", 1),
        ("action/resume", "complete", 2),
    ] {
        api::request(
            &app,
            &db,
            get(&db, &id)?,
            action,
            &json!({}),
            true,
            json!({}),
            vec![],
        )?;
        for _ in 0..500 {
            if app.runs.lock().unwrap().is_empty() {
                break;
            }
            thread::sleep(Duration::from_millis(10));
        }
        let current = get(&db, &id)?;
        assert_eq!(current["phase"], phase);
        assert_eq!(current["review"], done);
    }
    Ok(())
}
