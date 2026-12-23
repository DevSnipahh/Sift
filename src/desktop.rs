use super::*;
use crate::atlas::Atlas;
use anyhow::Context as _;
use eframe::egui::Context;
use eframe::egui::*;
use std::sync::mpsc;
use std::time::Instant;
const WHITE: Color32 = Color32::from_rgb(246, 246, 248);
pub const SUB: Color32 = Color32::from_rgb(171, 171, 181);
const BLUE: Color32 = Color32::from_rgb(0, 113, 227);
const CYAN: Color32 = Color32::from_rgb(99, 180, 255);
const PANEL: Color32 = Color32::from_rgb(27, 27, 30);
const RAISED: Color32 = Color32::from_rgb(46, 46, 50);
const INK: Color32 = Color32::from_rgb(8, 8, 10);
pub fn pill(ui: &mut Ui, label: &str, active: bool) -> Response {
    let txt = RichText::new(label).size(14.).color(WHITE);
    let response = ui.add(
        Button::new(txt)
            .corner_radius(22)
            .min_size(vec2(0., 35.))
            .fill(if active { BLUE } else { RAISED }),
    );
    let t = ui
        .ctx()
        .animate_bool(response.id.with("hover"), response.hovered());
    if t > 0. {
        ui.painter().rect_filled(
            response.rect,
            20,
            Color32::from_white_alpha((22. * t) as u8),
        );
    }
    response
}
fn card() -> Frame {
    Frame::new().fill(PANEL).corner_radius(20).inner_margin(16)
}
fn label(ui: &mut Ui, s: impl Into<String>) {
    ui.label(RichText::new(s).color(SUB).size(13.));
}
fn title(ui: &mut Ui, s: impl Into<String>) {
    ui.label(RichText::new(s).strong().color(WHITE).size(19.));
}
fn size(b: u64) -> String {
    if b < 1048576 {
        format!("{} KB", b / 1024)
    } else if b < 1073741824 {
        format!("{:.1} MB", b as f64 / 1048576.)
    } else {
        format!("{:.2} GB", b as f64 / 1073741824.)
    }
}
fn name(v: &V) -> String {
    let raw = string(v, "url")
        .trim_end_matches('/')
        .trim_start_matches("https://")
        .trim_start_matches("http://")
        .trim_start_matches("www.");
    if raw.is_empty() {
        "New search".into()
    } else {
        raw.to_owned()
    }
}
fn status(v: &V) -> &str {
    match string(v, "phase") {
        "found" => "Found",
        "scanning" => "Scanning",
        "review" => "Comparing",
        "complete" => "Complete",
        "paused" | "stopped" => "Paused",
        "failed" => "Interrupted",
        _ => "Ready",
    }
}
fn color(image: image::RgbaImage) -> ColorImage {
    ColorImage::from_rgba_unmultiplied(
        [image.width() as usize, image.height() as usize],
        image.as_raw(),
    )
}
fn load(path: &Path, limit: u32) -> Result<ColorImage> {
    let pic = compare::decode(&fs::read(path)?)?;
    Ok(color(
        if pic.width().max(pic.height()) > limit {
            pic.thumbnail(limit, limit)
        } else {
            pic
        }
        .into_rgba8(),
    ))
}
fn draw_image(ui: &Ui, t: &TextureHandle, rect: Rect) {
    let scale = (rect.width() / t.size_vec2().x).min(rect.height() / t.size_vec2().y);
    let dest = Rect::from_center_size(rect.center(), t.size_vec2() * scale);
    ui.painter().image(
        t.id(),
        dest,
        Rect::from_min_max(pos2(0., 0.), pos2(1., 1.)),
        Color32::WHITE,
    );
}
fn command(app: &Arc<App>, id: &str, route: &str, body: V, bytes: Vec<u8>) -> Result<V> {
    let db = store::open(&app.root)?;
    let v = store::get(&db, id)?;
    match api::request(app, &db, v, route, &V::Null, true, body, bytes)? {
        Reply::Data(d, _) => Ok(serde_json::from_slice(&d)?),
        _ => bail!("Unexpected response"),
    }
}
enum Message {
    Photos(String, Result<V>),
    Graph(String, Result<Atlas>),
    Image(PathBuf, Result<ColorImage>),
    Note(Result<String>),
    Usage(Result<V>),
    Imported(Result<()>),
}
struct Desk {
    app: Arc<App>,
    db: Connection,
    id: String,
    v: V,
    library: Vec<V>,
    tab: usize,
    tx: mpsc::Sender<Message>,
    rx: mpsc::Receiver<Message>,
    loader: mpsc::SyncSender<(PathBuf, u32)>,
    cache: HashMap<PathBuf, TextureHandle>,
    waiting: std::collections::HashSet<PathBuf>,
    photos: Vec<V>,
    total: u64,
    selected: Option<i64>,
    offset: u64,
    filter: String,
    format: String,
    formats: Vec<String>,
    page: String,
    group: bool,
    atlas: Atlas,
    graph_key: String,
    pending: bool,
    photo_key: String,
    updated: Instant,
    address: String,
    external: bool,
    sitemap: bool,
    originals: bool,
    workers: u64,
    delay: f64,
    limits: bool,
    pages: u64,
    images: u64,
    show_library: bool,
    delete_id: String,
    show_settings: bool,
    crop: bool,
    crop_start: Option<Pos2>,
    selection: Option<Rect>,
    prefs: V,
    usage: Option<V>,
    measuring: bool,
    note: String,
    reduced: bool,
    logo: TextureHandle,
    importing: bool,
    exporting: bool,
    transition: Instant,
}
pub fn window(app: &Arc<App>) -> Result<()> {
    let icon = image::load_from_memory(include_bytes!("../extension/icon128.png"))?.into_rgba8();
    let options = eframe::NativeOptions {
        viewport: ViewportBuilder::default()
            .with_title("Sift")
            .with_inner_size([1390., 900.])
            .with_min_inner_size([1060., 600.])
            .with_icon(IconData {
                rgba: icon.clone().into_raw(),
                width: 128,
                height: 128,
            }),
        ..Default::default()
    };
    let app = app.clone();
    eframe::run_native(
        "Sift",
        options,
        Box::new(move |cc| {
            let ctx = &cc.egui_ctx;
            let mut style = (*ctx.style()).clone();
            style.visuals = Visuals::dark();
            style.visuals.panel_fill = Color32::BLACK;
            style.visuals.window_fill = PANEL;
            style.visuals.window_corner_radius = CornerRadius::same(20);
            style.visuals.override_text_color = Some(WHITE);
            style.visuals.extreme_bg_color = INK;
            style.visuals.selection.bg_fill = BLUE;
            style.visuals.hyperlink_color = CYAN;
            style.spacing.item_spacing = vec2(9., 10.);
            style.spacing.button_padding = vec2(15., 8.);
            style.spacing.interact_size.y = 30.;
            style
                .text_styles
                .insert(TextStyle::Body, FontId::proportional(15.));
            style
                .text_styles
                .insert(TextStyle::Button, FontId::proportional(14.));
            style.animation_time = 0.16;
            ctx.set_style(style);
            Ok(Box::new(
                Desk::new(app, ctx, color(icon)).map_err(|e| e.into_boxed_dyn_error())?,
            ))
        }),
    )
    .map_err(|e| anyhow::anyhow!("{e}"))
}
impl Desk {
    fn new(app: Arc<App>, ctx: &Context, icon: ColorImage) -> Result<Self> {
        let db = store::open(&app.root)?;
        let library = store::all(&db)?;
        let prefs = store::prefs(&db)?;
        let (tx, rx) = mpsc::channel();
        let (loader, work) = mpsc::sync_channel::<(PathBuf, u32)>(50);
        let done = tx.clone();
        let ui = ctx.clone();
        thread::spawn(move || {
            while let Ok((path, max)) = work.recv() {
                let img = load(&path, max);
                if done.send(Message::Image(path, img)).is_err() {
                    break;
                }
                ui.request_repaint();
            }
        });
        let mut desk = Self {
            app,
            db,
            library,
            tx,
            rx,
            loader,
            cache: HashMap::new(),
            waiting: Default::default(),
            id: String::new(),
            v: V::Null,
            tab: 0,
            photos: vec![],
            total: 0,
            selected: None,
            offset: 0,
            filter: String::new(),
            format: String::new(),
            formats: vec![],
            page: String::new(),
            group: false,
            atlas: Atlas::default(),
            graph_key: String::new(),
            pending: false,
            photo_key: String::new(),
            updated: Instant::now(),
            address: String::new(),
            external: false,
            sitemap: true,
            originals: false,
            workers: 4,
            delay: 0.2,
            limits: false,
            pages: 20,
            images: 200,
            show_library: false,
            delete_id: String::new(),
            show_settings: false,
            crop: false,
            crop_start: None,
            selection: None,
            reduced: truth(&prefs, "reduced"),
            usage: None,
            measuring: false,
            note: String::new(),
            logo: ctx.load_texture("Sift", icon, TextureOptions::LINEAR),
            importing: false,
            exporting: false,
            transition: Instant::now(),
            prefs,
        };
        desk.switch(desk.library[0].clone());
        Ok(desk)
    }
    fn switch(&mut self, v: V) {
        self.id = string(&v, "id").into();
        self.address = string(&v, "url").into();
        let opt = if truth(&v, "has_job") {
            &v
        } else {
            &self.prefs
        };
        self.workers = num(opt, "workers").clamp(1, 8);
        self.delay = opt["delay"].as_f64().unwrap_or(0.2);
        self.originals = truth(opt, "originals");
        self.external = truth(&v, "external_images");
        self.sitemap = v["use_sitemap"] != false;
        self.v = v;
        self.photo_key.clear();
        self.graph_key.clear();
        self.photos.clear();
        self.page.clear();
        self.filter.clear();
        self.format.clear();
        self.formats.clear();
        self.cache.clear();
        self.total = 0;
        self.offset = 0;
        self.selected = None;
        self.group = false;
        self.tab = 0;
        self.atlas = Atlas::default();
        self.note.clear();
        self.show_library = false;
        self.crop = false;
        self.limits = false;
        self.transition = Instant::now();
    }
    fn post(&mut self, path: &str, data: V, bytes: Vec<u8>) {
        match command(&self.app, &self.id, path, data, bytes) {
            Ok(_) => {
                self.note.clear();
                self.refresh();
                self.photo_key.clear();
            }
            Err(e) => self.note = e.to_string(),
        }
    }
    fn action(&mut self, what: &str) {
        self.post(&format!("action/{what}"), json!({}), vec![])
    }
    fn refresh(&mut self) {
        if let Ok(rows) = store::all(&self.db) {
            if let Some(v) = rows.iter().find(|r| r["id"] == self.id) {
                self.v = v.clone();
            }
            self.library = rows;
        }
        self.updated = Instant::now()
    }
    fn texture(&mut self, path: PathBuf, max: u32) -> Option<TextureHandle> {
        if let Some(tex) = self.cache.get(&path) {
            return Some(tex.clone());
        }
        if !self.waiting.contains(&path) && self.loader.try_send((path.clone(), max)).is_ok() {
            self.waiting.insert(path);
        }
        None
    }
    fn update_data(&mut self, ctx: &Context) {
        if self.updated.elapsed() > Duration::from_millis(650) {
            self.refresh()
        }
        while let Ok(m) = self.rx.try_recv() {
            if matches!(&m, Message::Photos(..)) {
                self.pending = false;
            }
            match m {
                Message::Image(path, res) => {
                    self.waiting.remove(&path);
                    if let Ok(img) = res {
                        if !path.starts_with(self.app.root.join(&self.id)) {
                            continue;
                        }
                        if self.cache.len() >= 92 {
                            self.cache.retain(|p, _| p.ends_with("reference.png"));
                        }
                        if path.extension().is_some_and(|s| s != "thumb")
                            && !path.ends_with("reference.png")
                        {
                            self.cache.retain(|p, _| {
                                p.ends_with("reference.png")
                                    || p.extension().is_some_and(|s| s == "thumb")
                            });
                        }
                        self.cache
                            .insert(path, ctx.load_texture("photo", img, TextureOptions::LINEAR));
                    }
                }
                Message::Photos(key, data) if key == self.photo_key => match data {
                    Ok(mut result) => {
                        self.photos = result["items"]
                            .as_array_mut()
                            .map(std::mem::take)
                            .unwrap_or_default();
                        self.formats = result["formats"]
                            .as_array()
                            .into_iter()
                            .flatten()
                            .filter_map(|x| x.as_str().map(str::to_owned))
                            .collect();
                        self.total = num(&result, "total");
                    }
                    Err(e) => self.note = e.to_string(),
                },
                Message::Graph(key, data) if key == self.graph_key => match data {
                    Ok(graph) => self.atlas = graph,
                    Err(e) => self.note = e.to_string(),
                },
                Message::Note(res) => {
                    self.exporting = false;
                    self.note = res.unwrap_or_else(|e| e.to_string());
                }
                Message::Usage(res) => {
                    self.measuring = false;
                    match res {
                        Ok(v) => self.usage = Some(v),
                        Err(e) => self.note = e.to_string(),
                    }
                }
                Message::Imported(res) => {
                    self.importing = false;
                    self.refresh();
                    match res {
                        Ok(()) => {
                            self.switch(self.library[0].clone());
                            self.note = "Library imported".into()
                        }
                        Err(e) => self.note = e.to_string(),
                    }
                }
                _ => {}
            }
        }
        if self.tab < 2 && truth(&self.v, "has_job") {
            let q = json!({"search":self.filter,"ext":self.format,"group":if self.group{"1"}else{"0"},"offset":self.offset.to_string(),"page":self.page});
            let key = format!(
                "{}:{}:{}:{}",
                self.id, q, self.v["photos"], self.v["review"]
            );
            if !self.pending && key != self.photo_key {
                self.pending = true;
                self.photo_key = key.clone();
                let (root, id, tx, c) = (
                    self.app.root.clone(),
                    self.id.clone(),
                    self.tx.clone(),
                    ctx.clone(),
                );
                thread::spawn(move || {
                    let data =
                        store::open(&root).and_then(|db| store::list(&db, &id, "photos", &q));
                    let _ = tx.send(Message::Photos(key, data));
                    c.request_repaint();
                });
            }
        } else if self.tab == 2 {
            let key = format!("{}:{}", self.id, self.v["pages"]);
            if key != self.graph_key {
                self.graph_key = key.clone();
                let (root, id, tx, c) = (
                    self.app.root.clone(),
                    self.id.clone(),
                    self.tx.clone(),
                    ctx.clone(),
                );
                thread::spawn(move || {
                    let data = store::open(&root)
                        .and_then(|db| store::list(&db, &id, "network", &V::Null))
                        .map(|d| Atlas::from_rows(d.as_array().unwrap()));
                    let _ = tx.send(Message::Graph(key, data));
                    c.request_repaint();
                });
            }
        }
    }
    fn upload(&mut self, result: Result<Vec<u8>>) {
        match result {
            Ok(b) if b.len() <= 24 * 1024 * 1024 => {
                self.cache
                    .remove(&self.app.root.join(&self.id).join("reference.png"));
                self.post("reference", json!({}), b)
            }
            Ok(_) => self.note = "Select a reference smaller than 24 MB".into(),
            Err(e) => self.note = e.to_string(),
        }
    }
    fn paste(&mut self) {
        let res = (|| -> Result<Vec<u8>> {
            let mut cb = arboard::Clipboard::new()?;
            let img = cb.get_image()?;
            let mut out = std::io::Cursor::new(Vec::new());
            image::RgbaImage::from_raw(img.width as u32, img.height as u32, img.bytes.into_owned())
                .context("Unsupported clipboard image")?
                .write_to(&mut out, image::ImageFormat::Png)?;
            Ok(out.into_inner())
        })();
        self.upload(res);
    }

