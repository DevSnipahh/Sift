from pathlib import Path
import json
import subprocess
import sys

target, output = sys.argv[1:]
host = next(line.split()[1] for line in subprocess.check_output(["rustc", "-vV"], text=True).splitlines() if line.startswith("host:"))
args = ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", host]
if target != "linux-server":
    args.extend(["--features", "desktop"])
metadata = json.loads(subprocess.check_output(args))
sections = ["Sift 2.0 third-party notices"]
for package in sorted(metadata["packages"], key=lambda p: p["name"]):
    if not package["source"]:
        continue
    root = Path(package["manifest_path"]).parent
    texts = []
    for path in sorted(root.iterdir()):
        if path.is_file() and path.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT")):
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
    link = "https://crates.io/crates/" + package["name"] + "/" + package["version"]
    sections.append("\n".join([link, package["license"] or "See package license", *texts]))
Path(output).write_text("\n\n".join(sections), encoding="utf-8")
