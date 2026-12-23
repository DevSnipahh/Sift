use super::*;
use robotstxt::DefaultMatcher;
use scraper::{Html, Selector};
use std::collections::{BTreeSet, HashMap};
use std::io::Read;
use std::net::{IpAddr, ToSocketAddrs};
use std::time::Instant;
use url::Url;

fn public(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(a) => {
            let [x, y, z, _] = a.octets();
            !(a.is_private()
                || a.is_loopback()
                || a.is_link_local()
                || a.is_documentation()
                || x == 0
                || x >= 224
                || (x == 100 && (64..128).contains(&y))
                || (x == 198 && (18..20).contains(&y))
                || (x == 192 && y == 0 && z == 0))
        }
        IpAddr::V6(a) => {
            let s = a.segments();
            s[0] & 0xe000 == 0x2000
                && s[0] != 0x2002
                && !(s[0] == 0x2001 && (s[1] <= 0x1ff || s[1] == 0xdb8))
        }
    }
}
pub fn parse(input: &str) -> Result<Url> {
    let mut url = Url::parse(input)?;
    ensure!(
        matches!(url.scheme(), "http" | "https")
            && url.host_str().is_some()
            && url.username().is_empty()
            && url.password().is_none()
            && url.port().is_none()
            && input.len() < 8192,
        "Expected a public HTTP or HTTPS address"
    );
    if let Some(url::Host::Ipv4(a)) = url.host() {
        ensure!(public(a.into()), "Local address")
    }
    if let Some(url::Host::Ipv6(a)) = url.host() {
        ensure!(public(a.into()), "Local address")
    }
    url.set_fragment(None);
    Ok(url)
}
pub fn same(a: &Url, b: &Url) -> bool {
    a.host_str().unwrap_or("").trim_start_matches("www.")
        == b.host_str().unwrap_or("").trim_start_matches("www.")
}
pub struct Client {
    agent: ureq::Agent,
    rules: Mutex<HashMap<String, String>>,
    pace: Mutex<Instant>,
    pub delay: Mutex<Duration>,
    pub retry: Mutex<HashMap<String, Instant>>,
}
impl Client {
    pub fn new() -> Self {
        let agent = ureq::AgentBuilder::new()
            .redirects(0)
            .timeout(Duration::from_secs(22))
            .resolver(|addr: &str| {
                let ips = addr.to_socket_addrs()?.collect::<Vec<_>>();
                if ips.is_empty() || ips.iter().any(|a| !public(a.ip())) {
                    return Err(std::io::Error::other("Non-public address"));
                }
                Ok(ips)
            })
            .user_agent("Sift/2.0 (+https://github.com/DevSnipahh/Sift)")
            .build();
        Self {
            agent,
            rules: Mutex::new(HashMap::new()),
            pace: Mutex::new(Instant::now()),
            delay: Mutex::new(Duration::from_millis(200)),
            retry: Mutex::new(HashMap::new()),
        }
    }
    fn request(&self, u: &Url) -> Result<ureq::Response> {
        let host = u.host_str().unwrap_or_default();
        let mut pace = self.pace.lock().unwrap();
        thread::sleep(pace.saturating_duration_since(Instant::now()));
        if self
            .retry
            .lock()
            .unwrap()
            .get(host)
            .is_some_and(|t| *t > Instant::now())
        {
            bail!("Retry later")
        }
        *pace = Instant::now() + *self.delay.lock().unwrap();
        drop(pace);
        match self.agent.get(u.as_str()).call() {
            Err(ureq::Error::Status(429 | 503, r)) => {
                let wait = r
                    .header("Retry-After")
                    .and_then(|v| {
                        v.parse::<u64>().ok().or_else(|| {
                            httpdate::parse_http_date(v)
                                .ok()?
                                .duration_since(SystemTime::now())
                                .ok()
                                .map(|d| d.as_secs() + 1)
                        })
                    })
                    .unwrap_or(60)
                    .max(5);
                let until = Instant::now()
                    .checked_add(Duration::from_secs(wait))
                    .context("Invalid retry interval")?;
                self.retry.lock().unwrap().insert(host.into(), until);
                bail!("Retry later")
            }
            other => Ok(other?),
        }
    }
    fn rules(&self, u: &Url) -> Result<String> {
        let origin = u.origin().ascii_serialization();
        let mut rules = self.rules.lock().unwrap();
        if let Some(text) = rules.get(&origin) {
            return Ok(text.clone());
        }
        let mut robots = u.join("/robots.txt")?;
        for _ in 0..6 {
            let text = match self.request(&robots) {
                Ok(r) if r.status() == 200 => {
                    String::from_utf8_lossy(&body(r, 1_000_000)?).to_string()
                }
                Ok(r) if (300..400).contains(&r.status()) => {
                    robots = parse(
                        robots
                            .join(r.header("Location").context("Missing redirect")?)?
                            .as_str(),
                    )?;
                    ensure!(same(u, &robots), "Robots redirect outside site");
                    continue;
                }
                Err(e)
                    if e.downcast_ref::<ureq::Error>()
                        .is_some_and(|x| matches!(x, ureq::Error::Status(404 | 410, _))) =>
                {
                    String::new()
                }
                Err(e) => return Err(e),
                _ => bail!("Robots unavailable"),
            };
            rules.insert(origin, text.clone());
            return Ok(text);
        }
        bail!("Robots redirect loop")
    }
    pub fn get(
        &self,
        site: &Url,
        input: &str,
        kind: i32,
        external: bool,
        landing: bool,
    ) -> Result<(Url, Vec<u8>)> {
        let mut u = parse(input)?;
        for _ in 0..7 {
            ensure!(
                same(site, &u) || (kind == 1 && external) || (landing && u.scheme() == "https"),
                "Outside site"
            );
            if kind != 1 {
                let policy = self.rules(&u)?;
                ensure!(
                    DefaultMatcher::default().one_agent_allowed_by_robots(
                        &policy,
                        "Sift",
                        u.as_str()
                    ),
                    "Blocked by robots.txt"
                );
            }
            let r = self.request(&u)?;
            if (300..400).contains(&r.status()) {
                u = parse(
                    u.join(r.header("Location").context("Missing redirect")?)?
                        .as_str(),
                )?;
                continue;
            }
            ensure!(r.status() == 200, "HTTP {}", r.status());
            return Ok((u, body(r, if kind == 1 { 32_000_000 } else { 8_000_000 })?));
        }
        bail!("Redirect loop")
    }
    pub fn maps(&self, base: &Url) -> Vec<String> {
        let mut list = vec![base.join("/sitemap.xml").unwrap().to_string()];
        if let Ok(rules) = self.rules(base) {
            for line in rules.lines() {
                if let Some((key, value)) = line.split_once(':') {
                    if key.trim().eq_ignore_ascii_case("sitemap") {
                        list.push(value.trim().to_owned())
                    }
                }
            }
        }
        list
    }
}
fn body(r: ureq::Response, max: u64) -> Result<Vec<u8>> {
    let mut data = vec![];
    r.into_reader().take(max + 1).read_to_end(&mut data)?;
    ensure!(data.len() as u64 <= max, "Response too large");
    Ok(data)
}
pub type Links = BTreeSet<String>;
#[derive(Default)]
pub struct Discovery {
    pub pages: Links,
    pub images: Links,
    pub maps: Links,
}
fn image_url(u: &Url) -> bool {
    matches!(
        u.path()
            .rsplit('.')
            .next()
            .unwrap_or("")
            .to_ascii_lowercase()
            .as_str(),
        "jpeg" | "jpg" | "png" | "webp" | "gif" | "bmp" | "tif" | "tiff" | "ico"
    )
}
pub fn family(url: &str) -> String {
    let path = url.split('?').next().unwrap_or(url);
    if let Some((stem, ext)) = path.rsplit_once('.') {
        if let Some((root, size)) = stem.rsplit_once('-') {
            if size
                .split_once('x')
                .is_some_and(|(a, b)| a.parse::<u32>().is_ok() && b.parse::<u32>().is_ok())
            {
                return format!("{root}.{ext}");
            }
        }
    }
    url.to_string()
}
pub fn discover(base: &Url, bytes: &[u8], kind: i32, external: bool, originals: bool) -> Discovery {
    let mut out = Discovery::default();
    let text = String::from_utf8_lossy(bytes);
    if kind == 2 && text.trim_start().starts_with('[') {
        if let Ok(items) = serde_json::from_slice::<Vec<V>>(bytes) {
            for item in &items {
                let mut images = vec![string(item, "source_url")];
                if !originals {
                    if let Some(sizes) = item.pointer("/media_details/sizes").and_then(V::as_object)
                    {
                        images.extend(sizes.values().map(|x| string(x, "source_url")));
                    }
                }
                for address in images {
                    if let Ok(u) = parse(address) {
                        if external || same(base, &u) {
                            out.images.insert(u.to_string());
                        }
                    }
                }
            }
            if items.len() == 100 {
                let page = base
                    .query_pairs()
                    .find(|(k, _)| k == "page")
                    .and_then(|(_, v)| v.parse::<usize>().ok())
                    .unwrap_or(1);
                if page < 1000 {
                    let mut next = base.clone();
                    next.set_query(Some(&format!(
                        "per_page=100&page={}&_fields=source_url,media_details",
                        page + 1
                    )));
                    out.maps.insert(next.to_string());
                }
            }
        }
        return out;
    }
    let doc = Html::parse_document(&text);
    let selector = Selector::parse(
        "a[href],img,source,video,meta,link,loc,[style],[data-bg],[data-src],[data-original]",
    )
    .unwrap();
    if kind == 0 && base.path() == "/" {
        for node in doc.select(&Selector::parse("link[rel]").unwrap()) {
            if node.value().attr("rel") == Some("https://api.w.org/") {
                if let Some(api) = node.value().attr("href").and_then(|h| base.join(h).ok()) {
                    if same(base, &api) && api.path().ends_with("/wp-json/") {
                        if let Ok(url) = api.join(
                            "wp/v2/media?per_page=100&page=1&_fields=source_url,media_details",
                        ) {
                            out.maps.insert(url.to_string());
                        }
                    }
                }
            }
        }
    }
    let mut push = |s: &str, t: i32| {
        let s = s.trim().trim_matches(['\'', '"']);
        if s.is_empty() || s.starts_with('#') {
            return;
        }
        let Ok(raw) = base.join(s) else { return };
        let Ok(u) = parse(raw.as_str()) else { return };
        if t == 1 || image_url(&u) {
            if external || same(base, &u) {
                out.images.insert(u.to_string());
            }
        } else if same(base, &u) {
            if t == 2 {
                out.maps.insert(u.to_string());
            } else if !matches!(
                u.path().rsplit('.').next(),
                Some("pdf" | "zip" | "mp4" | "docx" | "js" | "css")
            ) {
                out.pages.insert(u.to_string());
            }
        }
    };
    for e in doc.select(&selector).take(30000) {
        let attr = |k: &str| e.value().attr(k).unwrap_or("");
        let name = e.value().name();
        if name == "a" {
            push(attr("href"), 0)
        }
        if name == "loc" {
            let parent = e
                .parent()
                .and_then(scraper::ElementRef::wrap)
                .map(|p| p.value().name())
                .unwrap_or_default();
            push(
                &e.text().collect::<String>(),
                if parent == "sitemap" { 2 } else { 0 },
            );
        }
        if name == "link" && matches!(attr("rel"), "image_src" | "icon") {
            push(attr("href"), 1)
        }
        if name == "meta" && (attr("property").contains("image") || attr("name") == "twitter:image")
        {
            push(attr("content"), 1)
        }
        if matches!(name, "img" | "source") {
            push(attr("src"), 1)
        }
        for k in [
            "poster",
            "data-src",
            "data-bg",
            "data-original",
            "data-lazy-src",
            "data-full-url",
            "data-large_image",
        ] {
            push(attr(k), 1)
        }
        for k in ["srcset", "data-srcset", "data-lazy-srcset"] {
            let mut candidates = attr(k)
                .split(',')
                .filter_map(|s| s.split_whitespace().next())
                .collect::<Vec<_>>();
            if originals {
                if let Some(s) = candidates.pop() {
                    push(s, 1)
                }
            } else {
                for s in candidates {
                    push(s, 1)
                }
            }
        }
        for part in attr("style").split("url(").skip(1) {
            if let Some((s, _)) = part.split_once(')') {
                push(s, 1)
            }
        }
    }
    if originals {
        let all = out.images.clone();
        out.images
            .retain(|s| family(s) == *s || !all.contains(&family(s)))
    }
    out
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn boundaries() {
        for u in [
            "http://localhost:23",
            "http://127.0.0.1/",
            "http://169.254.169.254",
            "http://[::1]",
            "file:///etc",
        ] {
            assert!(parse(u).is_err())
        }
        let base = parse("https://gallery.example").unwrap();
        let html=br#"<a href="/news">news</a><a href="https://else.example/">offsite</a><img data-src="https://cdn.example/a.png" srcset="a.jpg 1x, b.jpg 2x">"#;
        let d = discover(&base, html, 0, false, false);
        assert_eq!((d.pages.len(), d.images.len()), (1, 2));
        assert_eq!(discover(&base, html, 0, true, false).images.len(), 3);
    }
}
