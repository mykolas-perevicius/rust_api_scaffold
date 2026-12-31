#!/usr/bin/env python3
"""Copy the tracked starter files to a new, independent project directory."""

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("destination", type=Path, help="New path ending in the crate name")
parser.add_argument(
    "--no-auth", action="store_true", help="Use one public workspace without accounts"
)
parser.add_argument(
    "--no-jobs", action="store_true", help="Omit the database worker and queue"
)
args = parser.parse_args()
target = args.destination.resolve()
name = target.name
source = Path(__file__).resolve().parents[1]
if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", name):
    parser.error(
        "Use a lowercase letter followed by lowercase letters, digits, _ or - (64 max)"
    )
if target.exists() or source in target.parents:
    parser.error("Choose a new directory outside the starter")
if f'name = "{name}"' in (source / "Cargo.lock").read_text():
    parser.error("Name already used by a package in Cargo.lock")

omit = set()
if args.no_auth:
    omit.add("auth")
if args.no_jobs:
    omit.add("jobs")

modules = {
    "auth": ("src/api/auth.rs", "src/api/auth.json", "migrations/0003_auth.sql"),
    "jobs": (
        "src/jobs.rs",
        "migrations/0004_jobs.sql",
        "migrations/0005_job_retries.sql",
    ),
}


def skip(path):
    for feature in omit:
        paths = modules[feature]
        if path in paths:
            return True
        if path.startswith(".sqlx/"):
            query = json.loads((source / path).read_text())["query"]
            if query in (source / paths[0]).read_text():
                return True
    return False


def customize(text, path):
    if path == "README.md":
        text = re.sub(
            r"## Start a new project.*?(?=<!-- auth -->|## )", "", text, flags=re.S
        )
        for feature in omit:
            text = re.sub(
                rf"<!-- {feature} -->.*?<!-- /{feature} -->\n", "", text, flags=re.S
            )
        if args.no_auth:
            text = re.sub(r"^\| (argon2|tokio) .*\n", "", text, flags=re.M)
            text = text.replace(
                "Open [the request page]",
                "**Public workspace.** Anyone with access can read or change every row.\n\nOpen [the request page]",
            )
    if path == "Cargo.toml":
        defaults = [f for f in modules if f not in omit]
        text = re.sub(
            r"^default = .*", "default = " + json.dumps(defaults), text, flags=re.M
        )
        if args.no_auth:
            text = re.sub(r"^(argon2|tokio) = .*\n", "", text, flags=re.M)
    for feature in omit:
        if path == "Cargo.toml":
            text = re.sub(rf"^{feature} = .*\n", "", text, flags=re.M)
        if path.endswith(".rs"):
            # Feature hooks are single statements or a top-level function.
            guard = re.escape(f'#[cfg(feature = "{feature}")]')
            text = re.sub(
                rf"^[ ]*{guard}\n(?:pub fn .*?^}}\n|[^\n]+\n)",
                "",
                text,
                flags=re.M | re.S,
            )
            text = text.replace(f'#[cfg(not(feature = "{feature}"))]\n', "")
    return text.replace("rust_api_scaffold", name)


files = subprocess.check_output(["git", "ls-files", "-z"], cwd=source, text=True)
target.mkdir(parents=True)
for path in files.split("\0"):
    if not path or path == "scripts/rename.py" or skip(path):
        continue
    dest = target / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    if path.endswith(".rs") or path in {
        "Cargo.toml",
        "Cargo.lock",
        "Dockerfile",
        "README.md",
        "tests/service.py",
    }:
        dest.write_text(customize((source / path).read_text(), path))
    else:
        shutil.copy2(source / path, dest)
if omit:
    # Let Cargo prune transitive dependencies while preserving locked versions.
    subprocess.run(["cargo", "tree", "--depth", "0"], cwd=target, check=True)
    subprocess.run(["cargo", "fmt"], cwd=target, check=True)
print(f"Created {target}. Run docker compose up --build there.")
