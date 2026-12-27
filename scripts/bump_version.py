#!/usr/bin/env python3
"""Bump the package version in src/falcore/_version.py and refresh uv.lock."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "src" / "falcore" / "_version.py"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$")


def main() -> int:
    if len(sys.argv) != 2 or not SEMVER_RE.match(sys.argv[1]):
        print("Usage: python scripts/bump_version.py <version>  (e.g. 0.3.0 or 0.3.0rc1)", file=sys.stderr)
        return 2

    new_version = sys.argv[1]
    text = VERSION_FILE.read_text(encoding="utf-8")
    updated, count = re.subn(
        r'(__version__\s*=\s*")[^"]+(")',
        rf"\g<1>{new_version}\g<2>",
        text,
        count=1,
    )
    if count != 1:
        print(f"Could not find __version__ assignment in {VERSION_FILE}", file=sys.stderr)
        return 1

    VERSION_FILE.write_text(updated, encoding="utf-8")
    print(f"Updated {VERSION_FILE.relative_to(ROOT)} -> {new_version}")

    if shutil.which("uv"):
        subprocess.run(["uv", "lock"], cwd=ROOT, check=True)
        print("Updated uv.lock")

    print(f"\nNext steps:\n  1. Update CHANGELOG.md\n  2. git commit -am \"chore(release): v{new_version}\"\n  3. git tag -a v{new_version} -m \"v{new_version}\"\n  4. git push origin main v{new_version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
