#![cfg_attr(
    all(windows, feature = "desktop", not(debug_assertions)),
    windows_subsystem = "windows"
)]
use anyhow::{bail, ensure, Context, Result};
use rusqlite::Connection;
use serde_json::{json, Value as V};
use std::{
    collections::HashMap,
    fs,
    io::Read,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, AtomicUsize, Ordering},
        Arc, Mutex,
    },
    thread,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tiny_http::{Header, Request, Response, Server};
mod api;
mod compare;
#[cfg(feature = "desktop")]
mod desktop;
mod export;
mod import;
mod scan;
mod store;
mod web;
type Control = AtomicUsize;
struct App {
    root: PathBuf,
    runs: Mutex<HashMap<String, Arc<Control>>>,
    shutdown: AtomicBool,
    writes: Mutex<()>,
    pair: Mutex<String>,
    host: String,
}
fn string<'a>(v: &'a V, key: &str) -> &'a str {
    v[key].as_str().unwrap_or("")
}
fn num(v: &V, key: &str) -> u64 {
    v[key].as_u64().unwrap_or(0)
}
fn truth(v: &V, key: &str) -> bool {
    v[key].as_bool() == Some(true)
}
fn arg(key: &str) -> Option<String> {
    std::env::args().skip_while(|a| a != key).nth(1)
}
fn flag(key: &str) -> bool {
    std::env::args().any(|a| a == key)
}
fn root() -> Result<PathBuf> {
    if let Some(dir) = arg("--data-dir") {
        return Ok(PathBuf::from(dir));
    }
    let p = if cfg!(windows) {
        PathBuf::from(std::env::var("LOCALAPPDATA")?)
    } else if cfg!(target_os = "macos") {
        PathBuf::from(std::env::var("HOME")?).join("Library/Application Support")
    } else {
        std::env::var_os("XDG_DATA_HOME")
            .map(PathBuf::from)
            .unwrap_or(PathBuf::from(std::env::var("HOME")?).join(".local/share"))
    };
    Ok(p.join("Sift").join("v2"))
}
fn main() -> Result<()> {
    if flag("--version") {
        println!("Sift {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
    if flag("--help") {
        println!("sift [--server] [--port 8766] [--data-dir PATH] [--import-v1 PATH]");
        return Ok(());
    }
    let root = std::path::absolute(root()?)?;
    fs::create_dir_all(&root)?;
    let guard = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(root.join(".sift-lock"))?;
    fs2::FileExt::try_lock_exclusive(&guard).context("This library is already open")?;
    store::init(&root)?;
    if let Some(source) = arg("--import-v1") {
        return import::run(&root, Path::new(&source));
    }
    let port = arg("--port").unwrap_or("8766".into()).parse::<u16>()?;
    let server = Server::http(("127.0.0.1", port))
        .or_else(|e| {
            if flag("--port") || flag("--server") {
                Err(e)
            } else {
                Server::http(("127.0.0.1", 0))
            }
        })
        .map_err(|e| anyhow::anyhow!("{e}"))?;
    let host = server.server_addr().to_string();
    let app = Arc::new(App {
        root,
        runs: Mutex::new(HashMap::new()),
        shutdown: AtomicBool::new(false),
        writes: Mutex::new(()),
        pair: Mutex::new(String::new()),
        host,
    });
    let url = format!("http://{}/", app.host);
    fs::write(
        app.root.join(".port"),
        app.host.split(':').next_back().unwrap(),
    )?;
    println!("Sift 2.0 {url}");
    let server = Arc::new(server);
    let mut workers = vec![];
    for _ in 0..6 {
        let s = server.clone();
        let a = app.clone();
        workers.push(thread::spawn(move || {
            while !a.shutdown.load(Ordering::Acquire) {
                if let Ok(Some(r)) = s.recv_timeout(Duration::from_millis(250)) {
                    serve(&a, r)
                }
            }
        }));
    }
    #[cfg(feature = "desktop")]
    if !flag("--server") && !flag("--no-browser") {
        desktop::window(&url, &app)?;
    }
    for w in workers {
        let _ = w.join();
    }
    while !app.runs.lock().unwrap().is_empty() {
        thread::sleep(Duration::from_millis(100));
    }
    let _ = fs::remove_file(app.root.join(".port"));
    Ok(())
}
fn header(name: &str, value: &str) -> Header {
    Header::from_bytes(name.as_bytes(), value.as_bytes()).unwrap()
}
enum Reply {
    Data(Vec<u8>, String),
    File(PathBuf, String),
    Redirect(String),
    Archive(PathBuf),
}
fn data(b: Vec<u8>, mime: &str) -> Reply {
    Reply::Data(b, mime.into())
}
fn output(v: V) -> Result<Reply> {
    Ok(data(serde_json::to_vec(&v)?, "application/json"))
}
fn head<'a>(r: &'a Request, name: &'static str) -> &'a str {
    r.headers()
        .iter()
        .find(|h| h.field.equiv(name))
        .map(|h| h.value.as_str())
        .unwrap_or_default()
}
fn serve(app: &Arc<App>, mut r: Request) {
    let origin = head(&r, "Origin").to_owned();
    let ext = r.url().starts_with("/api/extension/")
        && origin.starts_with("chrome-extension://")
        && origin.len() == 51
        && origin[19..].bytes().all(|c| (b'a'..=b'p').contains(&c));
    let post = r.method().as_str() == "POST";
    let mut headers=vec![header("Cache-Control","no-store"),header("X-Content-Type-Options","nosniff"),header("Referrer-Policy","no-referrer"),header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; img-src 'self' blob: data:")];
    let mut status = 200;
    if ext {
        headers.push(header("Access-Control-Allow-Origin", &origin));
        headers.push(header("Access-Control-Allow-Methods", "GET, POST, OPTIONS"));
        headers.push(header(
            "Access-Control-Allow-Headers",
            "Content-Type, X-FrameScout-Pair",
        ));
    }
    let result = (|| -> Result<Reply> {
        status = 403;
        ensure!(head(&r, "Host") == app.host, "Loopback only");
        if ext {
            if r.method().as_str() == "OPTIONS" {
                return output(json!({}));
            }
            let code = app.pair.lock().unwrap();
            ensure!(
                !code.is_empty() && code.as_str() == head(&r, "X-FrameScout-Pair"),
                "Pair again"
            );
        } else {
            ensure!(!r.url().starts_with("/api/extension/"), "Extension only");
            ensure!(
                origin.is_empty() || origin == format!("http://{}", app.host),
                "Origin rejected"
            );
            ensure!(!post || head(&r, "X-FrameScout") == "1", "Header required");
            ensure!(
                matches!(head(&r, "Sec-Fetch-Site"), "" | "same-origin" | "none")
                    || (!post && r.url() == "/"),
                "Open Sift directly"
            );
        }
        status = 400;
        ensure!(post || r.method().as_str() == "GET", "Invalid method");
        let url = url::Url::parse(&format!("http://{}{}", app.host, r.url()))?;
        let path = url.path();
        if path.starts_with("/static/") {
            return static_asset(path);
        }
        let db = store::open(&app.root)?;
        let mut bytes = Vec::new();
        if post {
            let max = if path.ends_with("/reference") {
                24 * 1024 * 1024
            } else {
                1024 * 1024
            };
            r.as_reader().take(max + 1).read_to_end(&mut bytes)?;
            ensure!(bytes.len() as u64 <= max, "Upload too large");
        }
        let _lock = if post {
            Some(app.writes.lock().unwrap())
        } else {
            None
        };
        let body = if !bytes.is_empty() && !path.ends_with("/reference") {
            serde_json::from_slice(&bytes)?
        } else {
            json!({})
        };
        let q = V::Object(
            url.query_pairs()
                .map(|(k, v)| (k.into_owned(), json!(v)))
                .collect(),
        );
        if path == "/" {
            return Ok(Reply::Redirect(format!(
                "/w/{}/",
                string(&store::all(&db)?[0], "id")
            )));
        }
        if path == "/api/workspaces" {
            if post {
                return output(store::new(&app.root, &db)?);
            }
            let mut list = store::all(&db)?;
            for item in &mut list {
                item.as_object_mut().unwrap().remove("log");
            }
            return output(json!({"items":list,"path":app.root}));
        }
        if path == "/api/pair" && post {
            let mut pair = app.pair.lock().unwrap();
            if pair.is_empty() || truth(&body, "reset") {
                *pair = db.query_row("SELECT lower(hex(randomblob(8)))", [], |row| row.get(0))?;
            }
            return output(json!({"code":*pair}));
        }
        if ext {
            return api::extension(&db, path, &body, post);
        }
        let (id, route) = path
            .strip_prefix("/w/")
            .context("Unknown route")?
            .split_once('/')
            .context("Unknown search")?;
        if route.is_empty() {
            return static_asset("/static/index.html");
        }
        let v = match store::get(&db, id) {
            Ok(x) => x,
            Err(_) => {
                status = 404;
                bail!("Unknown search")
            }
        };
        api::request(
            app,
            &db,
            v,
            route.strip_prefix("api/").context("Invalid request")?,
            &q,
            post,
            body,
            bytes,
        )
    })();
    let result = match result {
        Ok(res) => {
            status = 200;
            res
        }
        Err(e) => data(
            json!({"error":e.to_string()}).to_string().into_bytes(),
            "application/json",
        ),
    };
    let path = r.url().split('?').next().unwrap_or("").to_string();
    let mut temp = None;
    let (reader, len, mime): (Box<dyn Read + Send>, usize, String) = match result {
        Reply::Redirect(to) => {
            headers.push(header("Location", &to));
            status = 302;
            (Box::new(std::io::empty()), 0, "text/plain".into())
        }
        Reply::Data(b, t) => {
            let n = b.len();
            (Box::new(std::io::Cursor::new(b)), n, t)
        }
        Reply::File(ref file, _) | Reply::Archive(ref file) => {
            let mime = if let Reply::File(_, ref t) = result {
                t.clone()
            } else {
                temp = Some(file.clone());
                "application/zip".into()
            };
            if path.ends_with("/original") {
                headers.push(header(
                    "Content-Disposition",
                    &format!(
                        "attachment; filename=photo-{}",
                        file.file_name().unwrap().to_string_lossy()
                    ),
                ))
            }
            let Ok(f) = fs::File::open(file) else {
                let _ = r.respond(Response::empty(404));
                return;
            };
            let size = f.metadata().map(|m| m.len() as usize).unwrap_or_default();
            (Box::new(f), size, mime)
        }
    };
    if status == 200 && path.contains("/export/") {
        let name = if path.ends_with("zip") {
            "Sift.zip"
        } else if path.ends_with("map") {
            "SiteMap.json"
        } else {
            "Photos.csv"
        };
        headers.push(header(
            "Content-Disposition",
            &format!("attachment; filename={name}"),
        ));
    }
    headers.push(header("Content-Type", &mime));
    let _ = r.respond(Response::new(
        tiny_http::StatusCode(status),
        headers,
        reader,
        Some(len),
        None,
    ));
    if let Some(f) = temp {
        let _ = fs::remove_file(f);
    }
}
fn static_asset(path: &str) -> Result<Reply> {
    macro_rules! assets{($($file:literal),*)=>{match path{$(concat!("/static/",$file)=>include_bytes!(concat!("../static/",$file)).as_slice(),)*_=>bail!("Unknown asset")}}}
    let b = assets!(
        "index.html",
        "style.css",
        "sift.css",
        "graph.css",
        "app.js",
        "sift.js",
        "site-map.js",
        "progress.js",
        "graph-worker.js",
        "logo.svg",
        "icons.svg",
        "scene.svg"
    );
    let mime = if path.ends_with(".css") {
        "text/css"
    } else if path.ends_with(".svg") {
        "image/svg+xml"
    } else if path.ends_with(".js") {
        "text/javascript"
    } else {
        "text/html; charset=utf-8"
    };
    Ok(data(b.to_vec(), mime))
}

#[cfg(test)]
mod tests;
