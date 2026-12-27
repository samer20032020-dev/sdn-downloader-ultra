# -*- coding: utf-8 -*-
"""
Package SDN Downloader Ultra live-updatable assets into a compact SPKG1 hot-patch
bundle (`dist/sdn-update.spkg`) for instant partial updates (~160 KB).
"""

from __future__ import annotations

import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from bundle_updater import (
    BUNDLE_ASSET_NAME,
    MIN_CORE_VERSION,
    pack_directory_to_spkg,
)
from version import APP_VERSION

ROOT = Path(__file__).resolve().parent
OUT_BUNDLE = ROOT / "dist" / BUNDLE_ASSET_NAME

BUNDLE_INCLUDE_PATHS = [
    "ui/index.html",
    "version.py",
    "downloader.py",
    "studio_features.py",
    "app_logger.py",
    "bundle_updater.py",
    "extension",
    "locales",
]


def pack_update_bundle(
    output_path: Path = OUT_BUNDLE,
    version: str = APP_VERSION,
    min_core_version: str = MIN_CORE_VERSION,
) -> dict:
    summary = pack_directory_to_spkg(
        source_root=ROOT,
        output_path=output_path,
        version=version,
        include_paths=BUNDLE_INCLUDE_PATHS,
        min_core_version=min_core_version,
    )
    raw_kb = summary["raw_bytes"] / 1024
    packed_kb = summary["compressed_bytes"] / 1024
    savings = (1.0 - (summary["compressed_bytes"] / max(summary["raw_bytes"], 1))) * 100.0
    print(
        f"[✓] Packed SPKG1 Hot-Patch Bundle: {summary['path']} "
        f"(v{summary['version']}, {summary['file_count']} files, "
        f"{raw_kb:.1f} KB -> {packed_kb:.1f} KB, -{savings:.1f}%, "
        f"sha256={summary['sha256'][:16]}...)"
    )
    return summary


if __name__ == "__main__":
    pack_update_bundle()
