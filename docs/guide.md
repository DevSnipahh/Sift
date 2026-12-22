# Using Sift

[Download the Windows release](https://github.com/DevSnipahh/Sift/releases/latest) · [Back to the README](../README.md)

## Install and verify

Download `Sift-Setup.exe` and `SHA256SUMS.txt` from the same release. For a standalone copy, choose `Sift.exe` and substitute that filename below. Both Windows downloads are unsigned. In PowerShell, open the download folder and run

```powershell
Get-FileHash .\Sift-Setup.exe -Algorithm SHA256
```

Compare the full hash with the line for `Sift.exe` in the checksum file. If they differ, discard the download and check the release version. A matching checksum confirms the file matches the published bytes. It does not authenticate the publisher.

Close an older running version with its power button before starting the new one. Sift opens a dedicated Edge or Chrome window when available and falls back to your default browser.

The installer adds Sift to the Start menu for your Windows account. The default installation folder is `%LOCALAPPDATA%\Programs\Sift`. Choose a dedicated program folder separate from your library. Changing the program location leaves the library where it is.

## Uninstall

Close Sift with its power button. Open **Windows Settings > Apps > Installed apps > Sift > Uninstall**. Program files and shortcuts are removed. Your searches, references, downloaded photos and preferences stay on disk for reinstallation. To reclaim that space too, export and remove unwanted searches in Sift before uninstalling. If you loaded the optional extension, remove it in your browser.

## Choose a search scope

Start with the full preview. If results share a border or a background instead of the detail you want, crop to a distinctive part of the picture. **Find face** suggests a crop. Review the selection before scanning.

**Whole site** follows public links and declared sitemaps. A homepage redirect can change the starting site to a public HTTPS destination. Check the resulting URL. Subsequent page discovery stays on that site, including its www alias.

Under **Scan options**, enable off-site image hosts if the site serves photos from a separate domain. This expands image downloads while keeping page discovery on the site. Leave both parsers enabled for pages with unusual markup.

## Read the progress numbers

The page queue counts URLs. Multiple addresses can redirect to one page, and some addresses fail. For example, 100 discovered URLs with 12 aliases and 3 failures can yield 85 mapped pages. Open page coverage to inspect redirects, skipped pages and pending URLs.

The image estimate uses known URLs and recent throughput. New pages can increase the estimate. Duplicate files and failed requests reduce the number of saved photos. A zero image queue can be temporary while page discovery continues.

## Pause, resume and extend

- **Pause** holds the current search. **Resume** continues it.
- **Stop** ends the active run while preserving saved work. Stop before exporting a running search or importing browser images.
- **Found** means a saved search reached 90. **Extend search** uses remaining work and disables the automatic stop for that continuation. An exhausted queue has no further photos to check.
- **New search** creates an independent workspace. Use the search selector to return to a previous one.
- The power button shuts down the local server. Reopen Sift and choose **Resume** for unfinished searches.

## Storage and cleanup

The default library is `%LOCALAPPDATA%\FrameScout\Searches`. The folder name preserves compatibility with earlier versions. Back up the entire folder with Sift shut down.

| Setting | Effect |
| --- | --- |
| Largest size only | Reduces downloads of resized variants on each page. Leave it off to compare every available size. |
| Group sizes | Changes the gallery display only. It frees no disk space. |
| Preview quality | Compresses newly generated JPEG thumbnails. Existing files and downloaded originals stay unchanged. |
| Keep free in GiB | Stops saving when available space falls below the chosen reserve. |
| Downloads and interval | Control parallel work and the time between request starts. Increase the interval if a site asks you to slow down. |

Settings shows the library path and drive usage. The search list initially counts original image bytes. Choose **Measure all files** to include previews, references and database files. This adds up file lengths in each search folder. The drive bar also includes files outside Sift. Measurements can change during active downloads.

To reclaim space, stop the search, export what you want to keep and verify the export. Open the search selector and choose the trash icon. Deletion removes that search's reference, photos, map and queue. A photo export cannot restore a resumable queue.

To put a separate library on a larger drive, start Sift with a different data directory. This leaves existing searches in place.

```powershell
.\Sift.exe --data-dir "D:\Sift Library"
```

## Browser extension

1. Find the `extension` folder in the Sift installation directory or extract the source ZIP from the same release.
2. Open `chrome://extensions` or `edge://extensions`. Enable Developer mode, choose **Load unpacked** and select the extracted `extension` folder containing `manifest.json`.
3. Run Sift on its default port, 8766. Select **Browser** and enter the pairing code in the extension. Keep the code private and pair again after restarting.
4. Stop the destination search. Open a public page on that site, select visible images in the extension and add them to the saved search. Resume in Sift.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No matching photo | Check the final site URL, skipped pages, limits and off-site image setting. Try another crop against saved images when the search is complete. |
| HTTP 429 or 503 | Leave the queue saved while Sift waits and retries. Reduce concurrency or increase the request interval. |
| Old interface opens | Shut down the previous local server with the power button, then reopen Sift. |
| Extension cannot connect | Check port 8766, the current pairing code and the selected search. |
| Storage reserve reached | Free space on the library drive and resume the saved search. |
