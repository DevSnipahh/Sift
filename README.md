# Sift

Find the full photograph behind a small preview on a public website. Drop in a screenshot such as a free PimEyes result, enter the site URL and start a search. Sift compares image regions locally. It does not sign in to PimEyes or retrieve locked results.

## Windows

Run Sift.exe. Sift opens a dedicated Edge or Chrome window when available. Use the power button to save and shut down. Closing the window alone leaves the local server running.

Choose Matches to inspect the closest photos. Click the large photo to compare its crop with the reference. All photos includes URL filters and size grouping. Site map shows page connections, redirects and skipped URLs. Activity lists recent scan events.

A similarity score of 90 or higher stops the default saved search and marks it Found. Scores are visual rankings. Check the original before drawing conclusions. Extend search continues any remaining work without stopping again at 90. It cannot recover an unavailable original or guarantee a higher resolution.

## Storage

Settings sets download concurrency, request spacing, size preference, JPEG thumbnail quality and a free space reserve. Lowering preview quality affects new thumbnails only. The usage list counts originals, excluding thumbnails and database overhead. To reclaim space, export anything you want to keep, stop the search and use the trash button in the search selector.

Searches stay under %LOCALAPPDATA%\FrameScout\Searches for compatibility. Close older versions before launching Sift. A separate library can be selected with --data-dir.

## Development

Use Python 3.13 on Windows. Run these commands from the project directory.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py --data-dir .local
.venv\Scripts\python.exe -m unittest discover -s tests
.venv\Scripts\python.exe -m pip install pyinstaller
.venv\Scripts\python.exe -m PyInstaller Sift.spec
```

The executable is written to dist. The optional unpacked Chrome or Edge extension lives in extension. Use Browser in the app to pair it and select public images from a page you have open.

Only scan sites you have permission to access. A homepage redirect can change the target host to a public HTTPS destination. Later page links stay within that site. Private, removed, blocked and dynamically loaded content may be missing. Requests reveal your IP address to destination sites. Your reference stays local. Exports may contain sensitive URLs and photos.
