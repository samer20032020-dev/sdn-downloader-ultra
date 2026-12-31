# -*- coding: utf-8 -*-
"""
Package the AuraMedia browser extension into clean, store-compliant ZIP archives ready for:
1. Chrome Web Store, Microsoft Edge Add-ons & Brave (`dist/AuraMedia_Browser_Extension_Store.zip`)
2. Mozilla Firefox Add-ons / AMO (`dist/AuraMedia_Firefox_Extension_AMO.zip`)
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
OUT_ZIP = DIST_DIR / "AuraMedia_Browser_Extension_Store.zip"
OUT_FIREFOX_ZIP = DIST_DIR / "AuraMedia_Firefox_Extension_AMO.zip"

SHARED_ASSET_FILES = [
    "background.js",
    "content.js",
    "popup.html",
    "popup.js",
    "icons/icon16.png",
    "icons/icon48.png",
    "icons/icon128.png",
]

STORE_FILES = ["manifest.json", *SHARED_ASSET_FILES]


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
        if "manifest.json" not in set(zf.namelist()):
            raise RuntimeError("manifest.json must be at ZIP root")

    size_kb = output_path.stat().st_size / 1024
    print(f"[✓] Packed Store Extension ZIP (Chrome/Edge/Brave): {output_path} ({size_kb:.1f} KB, v{manifest.get('version')})")
    return output_path


def pack_firefox_extension_amo(output_path: Path = OUT_FIREFOX_ZIP) -> Path:
    ff_manifest_path = EXT_DIR / "manifest.firefox.json"
    manifest = json.loads(ff_manifest_path.read_text(encoding="utf-8"))
    if manifest.get("manifest_version") != 3:
        raise ValueError("Firefox AMO package expects manifest_version 3")
    gecko = (manifest.get("browser_specific_settings") or {}).get("gecko") or {}
    if not gecko.get("id"):
        raise ValueError("manifest.firefox.json must include browser_specific_settings.gecko.id")

    missing = [rel for rel in SHARED_ASSET_FILES if not (EXT_DIR / rel).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing required Firefox extension files: {missing}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(ff_manifest_path, arcname="manifest.json")
        for rel in SHARED_ASSET_FILES:
            zf.write(EXT_DIR / rel, arcname=rel)

    with zipfile.ZipFile(output_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"Corrupt Firefox ZIP entry: {bad}")
        if "manifest.json" not in set(zf.namelist()):
            raise RuntimeError("manifest.json must be at Firefox ZIP root")

    size_kb = output_path.stat().st_size / 1024
    print(f"[✓] Packed Firefox AMO Extension ZIP: {output_path} ({size_kb:.1f} KB, v{manifest.get('version')})")
    return output_path


if __name__ == "__main__":
    pack_extension_store()
    pack_firefox_extension_amo()
