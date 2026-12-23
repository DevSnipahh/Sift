# Building Sift

Use stable Rust with Cargo and a platform C toolchain. Windows uses the MSVC toolchain and Windows SDK. On macOS install Xcode command line tools. Linux desktop builds need the X11, Wayland, xkbcommon and OpenGL development packages listed in the [build workflow](../.github/workflows/build.yml).

```sh
cargo fmt --check
cargo test --release --locked
cargo test --release --locked --features desktop
cargo run --release --locked --features desktop -- --data-dir ./scratch-desktop
cargo run --release --locked -- --server --port 19882 --data-dir ./scratch-server
```

Build with `cargo build --release --locked --features desktop` for the desktop or omit the feature for the server. Copy the executable from target/release before switching variants. Both targets use the same binary name.

## Source layout

| Module | Responsibility |
| --- | --- |
| main, store, import | Library lock, SQLite, queue recovery and legacy import |
| scan, web | Worker coordination, redirects, site boundaries and extraction |
| compare | Image decoding and visual similarity |
| api, export | Shared search operations and archive generation |
| desktop, atlas | Native egui window, thumbnails, controls and graph |
| server, static | Loopback HTTP and browser UI |

The desktop calls Rust functions in process. Keep HTTP handling and browser assets exclusive to the server. Check both variants whenever changing the shared search model. Exercise pause, restart, extension past 90 and deletion using a disposable library.

## Packaging

The workflow creates Linux archives and the Apple silicon app bundle. The Windows installer uses Inno Setup 6. Copy the desktop executable as Sift.exe to a staging directory and generate Sift-notices.txt there with `python tools/notices.py windows PATH`. Compile installer/Sift.iss with `/DPayload=ABSOLUTE_STAGING_DIRECTORY`. Python is used for packaging only. Check the executable and archive digests against the release manifest.