    fn sidebar(&mut self, ui: &mut Ui) {
        let exists = truth(&self.v, "has_job");
        let active = truth(&self.v, "running");
        let locked = active || truth(&self.v, "resumable");
        let has_image = self.v["size"].is_array();
        title(ui, "Reference");
        let w = ui.available_width();
        let (rect, res) = ui.allocate_exact_size(
            vec2(w, if exists { 150. } else { 194. }),
            if locked {
                Sense::hover()
            } else {
                Sense::click()
            },
        );
        let p = ui.painter();
        p.rect_filled(rect, 16, INK);
        if has_image {
            if let Some(t) = self.texture(self.app.root.join(&self.id).join("reference.png"), 800) {
                draw_image(ui, &t, rect.shrink(5.));
                if let Some(b) = self.v["crop"].as_array() {
                    let dims = vec2(
                        self.v["size"][0].as_f64().unwrap_or(1.) as f32,
                        self.v["size"][1].as_f64().unwrap_or(1.) as f32,
                    );
                    let scale = ((rect.width() - 10.) / dims.x).min((rect.height() - 10.) / dims.y);
                    let at = rect.center() - dims * scale / 2.;
                    let pos = |i: usize| {
                        at + vec2(
                            b[i].as_f64().unwrap_or_default() as f32,
                            b[i + 1].as_f64().unwrap_or_default() as f32,
                        ) * scale
                    };
                    p.rect_stroke(
                        Rect::from_two_pos(pos(0), pos(2)),
                        2,
                        Stroke::new(1.7_f32, CYAN),
                        StrokeKind::Inside,
                    );
                }
            }
        } else {
            p.rect_stroke(
                rect,
                16,
                Stroke::new(1.0_f32, if res.hovered() { CYAN } else { RAISED }),
                StrokeKind::Inside,
            );
            p.text(
                rect.center() - vec2(0., 30.),
                Align2::CENTER_CENTER,
                "+",
                FontId::proportional(36.),
                CYAN,
            );
            p.text(
                rect.center() + vec2(0., 5.),
                Align2::CENTER_CENTER,
                "Choose an image",
                FontId::proportional(16.),
                WHITE,
            );
            p.text(
                rect.center() + vec2(0., 29.),
                Align2::CENTER_CENTER,
                "or drop a picture here",
                FontId::proportional(13.),
                SUB,
            );
        }
        if !locked {
            if res.clicked() {
                if let Some(path) = rfd::FileDialog::new()
                    .add_filter(
                        "Photos",
                        &["jpg", "jpeg", "png", "webp", "bmp", "tiff", "gif", "ico"],
                    )
                    .pick_file()
                {
                    self.upload(fs::read(path).map_err(Into::into))
                }
            }
            ui.horizontal_wrapped(|ui| {
                if pill(ui, "Paste", false).clicked() {
                    self.paste()
                }
                if has_image {
                    if pill(ui, "Crop", false).clicked() {
                        self.selection = None;
                        self.crop_start = None;
                        self.crop = true
                    }
                    if pill(ui, "Remove", false).clicked() {
                        self.action("remove")
                    }
                }
            });
        }
        ui.separator();
        if exists {
            label(ui, "Website");
            ui.add(Label::new(RichText::new(name(&self.v)).size(17.).strong()).truncate())
                .on_hover_text(string(&self.v, "url"));
            ui.horizontal_wrapped(|ui| {
                if active {
                    if pill(ui, "Pause", true).clicked() {
                        self.action("pause")
                    }
                    if pill(ui, "Stop", false).clicked() {
                        self.action("stop")
                    }
                } else if locked {
                    if pill(
                        ui,
                        if self.v["phase"] == "found" {
                            "Extend search"
                        } else {
                            "Resume"
                        },
                        true,
                    )
                    .clicked()
                    {
                        self.action("resume")
                    }
                } else if has_image
                    && num(&self.v, "photos") > 0
                    && pill(ui, "Compare saved images", true).clicked()
                {
                    self.action("review")
                }
            });
            if active || locked {
                ui.collapsing("Download speed", |ui| {
                    ui.add(Slider::new(&mut self.workers, 1..=8).text("Parallel"));
                    ui.add(
                        Slider::new(&mut self.delay, 0.1..=30.)
                            .logarithmic(true)
                            .suffix(" s")
                            .text("Interval"),
                    );
                    if pill(ui, "Apply", false).clicked() {
                        self.post(
                            "action/speed",
                            json!({"workers":self.workers,"delay":self.delay}),
                            vec![],
                        )
                    }
                });
            }
            ui.separator();
            title(ui, "Search details");
            for (key, n) in [
                ("Mapped pages", "pages"),
                ("Skipped pages", "page_failed"),
                ("Redirects", "page_redirects"),
                ("Merged URLs", "page_merged"),
                ("Images checked", "requests"),
            ] {
                ui.horizontal(|ui| {
                    label(ui, key);
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        ui.label(num(&self.v, n).to_string());
                    });
                });
            }
            if truth(&self.v, "external_images") {
                label(ui, "External images included")
            }
            if !active && num(&self.v, "photos") > 0 {
                ui.separator();
                ui.horizontal_wrapped(|ui| {
                    if pill(ui, "CSV", false).clicked() {
                        self.export("csv")
                    }
                    if pill(ui, "Map JSON", false).clicked() {
                        self.export("map")
                    }
                });
            }
        } else {
            title(ui, "Website");
            ui.add(
                TextEdit::singleline(&mut self.address)
                    .hint_text("example.org")
                    .desired_width(w)
                    .margin(Margin::same(10)),
            );
            ui.horizontal(|ui| {
                if pill(ui, "Whole site", !self.limits).clicked() {
                    self.limits = false
                }
                if pill(ui, "Set limits", self.limits).clicked() {
                    self.limits = true
                }
            });
            if self.limits {
                ui.horizontal(|ui| {
                    ui.add(DragValue::new(&mut self.pages).range(1..=1000000));
                    ui.label("Pages");
                });
                ui.horizontal(|ui| {
                    ui.add(DragValue::new(&mut self.images).range(1..=10000000));
                    ui.label("Image URLs");
                });
            }
            ui.checkbox(&mut self.external, "Include external images");
            ui.checkbox(&mut self.sitemap, "Read public sitemaps");
            ui.checkbox(&mut self.originals, "Prefer original sizes");
            ui.collapsing("Download speed", |ui| {
                ui.add(Slider::new(&mut self.workers, 1..=8).text("Parallel"));
                ui.add(
                    Slider::new(&mut self.delay, 0.1..=30.)
                        .logarithmic(true)
                        .suffix(" s")
                        .text("Interval"),
                );
            });
            if ui
                .add_enabled(
                    !self.address.trim().is_empty(),
                    Button::new("Start search")
                        .fill(BLUE)
                        .min_size(vec2(w, 42.))
                        .corner_radius(22),
                )
                .clicked()
            {
                self.post("action/start",json!({"url":self.address.trim(),"sitemap":self.sitemap,"external":self.external,"workers":self.workers,"delay":self.delay,"originals":self.originals,"max_pages":if self.limits{self.pages}else{0},"max_images":if self.limits{self.images}else{0}}),vec![])
            }
            label(ui, "Only scan public sites you have permission to access.");
        }
    }
    fn progress(&self, ui: &mut Ui) {
        let v = &self.v;
        card().show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            ui.horizontal_wrapped(|ui| {
                let color = if v["phase"] == "found" {
                    Color32::from_rgb(66, 219, 140)
                } else {
                    CYAN
                };
                let (_, r) = ui.allocate_space(vec2(9., 10.));
                ui.painter().circle_filled(r.center(), 4.3, color);
                title(ui, status(v));
                label(
                    ui,
                    format!(
                        "{} photos   ·   {} pages   ·   {}",
                        num(v, "photos"),
                        num(v, "pages"),
                        size(num(v, "bytes"))
                    ),
                );
                if let Some(s) = v["best_score"].as_f64() {
                    ui.label(RichText::new(format!("Best  {s:.2}")).color(color).strong());
                }
            });
            if truth(v, "running") || truth(v, "resumable") && v["phase"] != "found" {
                let fraction =
                    (num(v, "image_done") as f32 / num(v, "image_total").max(1) as f32).min(1.);
                let value = ui.ctx().animate_value_with_time(
                    ui.id().with("progress"),
                    fraction,
                    if self.reduced { 0. } else { 0.25 },
                );
                ui.add(ProgressBar::new(value).desired_height(5.).fill(CYAN));
                ui.horizontal_wrapped(|ui| {
                    label(
                        ui,
                        format!(
                            "{} queued   ·   {} URLs/min",
                            num(v, "image_remaining"),
                            v["rate"].as_f64().unwrap_or_default().round()
                        ),
                    );
                    if truth(v, "cooling_down") {
                        label(ui, format!("Retry in {}s", num(v, "retry_seconds")))
                    } else if let Some(s) = v["eta_seconds"].as_f64() {
                        label(
                            ui,
                            format!("About {} min for current queue", (s / 60.).ceil()),
                        )
                    }
                });
                if !string(v, "current").is_empty() {
                    ui.add(
                        Label::new(RichText::new(string(v, "current")).color(SUB).size(12.))
                            .truncate(),
                    )
                    .on_hover_text(string(v, "current"));
                }
            }
            if !string(v, "error").is_empty() {
                ui.colored_label(Color32::LIGHT_RED, string(v, "error"));
            }
            if !string(v, "reason").is_empty() {
                label(ui, string(v, "reason"));
            }
        });
    }
    fn gallery(&mut self, ui: &mut Ui) {
        ui.horizontal_wrapped(|ui| {
            let mut changed = ui
                .add(
                    TextEdit::singleline(&mut self.filter)
                        .desired_width(220.)
                        .hint_text("Filter image or page URL")
                        .margin(Margin::same(8)),
                )
                .changed();
            ComboBox::from_id_salt("format")
                .selected_text(if self.format.is_empty() {
                    "All formats".into()
                } else {
                    self.format.to_uppercase()
                })
                .show_ui(ui, |ui| {
                    changed |= ui
                        .selectable_value(&mut self.format, String::new(), "All formats")
                        .changed();
                    for f in &self.formats {
                        changed |= ui
                            .selectable_value(&mut self.format, f.clone(), f.to_uppercase())
                            .changed();
                    }
                });
            changed |= ui.checkbox(&mut self.group, "Group sizes").changed();
            if changed {
                self.offset = 0;
            }
            if self.total > 36 {
                if ui
                    .add_enabled(self.offset > 0, Button::new("Previous"))
                    .clicked()
                {
                    self.offset = self.offset.saturating_sub(36)
                }
                label(
                    ui,
                    format!("{} / {}", self.offset / 36 + 1, self.total.div_ceil(36)),
                );
                if ui
                    .add_enabled(self.offset + 36 < self.total, Button::new("Next"))
                    .clicked()
                {
                    self.offset += 36
                }
            }
        });
        if !self.page.is_empty() {
            ui.horizontal(|ui| {
                if pill(ui, "Clear filter", false).clicked() {
                    self.page.clear();
                    self.offset = 0
                }
                ui.add(Label::new(&self.page).truncate())
                    .on_hover_text(&self.page);
            });
        }
        if self.photos.is_empty() {
            ui.vertical_centered(|ui| {
                ui.add_space(80.);
                title(
                    ui,
                    if truth(&self.v, "running") {
                        "Checking public images"
                    } else {
                        "No photos here"
                    },
                );
                label(ui, "Check the filters or open Activity for details.");
            });
            return;
        }
        let cols = (ui.available_width() / 196.).floor().max(2.) as usize;
        let width = (ui.available_width() - 12. * (cols as f32 - 1.) - 10.) / cols as f32;
        let height = width * 0.72 + 54.;
        ScrollArea::vertical()
            .id_salt(("grid", self.offset, &self.id.clone()))
            .show_rows(ui, height, self.photos.len().div_ceil(cols), |ui, range| {
                for row in range {
                    ui.horizontal(|ui| {
                        ui.spacing_mut().item_spacing.x = 12.;
                        for index in row * cols..((row + 1) * cols).min(self.photos.len()) {
                            let item = self.photos[index].clone();
                            let n = num(&item, "id");
                            let path = self.app.root.join(&self.id).join(format!("{n}.thumb"));
                            let tex = self.texture(path, 300);
                            let (rect, res) =
                                ui.allocate_exact_size(vec2(width, height), Sense::click());
                            let p = ui.painter_at(rect);
                            let hover = ui.ctx().animate_bool(res.id.with("focus"), res.hovered());
                            p.rect_filled(rect, 15, Color32::from_gray((35. + hover * 14.) as u8));
                            let image_rect =
                                Rect::from_min_size(rect.min, vec2(width, height - 54.)).shrink(4.);
                            if let Some(t) = tex {
                                draw_image(ui, &t, image_rect)
                            } else {
                                p.rect_filled(image_rect, 10, RAISED);
                            }
                            let bottom = rect.left_bottom() + vec2(11., -36.);
                            let score = item["score"]
                                .as_f64()
                                .map(|x| format!("{x:.1}"))
                                .unwrap_or_else(|| string(&item, "ext").to_uppercase());
                            p.text(
                                bottom,
                                Align2::LEFT_CENTER,
                                score,
                                FontId::proportional(15.),
                                WHITE,
                            );
                            p.text(
                                rect.right_bottom() - vec2(10., 36.),
                                Align2::RIGHT_CENTER,
                                format!("{} × {}", item["width"], item["height"]),
                                FontId::proportional(12.),
                                SUB,
                            );
                            p.text(
                                bottom + vec2(0., 19.),
                                Align2::LEFT_CENTER,
                                string(&item, "page"),
                                FontId::proportional(12.),
                                SUB,
                            );
                            if hover > 0. {
                                p.rect_stroke(
                                    rect,
                                    15,
                                    Stroke::new(1.5_f32, CYAN.gamma_multiply(hover)),
                                    StrokeKind::Inside,
                                );
                            }
                            if res.clicked() {
                                self.selected = Some(n as i64);
                                self.tab = 1;
                                self.transition = Instant::now();
                            }
                            res.on_hover_cursor(CursorIcon::PointingHand)
                                .on_hover_text(string(&item, "page"));
                        }
                    });
                }
            });
    }
    fn viewer(&mut self, ui: &mut Ui) {
        if self.photos.is_empty() {
            label(ui, "No photos in the current selection.");
            return;
        }
        let idx = self
            .photos
            .iter()
            .position(|v| Some(num(v, "id") as i64) == self.selected)
            .unwrap_or_default();
        let item = self.photos[idx].clone();
        let full =
            self.app
                .root
                .join(&self.id)
                .join(format!("{}.{}", item["id"], string(&item, "ext")));
        let tex = self.texture(full.clone(), 1600);
        let width = ui.available_width();
        let h = (ui.available_height() - 118.).max(260.);
        ui.horizontal_top(|ui| {
            let (rect, _) =
                ui.allocate_exact_size(vec2((width - 245.).max(150.), h), Sense::hover());
            ui.painter().rect_filled(rect, 16, INK);
            if let Some(t) = tex {
                let area = rect.shrink(10.);
                draw_image(ui, &t, area);
                if let Some(b) = item["box"].as_array().filter(|b| b.len() == 4) {
                    let dims = vec2(
                        num(&item, "width").max(1) as f32,
                        num(&item, "height").max(1) as f32,
                    );
                    let rendered = t.size_vec2()
                        * (area.width() / t.size_vec2().x).min(area.height() / t.size_vec2().y);
                    let bounds = Rect::from_center_size(area.center(), rendered);
                    let point = |i: usize| {
                        bounds.clamp(
                            bounds.min
                                + vec2(
                                    b[i].as_f64().unwrap_or_default() as f32,
                                    b[i + 1].as_f64().unwrap_or_default() as f32,
                                ) / dims
                                    * rendered,
                        )
                    };
                    let region = Rect::from_two_pos(point(0), point(2));
                    if region.is_positive() {
                        ui.painter().rect_stroke(
                            region,
                            2,
                            Stroke::new(4.0_f32, Color32::BLACK),
                            StrokeKind::Middle,
                        );
                        ui.painter().rect_stroke(
                            region,
                            2,
                            Stroke::new(2.0_f32, CYAN),
                            StrokeKind::Middle,
                        );
                    }
                }
            } else {
                ui.painter().text(
                    rect.center(),
                    Align2::CENTER_CENTER,
                    "Loading photo",
                    FontId::proportional(15.),
                    SUB,
                );
            }
            ui.vertical(|ui| {
                ui.set_width(218.);
                if let Some(s) = item["score"].as_f64() {
                    title(
                        ui,
                        if s >= 90. {
                            "Strong match"
                        } else {
                            "Similarity"
                        },
                    );
                    ui.label(RichText::new(format!("{s:.2} / 100")).size(24.).color(CYAN));
                }
                label(
                    ui,
                    format!(
                        "{} × {}   ·   {}",
                        item["width"],
                        item["height"],
                        string(&item, "ext").to_uppercase()
                    ),
                );
                label(ui, size(num(&item, "bytes")));
                ui.separator();
                if pill(ui, "Open source page", false).clicked() {
                    let u = string(&item, "page");
                    if web::parse(u).is_ok() {
                        if let Err(e) = open::that(u) {
                            self.note = e.to_string()
                        }
                    }
                }
                if pill(ui, "Save photo", true).clicked() {
                    if let Some(dest) = rfd::FileDialog::new()
                        .set_file_name(format!("Sift-{}.{}", item["id"], string(&item, "ext")))
                        .save_file()
                    {
                        if dest.starts_with(&self.app.root) {
                            self.note = "Choose a location outside the library".into()
                        } else if let Err(e) = fs::copy(full, dest) {
                            self.note = e.to_string()
                        } else {
                            self.note = "Photo saved".into()
                        }
                    }
                }
                if pill(ui, "Next photo", false).clicked() {
                    self.selected =
                        Some(num(&self.photos[(idx + 1) % self.photos.len()], "id") as i64)
                }
            });
        });
        ScrollArea::horizontal().id_salt("film").show(ui, |ui| {
            ui.horizontal(|ui| {
                for i in 0..self.photos.len() {
                    let id = num(&self.photos[i], "id");
                    let (rect, res) = ui.allocate_exact_size(vec2(84., 80.), Sense::click());
                    if ui.is_rect_visible(rect) {
                        if let Some(tex) = self.texture(
                            self.app.root.join(&self.id).join(format!("{id}.thumb")),
                            300,
                        ) {
                            draw_image(ui, &tex, rect.shrink(4.))
                        }
                        if i == idx || res.hovered() {
                            ui.painter().rect_stroke(
                                rect,
                                10,
                                Stroke::new(2.0_f32, CYAN),
                                StrokeKind::Inside,
                            );
                        }
                    }
                    if res.clicked() {
                        self.selected = Some(id as i64);
                    }
                }
            });
        });
    }

    fn export(&mut self, kind: &str) {
        if self.exporting {
            return;
        }
        let Some(dest) = rfd::FileDialog::new()
            .set_file_name(format!(
                "sift.{}",
                if kind == "map" { "json" } else { kind }
            ))
            .save_file()
        else {
            return;
        };
        let (root, id, tx, kind) = (
            self.app.root.clone(),
            self.id.clone(),
            self.tx.clone(),
            kind.to_owned(),
        );
        self.exporting = true;
        thread::spawn(move || {
            let r = (|| -> Result<String> {
                ensure!(
                    !dest
                        .parent()
                        .unwrap()
                        .canonicalize()?
                        .starts_with(root.canonicalize()?),
                    "Save outside the library"
                );
                let db = store::open(&root)?;
                match export::send(&db, &root.join(&id), &id, &kind)? {
                    Reply::Data(bytes, _) => fs::write(&dest, bytes)?,
                    Reply::Archive(p) => {
                        let copied = fs::copy(&p, &dest);
                        fs::remove_file(p)?;
                        copied?;
                    }
                    _ => bail!("Export failed"),
                }
                Ok(format!("Saved {}", dest.display()))
            })();
            let _ = tx.send(Message::Note(r));
        });
    }
    fn dialogs(&mut self, ctx: &Context) {
        if self.show_library {
            let mut open = true;
            Window::new("Searches").open(&mut open).collapsible(false).show(ctx,|ui|{
ScrollArea::vertical().max_height(430.).show(ui,|ui|{
for v in self.library.clone(){
let id=string(&v,"id");
ui.horizontal(|ui|{
if pill(ui,&name(&v),id==self.id).clicked(){self.switch(v.clone())}
label(ui,format!("{}  ·  {} photos",status(&v),num(&v,"photos")));
if !truth(&v,"running")&&!self.exporting&&pill(ui,"Delete",false).clicked(){self.delete_id=id.into()}
});
if self.delete_id==id{
ui.horizontal(|ui|{
label(ui,"Permanently remove this search and its files?");
if pill(ui,"Cancel",false).clicked(){self.delete_id.clear()}
if pill(ui,"Remove",false).clicked(){
match command(&self.app,id,"delete",json!({"confirm":id,"url":v["url"],"photos":v["photos"],"has_job":v["has_job"]}),vec![]){
Ok(_)=>{self.refresh();if id==self.id{if let Some(row)=self.library.first(){self.switch(row.clone())}}},
Err(e)=>self.note=e.to_string()
}
self.delete_id.clear()
}
});
}
}
});
});
            if !open {
                self.show_library = false;
                self.delete_id.clear()
            }
        }
        if self.show_settings {
            let mut open = true;
            Window::new("Settings").open(&mut open).collapsible(false).default_width(430.).show(ctx,|ui|{
title(ui,"New searches");
let mut workers=num(&self.prefs,"workers");let mut delay=self.prefs["delay"].as_f64().unwrap_or(0.2);
let mut quality=num(&self.prefs,"quality");let mut reserve=num(&self.prefs,"reserve");let mut originals=truth(&self.prefs,"originals");
ui.add(Slider::new(&mut workers,1..=8).text("Parallel downloads"));
ui.add(Slider::new(&mut delay,0.1..=30.).text("Delay in seconds"));
ui.checkbox(&mut originals,"Prefer original sizes");
ui.add(Slider::new(&mut quality,35..=95).text("JPEG preview quality"));
ui.add(Slider::new(&mut reserve,2..=500).text("Free space reserve in GiB"));
ui.checkbox(&mut self.reduced,"Reduce motion");
self.prefs=json!({"workers":workers,"delay":delay,"quality":quality,"reserve":reserve,"originals":originals,"reduced":self.reduced});
if pill(ui,"Save settings",true).clicked(){self.post("preferences",self.prefs.clone(),vec![]);if self.note.is_empty(){self.show_settings=false}}
ui.separator();title(ui,"Storage");
label(ui,self.app.root.display().to_string());
if let (Ok(f),Ok(t))=(fs2::available_space(&self.app.root),fs2::total_space(&self.app.root)){ui.add(ProgressBar::new(1.-f as f32/t.max(1) as f32).text(format!("{} free of {}",size(f),size(t))));}
if !self.measuring&&pill(ui,"Measure library",false).clicked(){
self.measuring=true;
let (app,id,tx)=(self.app.clone(),self.id.clone(),self.tx.clone());
thread::spawn(move||{let _=tx.send(Message::Usage(command(&app,&id,"storage",json!({}),vec![])));});
}
if let Some(v)=&self.usage{
ScrollArea::vertical().max_height(100.).show(ui,|ui|{
label(ui,format!("Index   {}",size(num(v,"database"))));
for row in &self.library{label(ui,format!("{}   {}",name(row),size(num(&v["sizes"],string(row,"id")))));}
});
}
label(ui,"Close Sift 1 and select its Searches folder to import.");
if !self.library.iter().any(|v|truth(v,"running"))&&!self.importing&&pill(ui,"Import Sift 1 library",false).clicked(){
if let Some(src)=rfd::FileDialog::new().pick_folder(){
self.importing=true;self.show_settings=false;
let (root,tx)=(self.app.root.clone(),self.tx.clone());thread::spawn(move||{let _=tx.send(Message::Imported(import::run(&root,&src)));});
}
}
});
            if !open {
                self.show_settings = false;
            }
        }
        if self.crop {
            let mut open = true;
            Window::new("Crop reference").open(&mut open).collapsible(false).show(ctx,|ui|{
if let Some(t)=self.texture(self.app.root.join(&self.id).join("reference.png"),800){
let d=t.size_vec2();let (r,res)=ui.allocate_exact_size(d*(500./d.x).min(390./d.y),Sense::drag());
draw_image(ui,&t,r);
let unit=|p:Pos2|((r.clamp(p)-r.min)/r.size()).to_pos2();
if res.drag_started(){self.crop_start=ctx.input(|i|i.pointer.press_origin()).map(unit)}
if res.dragged(){if let (Some(a),Some(b))=(self.crop_start,res.interact_pointer_pos()){self.selection=Some(Rect::from_two_pos(a,unit(b)))}}
if let Some(s)=self.selection{
let pos=|p:Pos2|r.min+p.to_vec2()*r.size();
ui.painter().rect_stroke(Rect::from_two_pos(pos(s.min),pos(s.max)),1,Stroke::new(2.0_f32,CYAN),StrokeKind::Inside);
if pill(ui,"Apply crop",true).clicked(){
let dims=&self.v["size"];
let px=|n:f32,i:usize|(n*dims[i].as_f64().unwrap_or_default() as f32).round() as u32;
self.post("crop",json!({"box":[px(s.min.x,0),px(s.min.y,1),px(s.max.x,0),px(s.max.y,1)]}),vec![]);self.crop=false
}
}
if pill(ui,"Use full image",false).clicked(){self.post("crop",json!({"box":null}),vec![]);self.crop=false}
}
});
            if !open {
                self.crop = false
            }
        }
    }
}
impl eframe::App for Desk {
    fn update(&mut self, ctx: &Context, _: &mut eframe::Frame) {
        self.update_data(ctx);
        let motion = if self.reduced { 0.0 } else { 0.16 };
        if ctx.style().animation_time != motion {
            ctx.style_mut(|s| s.animation_time = motion);
        }
        ctx.request_repaint_after(Duration::from_millis(330));
        if self.importing {
            CentralPanel::default().show(ctx, |ui| {
                ui.centered_and_justified(|ui| title(ui, "Importing library…"));
            });
            return;
        }
        if !truth(&self.v, "running") && !truth(&self.v, "resumable") {
            if let Some(p) = ctx.input(|i| i.raw.dropped_files.first().and_then(|f| f.path.clone()))
            {
                self.upload(fs::read(p).map_err(Into::into))
            }
            if !ctx.wants_keyboard_input()
                && ctx.input(|i| i.events.iter().any(|e| matches!(e, Event::Paste(_))))
            {
                self.paste()
            }
        }
        TopBottomPanel::top("bar")
            .frame(Frame::new().inner_margin(14))
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    ui.image((self.logo.id(), vec2(34., 34.)));
                    title(ui, "Sift");
                    if pill(ui, "Searches", false).clicked() {
                        self.show_library = true
                    }
                    ui.add_space(((ui.available_width() - 740.) / 2.).max(0.));
                    for (i, name) in ["All photos", "Matches", "Site map", "Activity"]
                        .iter()
                        .enumerate()
                    {
                        if pill(ui, name, i == self.tab).clicked() {
                            self.tab = i;
                            self.group = i == 1;
                            self.transition = Instant::now();
                            self.offset = 0;
                            self.page.clear();
                            self.filter.clear();
                            self.format.clear();
                            self.selected = None;
                        }
                    }
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if pill(ui, "New search", true).clicked() {
                            match store::new(&self.app.root, &self.db) {
                                Ok(v) => {
                                    self.switch(v);
                                    self.refresh()
                                }
                                Err(e) => self.note = e.to_string(),
                            }
                        }
                        if pill(ui, "Settings", false).clicked() {
                            self.show_settings = true
                        }
                        ui.menu_button(
                            if self.exporting {
                                "Saving…"
                            } else {
                                "Export"
                            },
                            |ui| {
                                for (text, k) in
                                    [("Photos", "zip"), ("Results", "csv"), ("Site map", "map")]
                                {
                                    if ui.button(text).clicked() {
                                        ui.close_menu();
                                        self.export(k)
                                    }
                                }
                            },
                        );
                    });
                });
            });
        if !self.note.is_empty() {
            TopBottomPanel::bottom("notice").show(ctx, |ui| {
                ui.horizontal_wrapped(|ui| {
                    if pill(ui, "Dismiss", false).clicked() {
                        self.note.clear()
                    }
                    ui.label(&self.note);
                });
            });
        }
        CentralPanel::default()
            .frame(Frame::new().fill(Color32::BLACK).inner_margin(12))
            .show(ctx, |ui| {
                let h = ui.available_height();
                ui.horizontal_top(|ui| {
                    card().show(ui, |ui| {
                        ui.set_width(268.);
                        ui.set_height(h - 32.);
                        ScrollArea::vertical().id_salt("controls").show(ui, |ui| {
                            ui.vertical(|ui| {
                                ui.set_width(258.);
                                self.sidebar(ui)
                            })
                        });
                    });
                    ui.vertical(|ui| {
                        if truth(&self.v, "has_job") {
                            self.progress(ui)
                        }
                        let space = ui.available_size() - vec2(32., 32.);
                        card().show(ui, |ui| {
                            ui.set_min_size(space);
                            ui.set_max_size(space);
                            let t = self.transition.elapsed().as_secs_f32() * 5.;
                            if !self.reduced && t < 1. {
                                ui.set_opacity(t);
                                ctx.request_repaint()
                            }
                            if !truth(&self.v, "has_job") {
                                ui.vertical_centered(|ui| {
                                    ui.add_space(space.y * 0.32);
                                    ui.image((self.logo.id(), vec2(82., 82.)));
                                    title(ui, "Start a search");
                                    label(ui, "Choose a reference photo and enter a site address.");
                                });
                                return;
                            }
                            match self.tab {
                                0 => self.gallery(ui),
                                1 => self.viewer(ui),
                                2 => {
                                    if let Some(url) = self.atlas.paint(ui, self.reduced) {
                                        self.page = url;
                                        self.group = false;
                                        self.filter.clear();
                                        self.format.clear();
                                        self.offset = 0;
                                        self.tab = 0;
                                    }
                                }
                                _ => {
                                    title(ui, "Activity");
                                    ScrollArea::vertical().show(ui, |ui| {
                                        for row in
                                            self.v["log"].as_array().into_iter().flatten().rev()
                                        {
                                            if let Some(s) = row.as_str() {
                                                label(ui, s)
                                            }
                                        }
                                    });
                                }
                            }
                        });
                    });
                });
            });
        self.dialogs(ctx);
    }
}
