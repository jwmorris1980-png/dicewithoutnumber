"""Create a cold standby snapshot; never starts a second Discord client.

SQLite's backup API gives a consistent database while the primary is running.
Other files are copied live: refresh after quiescing the primary for a cutover.
Secrets are deliberately excluded and must be transferred separately over SSH.
"""
import argparse
from contextlib import closing
import hashlib
import json
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path


def snapshot(root, destination):
    root, destination = Path(root), Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    folders = {"cogs", "services", "scripts", "tests", "web", "locales", "data", "plugins", "image_server"}
    excluded = {"__pycache__", ".git", "venv", ".venv", "node_modules"}
    files = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in excluded for part in relative.parts):
            continue
        if len(relative.parts) > 1 and relative.parts[0] not in folders:
            continue
        if path.name.startswith(".env") or path.suffix in {".pem", ".key", ".log", ".zip", ".pyc", ".db", ".sqlite"}:
            continue
        if path.name.endswith(("-wal", "-shm")) or "bak-" in path.name or path.name == "bot-health.json":
            continue
        files.append((path, relative.as_posix()))
    with tempfile.TemporaryDirectory(prefix="dice-snapshot-") as temporary:
        db = Path(temporary) / "bot_database.db"
        with closing(sqlite3.connect((root / "data/bot_database.db").as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(db)) as target:
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("Database integrity check failed")
        files.append((db, "data/bot_database.db"))
        manifest = {"created_at": int(time.time()), "mode": "cold-standby", "sha256": {}}
        with zipfile.ZipFile(destination, "x", zipfile.ZIP_DEFLATED) as archive:
            for path, name in files:
                content = path.read_bytes()
                archive.writestr(name, content)
                manifest["sha256"][name] = hashlib.sha256(content).hexdigest()
            archive.writestr("standby-manifest.json", json.dumps(manifest, indent=2))
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    result = snapshot(args.root, args.destination)
    print(f"Snapshot verified: {len(result['sha256'])} files, timestamp {result['created_at']}")
