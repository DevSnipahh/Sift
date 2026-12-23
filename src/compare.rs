use anyhow::{ensure, Result};
use image::{imageops::FilterType, DynamicImage, GenericImageView, ImageReader, RgbImage};
use std::io::Cursor;
pub fn decode(bytes: &[u8]) -> Result<DynamicImage> {
    let reader = ImageReader::new(Cursor::new(bytes)).with_guessed_format()?;
    let (w, h) = reader.into_dimensions()?;
    ensure!(
        w > 0 && h > 0 && w as u64 * h as u64 <= 32_000_000 && w <= 24000 && h <= 24000,
        "Image dimensions exceed limits"
    );
    Ok(ImageReader::new(Cursor::new(bytes))
        .with_guessed_format()?
        .decode()?)
}
pub fn jpeg(pic: &DynamicImage, quality: u8) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut bytes, quality)
        .encode_image(&pic.to_rgb8())?;
    Ok(bytes)
}
pub struct Template {
    thumb: RgbImage,
    ratio: f32,
}
impl Template {
    pub fn new(im: &DynamicImage) -> Self {
        Self {
            thumb: im.resize_exact(16, 16, FilterType::Triangle).to_rgb8(),
            ratio: im.width() as f32 / im.height() as f32,
        }
    }
    fn diff(&self, pic: &RgbImage, rect: [u32; 4], step: u32, limit: f32) -> f32 {
        let [x, y, w, h] = rect;
        let mut sum = 0u32;
        let mut weight = 0u32;
        for v in (0..16).step_by(step as usize) {
            for u in (0..16).step_by(step as usize) {
                let a = self.thumb.get_pixel(u, v);
                let b = pic.get_pixel(x + (2 * u + 1) * w / 32, y + (2 * v + 1) * h / 32);
                let wt = if (3..13).contains(&u) && (3..13).contains(&v) {
                    3
                } else {
                    1
                };
                for k in 0..3 {
                    sum += wt * (a[k] as i32 - b[k] as i32).unsigned_abs().pow(2)
                }
                weight += 3 * wt;
            }
            if sum as f32 > limit * (if step == 1 { 1368. } else { 342. }) {
                return f32::MAX;
            }
        }
        sum as f32 / weight as f32
    }
    pub fn score(&self, im: &DynamicImage) -> (f32, [u32; 4]) {
        let (w, h) = im.dimensions();
        let factor = (384. / w.max(h) as f32).min(1.);
        let pic = im
            .resize_exact(
                ((w as f32 * factor) as u32).max(1),
                ((h as f32 * factor) as u32).max(1),
                FilterType::Triangle,
            )
            .to_rgb8();
        let (pw, ph) = pic.dimensions();
        let mut best = [0, 0, pw, ph];
        let mut err = self.diff(&pic, best, 1, f32::MAX);
        if ((pw as f32 / ph as f32) / self.ratio - 1.).abs() < 0.08 {
            let full = im.resize_exact(16, 16, FilterType::Triangle).to_rgb8();
            err = err.min(self.diff(&full, [0, 0, 16, 16], 1, err));
        }
        let mut size = (ph as f32).min(pw as f32 / self.ratio);
        while size >= 16. && err > 1.0 {
            let b = (size as u32).clamp(1, ph);
            let a = ((size * self.ratio).round() as u32).clamp(1, pw);
            let stride = (a.min(b) / 7).max(2);
            for y in (0..=ph - b).step_by(stride as usize).chain([ph - b]) {
                for x in (0..=pw - a).step_by(stride as usize).chain([pw - a]) {
                    let r = [x, y, a, b];
                    if self.diff(&pic, r, 2, err * 1.35) > err * 1.35 {
                        continue;
                    }
                    let e = self.diff(&pic, r, 1, err);
                    if e < err {
                        best = r;
                        err = e;
                    }
                }
            }
            size *= 0.82;
        }
        let mut step = (best[2].min(best[3]) / 10).max(1) as i32;
        while step > 0 {
            let [x, y, a, b] = best.map(|n| n as i32);
            for dx in [-step, 0, step] {
                for dy in [-step, 0, step] {
                    for ds in [-step, 0, step] {
                        let (l, t, ww, hh) =
                            (x + dx, y + dy, a + (ds as f32 * self.ratio) as i32, b + ds);
                        if l < 0
                            || t < 0
                            || ww < 12
                            || hh < 12
                            || l + ww > pw as i32
                            || t + hh > ph as i32
                        {
                            continue;
                        }
                        let r = [l, t, ww, hh].map(|n| n as u32);
                        let e = self.diff(&pic, r, 1, err);
                        if e < err {
                            err = e;
                            best = r
                        }
                    }
                }
            }
            step /= 2;
        }
        let [x, y, a, b] = best;
        let left = x * w / pw;
        let top = y * h / ph;
        let candidate = im
            .crop_imm(left, top, (x + a) * w / pw - left, (y + b) * h / ph - top)
            .resize_exact(16, 16, FilterType::Triangle)
            .to_rgb8();
        let smoothed = self.diff(&candidate, [0, 0, 16, 16], 1, f32::MAX);
        let mut dot = 0f32;
        let mut energy = 0f32;
        let luma = |pic: &RgbImage, x, y| {
            let p = pic.get_pixel(x, y);
            (p[0] as f32 + 2. * p[1] as f32 + p[2] as f32) * 0.25
        };
        for y in 1..15 {
            for x in 1..15 {
                for (dx, dy) in [(1, 0), (0, 1)] {
                    let delta =
                        |pic: &RgbImage| luma(pic, x + dx, y + dy) - luma(pic, x - dx, y - dy);
                    let a = delta(&self.thumb);
                    let b = delta(&candidate);
                    energy += a * a + b * b;
                    dot += a * b;
                }
            }
        }
        let structure = ((2. * dot + 9800.) / (energy + 9800.)).clamp(0., 1.);
        let score = (100. * (-smoothed / 5800.).exp() * (0.65 + 0.35 * structure)).clamp(0., 100.);
        (
            (score * 100.).round() / 100.,
            [x * w / pw, y * h / ph, (x + a) * w / pw, (y + b) * h / ph],
        )
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_same_palette_with_different_structure() {
        let a = RgbImage::from_fn(64, 64, |x, _| {
            image::Rgb([if x < 32 { 115 } else { 145 }; 3])
        });
        let b = RgbImage::from_fn(64, 64, |_, y| {
            image::Rgb([if y < 32 { 115 } else { 145 }; 3])
        });
        let im = DynamicImage::ImageRgb8(a);
        let t = Template::new(&im);
        assert!(t.score(&im).0 >= 99.);
        assert!(t.score(&DynamicImage::ImageRgb8(b)).0 < 90.);
    }
    #[test]
    fn exact_and_unrelated() {
        let a = DynamicImage::new_rgb8(48, 48);
        let b = DynamicImage::ImageRgb8(RgbImage::from_pixel(100, 50, image::Rgb([255; 3])));
        let t = Template::new(&a);
        assert!(t.score(&a).0 >= 90.);
        assert!(t.score(&b).0 < 20.);
        assert!(decode(b"invalid").is_err());
    }
}
