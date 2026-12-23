use super::*;
use tao::{
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoop},
    window::{Icon, WindowBuilder},
};
pub fn window(url: &str, app: &Arc<App>) -> Result<()> {
    let event_loop = EventLoop::new();
    let icon = image::load_from_memory(include_bytes!("../extension/icon128.png"))?.into_rgba8();
    let window = WindowBuilder::new()
        .with_title("Sift")
        .with_inner_size(tao::dpi::LogicalSize::new(1360., 890.))
        .with_window_icon(Some(Icon::from_rgba(icon.into_raw(), 128, 128)?))
        .build(&event_loop)?;
    let address = url.to_string();
    let local = address.clone();
    let builder = wry::WebViewBuilder::new()
        .with_url(url)
        .with_navigation_handler(move |s| s.starts_with(&address))
        .with_new_window_req_handler(move |s, _| {
            if s.starts_with(&local) {
                return wry::NewWindowResponse::Allow;
            }
            if web::parse(&s).is_ok() {
                #[cfg(windows)]
                let program = "explorer.exe";
                #[cfg(target_os = "linux")]
                let program = "xdg-open";
                #[cfg(target_os = "macos")]
                let program = "open";
                let _ = std::process::Command::new(program).arg(s).spawn();
            }
            wry::NewWindowResponse::Deny
        });
    #[cfg(not(target_os = "linux"))]
    let view = builder.build(&window)?;
    #[cfg(target_os = "linux")]
    let view = {
        use tao::platform::unix::WindowExtUnix;
        use wry::WebViewBuilderExtUnix;
        builder.build_gtk(window.default_vbox().unwrap())?
    };
    let app = app.clone();
    event_loop.run(move |e, _, flow| {
        let _keep = (&view, &window);
        *flow = ControlFlow::WaitUntil(std::time::Instant::now() + Duration::from_millis(400));
        if matches!(
            e,
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            }
        ) {
            app.shutdown.store(true, Ordering::Release)
        }
        if app.shutdown.load(Ordering::Acquire) && app.runs.lock().unwrap().is_empty() {
            let _ = fs::remove_file(app.root.join(".port"));
            *flow = ControlFlow::Exit;
        }
    })
}
