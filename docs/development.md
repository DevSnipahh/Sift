# Development

[User guide](guide.md) · [Project overview](../README.md)

## Run an isolated copy

Use a Windows PowerShell session with Python 3.13 and Git. From the repository root, create a virtual environment and a separate library.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py --data-dir .local --port 19882
```

Using a separate directory keeps development searches away from your regular library. Use the power button to shut down before restarting. Pass `--no-browser` for a headless server or `--temporary` for a disposable single session. The browser extension expects port 8766.

## Where to make changes

| Files | Responsibility |
| --- | --- |
| `app.py`, `workspaces.py` | Loopback server, preferences, workspace locks and saved state |
| `crawler.py`, `parser_extra.py`, `offsite.py` | URL scope, discovery, retry scheduling and external images |
| `engine.py`, `matcher.py`, `media_files.py` | Queue checkpoints, image comparisons, decoding and previews |
| `browser_import.py`, `extension/` | Pairing and importing selected public URLs |
| `static/app.js`, `static/sift.js`, `static/index.html` | Search controls, results, viewer and settings |
| `static/progress.js`, `static/site-map.js`, `static/graph-worker.js` | Estimates and page graph |
| `Sift.spec` | Windows executable, static assets and native image libraries |

## Tests and packaging

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe tools\icons.py
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm Sift.spec
.\dist\Sift.exe --data-dir .local\packaged --port 19883
Get-FileHash .\dist\Sift.exe -Algorithm SHA256
```

Use synthetic images and mocked website responses for regression tests. Check a fresh library and a restart with saved work. Verify pause, resume, the 90-point boundary, extension past a match, exports and deletion of a disposable search. Confirm the packaged app can load thumbnails and save preferences.

## Windows installer

Edit `static/logo.svg` and rerun `tools/icons.py` before rebuilding. It renders ten ICO sizes and the extension PNGs. Install Inno Setup 6 and place the dependency license notices for the build in `dist\Sift-notices.txt`. With ISCC on your PATH, run

```powershell
ISCC.exe installer\Sift.iss
Get-FileHash .\dist\Sift-Setup.exe -Algorithm SHA256
```

Keep the installer AppId stable for upgrades. Test a per-user install, launch with an isolated library, quit and uninstall. Verify shortcuts and program files are gone and saved searches remain.

## Contributions

Describe the issue, steps to reproduce it and the checks you ran. Remove personal URLs, screenshots, saved references, pairing codes and database files from reproductions. Keep the local server bound to loopback. Preserve public-address validation, site restrictions and retry delays when changing discovery.

For releases, tag the tested commit, build from the matching application source and publish the executable with dependency notices and SHA-256 checksums. Download the published assets and compare their hashes with the local files.
