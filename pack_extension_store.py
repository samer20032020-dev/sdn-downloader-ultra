# -*- coding: utf-8 -*-
"""
Package the SDN Chrome / Edge browser extension into a clean, store-compliant ZIP
ready for upload to Chrome Web Store and Microsoft Edge Add-ons.
Output: dist/SDN_Browser_Extension_Store.zip (manifest.json at ZIP root).
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent
EXT_DIR = ROOT / "extension"
DIST_DIR = ROOT / "dist"
OUT_ZIP = DIST_DIR / "SDN_Browser_Extension_Store.zip"

STORE_FILES = [
    "manifest.json",
    "background.js",
    "content.js",
    "popup.html",
    "popup.js",
    "icons/icon16.png",
    "icons/icon48.png",
    "icons/icon128.png",
]


def pack_extension_store(output_path: Path = OUT_ZIP) -> Path:
    manifest_path = EXT_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("manifest_version") != 3:
        raise ValueError("Chrome Web Store / Edge Add-ons require manifest_version 3")

    missing = [rel for rel in STORE_FILES if not (EXT_DIR / rel).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing required extension files: {missing}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in STORE_FILES:
            zf.write(EXT_DIR / rel, arcname=rel)

    with zipfile.ZipFile(output_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"Corrupt ZIP entry: {bad}")
        names = set(zf.namelist())
        if "manifest.json" not in names:
            raise RuntimeError("manifest.json must be at ZIP root")

    size_kb = output_path.stat().st_size / 1024
    print(f"[✓] Packed Store Extension ZIP: {output_path} ({size_kb:.1f} KB, v{manifest.get('version')})")
    return output_path


if __name__ == "__main__":
    pack_extension_store()
