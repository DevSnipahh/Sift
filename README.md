# <img src="static/logo.svg" width="48" height="48" alt=""> Sift

Find the original photo behind a cropped or blurry preview. Give Sift a reference image and a website. It maps public pages, compares the photos on your computer and links each result back to its source.

**[Install Sift for Windows](https://github.com/DevSnipahh/Sift/releases/latest/download/Sift-Setup.exe)** · [Standalone EXE](https://github.com/DevSnipahh/Sift/releases/latest/download/Sift.exe) · [Releases](https://github.com/DevSnipahh/Sift/releases/latest) · [User guide](docs/guide.md) · [Build from source](docs/development.md)

## Your first search

1. Run `Sift-Setup.exe` and open Sift from Start. You can also run `Sift.exe` directly. Both versions use the same local library.
2. Drop in a preview, paste a screenshot or choose a file. A free PimEyes result tile works as a reference. Use **Crop** to remove borders, labels or adjacent results.
3. Enter the website address. Choose **Set limits** for a small trial or **Whole site** for a deeper search. Select **Start scan**.
4. Open **Matches** and click the large photo to compare details. Use **Open source page** to check the context or **Save photo** to keep the downloaded file.

Sift stops a saved search when a photo scores **90 out of 100** or higher. Choose **Extend search** to continue through the remaining queue, for example to look for a larger copy. A score measures visual similarity. It cannot verify identity or guarantee the right photo.

## Explore the results

| View | What you can do |
| --- | --- |
| Matches | Compare the top results and check their dimensions, formats and sources. |
| All photos | Filter by URL or format. Turn off size grouping to see individual copies. |
| Site map | Explore links between pages and select a page to see its photos. |
| Activity | Review recent events and investigate skipped requests. |

## Keep control of your library

Use **New search** to work on another site while a large scan is paused. The power button saves your queues and shuts down the local server. Closing the window alone leaves it running.

A whole-site scan can use gigabytes. Check **Settings** for storage use, free space and thumbnail quality. See [storage and cleanup](docs/guide.md#storage-and-cleanup) before deleting a search.

## Privacy and coverage

Your reference stays on your computer. Sift requests public pages and images directly, so destination servers can see your IP address. Only scan sites you have permission to access. Keep exports private if they contain sensitive photos or URLs.

Sift works with previews you supply. It does not sign in to PimEyes or unlock paid links. Removed pages, private galleries and content loaded by scripts can leave gaps. The [optional browser extension](docs/guide.md#browser-extension) can add visible public images from a page you open.

Released under the [MIT license](LICENSE).
