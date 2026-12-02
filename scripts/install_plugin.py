#!/usr/bin/env python3
"""Build the driver and install it into this user's Tabularis plugin folder.

    python3 scripts/install_plugin.py [--dest DIR]

Tabularis must be restarted (or the plugin reloaded from Settings) afterwards.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def default_dest():
    system = platform.system()
    if system == "Darwin":
        base = Path.home() / "Library/Application Support/tabularis"
    elif system == "Windows":
        base = Path(os.environ["APPDATA"]) / "tabularis"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "tabularis"
    return base / "plugins/drivers/fourd"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dest", type=Path, default=default_dest())
    args = parser.parse_args()
    manifest = json.loads((ROOT / "plugin/.tabularium").read_text(encoding="utf-8"))
    # Tabularis appends .exe on Windows, so the manifest is installed unchanged.
    exe = manifest["executable"] + (".exe" if platform.system() == "Windows" else "")
    args.dest.mkdir(parents=True, exist_ok=True)
    subprocess.run(["go", "build", "-trimpath", "-o", str(args.dest / exe), "."],
                   cwd=ROOT / "cli", env={**os.environ, "CGO_ENABLED": "0"}, check=True)
    shutil.copyfile(ROOT / "plugin/.tabularium", args.dest / ".tabularium")
    shutil.copyfile(ROOT / "LICENSE", args.dest / "LICENSE")
    print(f"installed {manifest['name']} {manifest['version']} driver in {args.dest}")


if __name__ == "__main__":
    sys.exit(main())
