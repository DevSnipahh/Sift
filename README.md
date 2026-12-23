# Sift

Find the full photograph behind a small preview. Give Sift a crop and a public website, then compare the pictures it discovers against your reference. A blurred preview from the free tier of PimEyes can work as a starting point. Results depend on what the site still publishes.

[Download Sift 2.0.1](https://github.com/DevSnipahh/Sift/releases/tag/v2.0.1) · [User guide](docs/guide.md) · [Build from source](docs/development.md)

| Platform | Download |
| --- | --- |
| Windows x64 | Sift-Setup.exe or the standalone Sift.exe |
| macOS on Apple silicon | Sift-macos-arm64.tar.gz |
| Linux x64 | Sift-linux-desktop.tar.gz |
| Linux x64 server | Sift-linux-server.tar.gz |

The desktop app draws its interface with egui and OpenGL. Search, image comparison, storage and rendering run in a single Rust process. The Linux server has a browser interface and listens on loopback.

## First search

1. Choose a reference image. Crop out unrelated borders and overlays.
2. Enter the website address. Enable external images if the site uses a separate image host.
3. Start the search. All photos opens first. Select a thumbnail to view the full picture and its source.
4. Use Site map to explore connected pages or narrow the gallery to one page.

Sift pauses at a similarity score of 90 or higher. Check the picture yourself. The number measures visual similarity and cannot establish identity. Choose Extend search to continue through the remaining queue.

## Upgrading from 1.x

Close Sift 1 before upgrading. Keep a backup of your Searches folder. Open Settings in Sift 2, choose Import Sift 1 library and select that folder. The two versions use separate indexes. [Read about migration and disk usage](docs/guide.md).

Use Sift only on public sites you have permission to scan. Photos, addresses and reference images stay in your library. Requests to websites and image hosts reveal your network address to them.

MIT licensed. The release includes third-party notices.
