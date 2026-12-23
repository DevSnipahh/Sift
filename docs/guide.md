# Using Sift 2

## Installation

On Windows run Sift-Setup.exe for a per-user installation. Use Installed apps to uninstall. The standalone executable uses the same library. On macOS unpack the archive and move Sift.app to Applications. The app is ad hoc signed and has no Apple notarization. Windows builds are unsigned. On Linux unpack the desktop archive and run ./sift in a graphical session with OpenGL and a desktop file portal.

## Local library

| System | Default directory |
| --- | --- |
| Windows | %LOCALAPPDATA%\Sift\v2 |
| macOS | ~/Library/Application Support/Sift/v2 |
| Linux | $XDG_DATA_HOME/Sift/v2 or ~/.local/share/Sift/v2 |

Use `--data-dir PATH` for another disk. Open each library in one process at a time. Close the app before copying the entire directory for a backup. Uninstalling the program leaves searches in place.

On Windows the old folder is normally `%LOCALAPPDATA%\FrameScout\Searches`. Stop 1.x cleanly, back up that folder and select it in Settings. The command line equivalent is `sift --import-v1 PATH`. Import skips previously imported search IDs. Original files may share disk blocks via hard links. Avoid modifying files inside either library. A cross-volume import needs space for a full copy. Check photo totals and queue status before retiring the old library.

## Search controls

Use a JPEG, PNG, GIF, WebP, BMP, TIFF or ICO reference. Crop by dragging over the area you want to compare. Try the full preview first if the background is distinctive. A different crop can change the ranking considerably.

Choose a page limit and image limit for a trial run. External images allows downloads from hosts linked by pages within the site. The crawler stays within its page scope. Redirects, duplicate destinations and failed fetches count toward requests and can leave fewer pages on the map. A completed queue covers only discoverable links. Scripts, access checks and removed pages can leave gaps.

Pause retains queued work. After restarting, open Searches and resume the saved search. Found means a score reached 90. Extend search continues with the remaining work. Compare saved images runs the matcher again locally after a scan completes.

Settings controls parallel downloads, delay, thumbnail quality and free disk reserve. Quality affects new thumbnails. Full pictures take most of the space. Measure library shows logical sizes, which can include shared files. Export wanted pictures before deleting a search in Searches. Deletion removes the local search and its files.

## Linux server

Unpack the server archive and run

```sh
./sift --server --port 8766 --data-dir "$HOME/sift-library"
```

Connect from your workstation with `ssh -N -L 8766:127.0.0.1:8766 user@host` and open [Sift](http://127.0.0.1:8766/). Keep the service private. It has no multi-user authentication. The optional browser extension works with the server interface.

For systemd, install the executable at /usr/local/bin/sift and the supplied sift.service at /etc/systemd/system/sift.service. Run `sudo systemctl daemon-reload` and `sudo systemctl enable --now sift`. The service uses /var/lib/sift and a dynamic user.
