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
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, AtomicUsize, Ordering},
        Arc, Mutex,
    },
    thread,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

mod api;
#[cfg(feature = "desktop")]
mod atlas;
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
    #[cfg(feature = "desktop")]
    {
        let app = Arc::new(App {
            root,
            runs: Mutex::new(HashMap::new()),
            shutdown: AtomicBool::new(false),
            writes: Mutex::new(()),
            pair: Mutex::new(String::new()),
            host: "native".into(),
        });
        desktop::window(&app)?;
        app.shutdown.store(true, Ordering::Release);
        while !app.runs.lock().unwrap().is_empty() {
            thread::sleep(Duration::from_millis(100));
        }
        Ok(())
    }
    #[cfg(not(feature = "desktop"))]
    server::run(root)
}
#[cfg(not(feature = "desktop"))]
mod server;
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
#[cfg(test)]
mod tests;
