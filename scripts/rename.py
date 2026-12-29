#!/usr/bin/env python3
"""Copy the tracked starter files to a new, independent project directory."""
import argparse
from pathlib import Path
import re
import shutil
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("destination", type=Path, help="New path ending in the crate name")
args = parser.parse_args()
target = args.destination.resolve()
name = target.name
source = Path(__file__).resolve().parents[1]
if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", name):
    parser.error("Use a lowercase letter followed by lowercase letters, digits, _ or - (64 max)")
if target.exists() or source in target.parents:
    parser.error("Choose a new directory outside the starter")
if f'name = "{name}"' in (source / "Cargo.lock").read_text():
    parser.error("Name already used by a package in Cargo.lock")

files = subprocess.check_output(["git", "ls-files", "-z"], cwd=source, text=True)
target.mkdir(parents=True)
for path in files.split("\0"):
    if not path or path == "scripts/rename.py":
        continue
    dest = target / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    if path in {"Cargo.toml", "Cargo.lock", "Dockerfile", "README.md", "tests/service.py"}:
        text = (source / path).read_text()
        if path == "README.md":
            text = re.sub(r"## Start a new project.*?(?=## )", "", text, flags=re.S)
        dest.write_text(text.replace("rust_api_scaffold", name))
    else:
        shutil.copy2(source / path, dest)
print(f"Created {target}. Run docker compose up --build there.")
