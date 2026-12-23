use super::desktop::*;
use eframe::egui::*;
use serde_json::Value;
use std::collections::HashMap;
use std::f32::consts::TAU;
#[derive(Default)]
pub struct Atlas {
    points: Vec<Node>,
    edges: Vec<(usize, usize)>,
    pub query: String,
    zoom: f32,
    pan: Vec2,
    spin: Vec2,
    space: bool,
    focus: Option<usize>,
}
struct Node {
    url: String,
    xyz: [f32; 3],
    degree: usize,
    group: usize,
    photos: u64,
}
fn tint(group: usize) -> Color32 {
    let [r, g, b] = [
        [43, 201, 255],
        [173, 131, 255],
        [255, 88, 174],
        [61, 247, 180],
        [255, 162, 63],
        [97, 135, 255],
        [255, 217, 60],
        [255, 94, 83],
    ][group % 8];
    Color32::from_rgb(r, g, b)
}
impl Atlas {
    pub fn from_rows(rows: &[Value]) -> Self {
        let mut points = vec![];
        let mut lookup = HashMap::new();
        let mut groups = HashMap::new();
        for row in rows {
            let url = row["url"].as_str().unwrap_or("");
            let path = url.split('/').nth(3).unwrap_or("");
            let n = groups.len();
            let group = *groups.entry(path).or_insert(n);
            lookup.insert(url, points.len());
            points.push(Node {
                url: url.into(),
                group,
                degree: 0,
                photos: row["images"].as_u64().unwrap_or_default(),
                xyz: [0.; 3],
            });
        }
        let mut edges = vec![];
        let mut seen = std::collections::HashSet::new();
        for (i, row) in rows.iter().enumerate() {
            if let Some(links) = row["links"].as_array() {
                for dest in links {
                    if let Some(&j) = lookup.get(dest.as_str().unwrap_or("")) {
                        if i == j || !seen.insert((i.min(j), i.max(j))) {
                            continue;
                        }
                        points[i].degree += 1;
                        points[j].degree += 1;
                        if edges.len() < 80000 {
                            edges.push((i, j))
                        }
                    }
                }
            }
        }
        let n = points.len();
        let bins = groups.len().min(14).max(1);
        let mut sizes = vec![0; bins];
        for p in &points {
            sizes[p.group % bins] += 1;
        }
        let mut cursor = vec![0; bins];
        for (i, p) in points.iter_mut().enumerate() {
            let g = p.group % bins;
            let a = TAU * g as f32 / bins as f32;
            let k = cursor[g] as f32;
            cursor[g] += 1;
            let r = ((k + 0.25) / sizes[g] as f32).sqrt()
                * if bins == 1 {
                    0.78
                } else {
                    0.23 + 0.28 / (bins as f32).sqrt()
                };
            let radius = if bins == 1 { 0. } else { 0.54 };
            let t = 2.399963 * k + i as f32 * 0.04;
            p.xyz = [
                a.cos() * radius + t.cos() * r,
                a.sin() * radius + t.sin() * r,
                (a * 3.0).cos() * 0.22 + 0.25 * (i as f32 * 1.73).sin(),
            ];
            if i == 0 {
                p.xyz = [0.; 3]
            }
        }
        if n > 1 && n < 550 {
            for _ in 0..55 {
                let mut force = vec![Vec2::ZERO; n];
                for i in 0..n {
                    for j in 0..i {
                        let delta = vec2(
                            points[i].xyz[0] - points[j].xyz[0],
                            points[i].xyz[1] - points[j].xyz[1],
                        );
                        let d = delta.length().max(0.003);
                        let f = delta / d * (0.002 / (d * d + 0.01) / (n as f32).sqrt()).min(0.018);
                        force[i] += f;
                        force[j] -= f;
                    }
                }
                for &(i, j) in &edges {
                    let d = vec2(
                        points[i].xyz[0] - points[j].xyz[0],
                        points[i].xyz[1] - points[j].xyz[1],
                    );
                    let f = d * (0.024 / (points[i].degree.max(points[j].degree) as f32).sqrt());
                    force[i] -= f;
                    force[j] += f;
                }
                for (p, f) in points.iter_mut().zip(force) {
                    p.xyz[0] = p.xyz[0] * 0.992 + f.x;
                    p.xyz[1] = p.xyz[1] * 0.992 + f.y;
                }
            }
            let scale = points
                .iter()
                .map(|p| p.xyz[0].abs().max(p.xyz[1].abs()))
                .fold(0.01f32, f32::max);
            for p in &mut points {
                p.xyz[0] *= 0.89 / scale;
                p.xyz[1] *= 0.89 / scale;
            }
        }
        Self {
            points,
            edges,
            zoom: 1.,
            spin: vec2(0.4, -0.23),
            ..Default::default()
        }
    }
    pub fn paint(&mut self, ui: &mut Ui, reduce: bool) -> Option<String> {
        let mut result = None;
        ui.horizontal_wrapped(|ui| {
            ui.label(
                RichText::new(format!("{} pages", self.points.len()))
                    .size(19.)
                    .strong(),
            );
            ui.label(RichText::new(format!("{} connections", self.edges.len())).color(SUB));
            ui.add(
                TextEdit::singleline(&mut self.query)
                    .desired_width(200.)
                    .hint_text("Find a page URL"),
            );
            if pill(ui, "2D", !self.space).clicked() {
                self.space = false
            }
            if pill(ui, "3D", self.space).clicked() {
                self.space = true
            }
            if pill(ui, "Fit", false).clicked() {
                self.zoom = 1.;
                self.pan = Vec2::ZERO;
                self.spin = vec2(0.4, -0.23);
                self.focus = None
            }
        });
        let (rect, res) = ui.allocate_exact_size(
            vec2(
                ui.available_width(),
                (ui.available_height() - 84.).max(230.),
            ),
            Sense::click_and_drag(),
        );
        let paint = ui.painter_at(rect);
        paint.rect_filled(rect, 18, Color32::from_rgb(8, 9, 18));
        if self.points.is_empty() {
            paint.text(
                rect.center(),
                Align2::CENTER_CENTER,
                "No pages mapped yet",
                FontId::proportional(17.),
                SUB,
            );
            return None;
        }
        if res.dragged() {
            let d = ui.input(|i| i.pointer.delta());
            if self.space && !ui.input(|i| i.modifiers.shift) {
                self.spin.x += d.x * 0.008;
                self.spin.y = (self.spin.y + d.y * 0.008).clamp(-1.55, 1.55)
            } else {
                self.pan += d
            }
        }
        if res.hovered() {
            let scroll = ui.input(|i| i.smooth_scroll_delta.y);
            self.zoom = (self.zoom * (scroll * 0.004).exp()).clamp(0.24, 25.);
        }
        let f = ui.ctx().animate_bool_with_time(
            res.id.with("depth"),
            self.space,
            if reduce { 0. } else { 0.32 },
        );
        let (sy, cy) = (self.spin.x * f).sin_cos();
        let (sp, cp) = (self.spin.y * f).sin_cos();
        let size = rect.height().min(rect.width()) * 0.48 * self.zoom;
        let mut nearest = None;
        let mut best = 16.;
        let mouse = res.hover_pos();
        let mut pos = Vec::with_capacity(self.points.len());
        let search = self.query.to_lowercase();
        for (i, p) in self.points.iter().enumerate() {
            let [x, y, z] = p.xyz;
            let zz = z * cy - x * sy;
            let perspective = 1. / (1. - 0.52 * f * (zz * cp + y * sp));
            let center = rect.center()
                + self.pan
                + vec2(x * cy + z * sy * f, y * cp - zz * sp) * perspective * size;
            if let Some(m) = mouse {
                if center.distance(m) < best {
                    nearest = Some(i);
                    best = center.distance(m)
                }
            }
            pos.push((center, perspective))
        }
        if res.clicked() {
            self.focus = nearest
        }
        let hot = nearest.or(self.focus);
        let mut highlight = std::collections::HashSet::new();
        for &(i, j) in &self.edges {
            let active = Some(i) == hot || Some(j) == hot;
            if !active
                && self.edges.len() > 1500
                && (i * 131 + j * 73) % (self.edges.len() / 750) != 0
            {
                continue;
            }
            if active {
                highlight.insert(i);
                highlight.insert(j);
            }
            let c = if active {
                tint(self.points[i].group).gamma_multiply(0.72)
            } else {
                Color32::from_white_alpha(if hot.is_some() {
                    9
                } else if self.edges.len() > 1200 {
                    12
                } else {
                    36
                })
            };
            paint.line_segment(
                [pos[i].0, pos[j].0],
                Stroke::new(if active { 1.35_f32 } else { 0.7_f32 }, c),
            );
        }
        for (i, p) in self.points.iter().enumerate() {
            let (at, scale) = pos[i];
            if !rect.expand(20.).contains(at) {
                continue;
            }
            let hit = !search.is_empty() && p.url.to_lowercase().contains(&search);
            let active = Some(i) == hot || hit;
            let muted = !active && (!search.is_empty() || hot.is_some() && !highlight.contains(&i));
            let col = if muted {
                Color32::from_rgb(59, 63, 92)
            } else {
                tint(p.group)
            };
            let radius = (2.3 + (p.degree as f32).ln_1p() * 1.14)
                * scale
                * if self.points.len() > 600 {
                    0.5
                } else if self.points.len() > 150 {
                    0.72
                } else {
                    1.
                };
            if !muted && (active || self.points.len() < 1200) {
                for (k, a) in [(3.3, 0.06), (2.1, 0.14), (1.4, 0.23)] {
                    paint.circle_filled(at, radius * k, col.gamma_multiply(a));
                }
            }
            paint.circle_filled(at, radius, col);
            if active {
                paint.circle_stroke(at, radius + 4., Stroke::new(1.7_f32, Color32::WHITE));
            }
            if active || (!muted && i == 0) {
                let label = p.url.trim_end_matches('/').rsplit('/').next().unwrap_or("");
                paint.text(
                    at + vec2(0., radius + 7.),
                    Align2::CENTER_TOP,
                    label.chars().take(35).collect::<String>(),
                    FontId::proportional(13.),
                    Color32::WHITE,
                );
            }
        }
        if let Some(p) = hot.and_then(|i| self.points.get(i)) {
            ui.horizontal(|ui| {
                if pill(ui, "View photos", true).clicked() {
                    result = Some(p.url.clone())
                }
                ui.label(format!("{} images", p.photos));
                ui.add(Label::new(RichText::new(&p.url).color(SUB)).truncate())
                    .on_hover_text(&p.url);
            });
        } else {
            ui.label(
                RichText::new(if self.space {
                    "Drag to orbit   ·   Shift-drag to pan   ·   Scroll to zoom"
                } else {
                    "Drag to pan   ·   Scroll to zoom   ·   Select a page to see its connections"
                })
                .color(SUB),
            );
        }
        result
    }
}
