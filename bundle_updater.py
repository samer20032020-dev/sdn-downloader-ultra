# -*- coding: utf-8 -*-
"""
SDN Downloader Ultra — Live Hot-Patch Bundle Updater (SPKG1).

Compact gzip-compressed bundle format for instant partial updates (~160 KB)
with per-file SHA-256 verification, anti-traversal guards, atomic staging/swap,
and automatic crash-loop rollback.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

SPKG_MAGIC = b"SPKG1"
BUNDLE_ASSET_NAME = "auramedia-update.spkg"
MIN_CORE_VERSION = "1.0.169"
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB gzip-bomb cap
MAX_BOOT_FAILURES = 2

_SKIP_DIR_NAMES = {"__pycache__", ".git", ".pytest_cache"}
_SKIP_FILE_NAMES = {".DS_Store", "Thumbs.db"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


class BundleVerificationError(RuntimeError):
    """Raised when an SPKG1 hot-patch bundle fails integrity or safety checks."""


class HotpatchRequiresFullUpdateError(BundleVerificationError):
    """Raised when a bundle requires a newer core executable than currently installed."""


def version_key(value) -> Tuple[int, int, int, int]:
    """Return a comparable 4-tuple semantic version, ignoring any leading 'v'."""
    numbers = [int(part) for part in re.findall(r"\d+", str(value or "").lstrip("vV"))[:4]]
    return tuple((numbers + [0, 0, 0, 0])[:4])


def get_live_update_root(base_dir: Optional[os.PathLike | str] = None) -> Path:
    if base_dir is not None:
        return Path(base_dir)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "SDN"
    return Path.home() / "SDN"


def get_live_update_paths(base_dir: Optional[os.PathLike | str] = None) -> Dict[str, Path]:
    root = get_live_update_root(base_dir)
    return {
        "root": root,
        "live_dir": root / "live-update",
        "staging_dir": root / "live-update-staging",
        "backup_dir": root / "live-update-prev",
        "boot_marker": root / "live-update-booting.json",
    }


def can_write_live_update_dir(base_dir: Optional[os.PathLike | str] = None) -> bool:
    """Return True if the live-update root directory can be created and written to."""
    try:
        root = get_live_update_root(base_dir)
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=".sdn-hotpatch-probe-",
            suffix=".tmp",
            dir=str(root),
            delete=True,
        ) as probe:
            probe.write(b"SPKG1")
            probe.flush()
        return True
    except OSError:
        return False


def safe_relative_path(rel_path: str) -> Path:
    """Validate and normalize a POSIX relative path against traversal and injection."""
    if not isinstance(rel_path, str) or not rel_path:
        raise BundleVerificationError("Invalid empty path in bundle")
    if "\x00" in rel_path:
        raise BundleVerificationError(f"Null byte in bundle path: {rel_path!r}")
    if "\\" in rel_path:
        raise BundleVerificationError(f"Backslash disallowed in bundle path: {rel_path!r}")
    if ":" in rel_path:
        raise BundleVerificationError(f"Drive prefix disallowed in bundle path: {rel_path!r}")
    if rel_path.startswith("/"):
        raise BundleVerificationError(f"Absolute path disallowed in bundle: {rel_path!r}")

    parts = rel_path.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise BundleVerificationError(f"Unsafe path segment in bundle: {rel_path!r}")

    return Path(*parts)


def _assert_within_root(root_resolved: Path, candidate_path: Path) -> Path:
    candidate_resolved = candidate_path.resolve()
    try:
        common = os.path.commonpath([str(root_resolved), str(candidate_resolved)])
    except ValueError as exc:
        raise BundleVerificationError(f"Path escapes destination root: {candidate_path}") from exc
    if os.path.normcase(common) != os.path.normcase(str(root_resolved)):
        raise BundleVerificationError(f"Path escapes destination root: {candidate_path}")
    return candidate_resolved


def pack_spkg_bytes(
    version: str,
    file_map: Dict[str, bytes],
    min_core_version: str = MIN_CORE_VERSION,
) -> Tuple[bytes, dict]:
    """Pack a mapping of relative POSIX paths -> raw bytes into gzip-9 SPKG1 bytes."""
    clean_version = str(version or "").strip().lstrip("vV")
    if not clean_version:
        raise BundleVerificationError("Bundle version must not be empty")
    clean_min_core = str(min_core_version or MIN_CORE_VERSION).strip().lstrip("vV")

    normalized: Dict[str, bytes] = {}
    for raw_rel, data in (file_map or {}).items():
        if not isinstance(data, (bytes, bytearray)):
            raise BundleVerificationError(f"File payload for {raw_rel!r} must be bytes")
        rel_posix = safe_relative_path(raw_rel).as_posix()
        if rel_posix in normalized:
            raise BundleVerificationError(f"Duplicate path in bundle: {rel_posix}")
        normalized[rel_posix] = bytes(data)

    if "ui/index.html" not in normalized:
        raise BundleVerificationError("Bundle must include ui/index.html")

    manifest_files: List[dict] = []
    payload_chunks: List[bytes] = []
    for rel_posix in sorted(normalized.keys()):
        data = normalized[rel_posix]
        manifest_files.append(
            {
                "path": rel_posix,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
        payload_chunks.append(data)

    manifest = {
        "format": "SPKG1",
        "version": clean_version,
        "min_core_version": clean_min_core,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": manifest_files,
    }
    meta_bytes = json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    raw_stream = SPKG_MAGIC + struct.pack(">I", len(meta_bytes)) + meta_bytes + b"".join(payload_chunks)
    gz_bytes = gzip.compress(raw_stream, compresslevel=9)
    return gz_bytes, manifest


def pack_directory_to_spkg(
    source_root: Path | str,
    output_path: Path | str,
    version: str,
    include_paths: Iterable[str],
    min_core_version: str = MIN_CORE_VERSION,
) -> dict:
    """Collect specified files/directories under source_root and pack into an SPKG1 file."""
    root = Path(source_root).resolve()
    out_path = Path(output_path)
    file_map: Dict[str, bytes] = {}
    raw_bytes_total = 0

    for item in include_paths:
        rel_clean = str(item).replace("\\", "/").strip("/")
        safe_relative_path(rel_clean)
        full = (root / rel_clean).resolve()
        _assert_within_root(root, full)
        if not full.exists():
            raise FileNotFoundError(f"Required bundle path not found: {full}")

        if full.is_file():
            data = full.read_bytes()
            file_map[rel_clean] = data
            raw_bytes_total += len(data)
        elif full.is_dir():
            for dirpath, dirnames, filenames in os.walk(full):
                dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
                for fname in sorted(filenames):
                    if fname in _SKIP_FILE_NAMES:
                        continue
                    fpath = Path(dirpath) / fname
                    if fpath.suffix.lower() in _SKIP_SUFFIXES:
                        continue
                    rel_posix = fpath.relative_to(root).as_posix()
                    data = fpath.read_bytes()
                    file_map[rel_posix] = data
                    raw_bytes_total += len(data)

    gz_bytes, manifest = pack_spkg_bytes(version, file_map, min_core_version=min_core_version)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".spkg-pack-", suffix=".tmp", dir=str(out_path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(gz_bytes)
            fh.flush()
        os.replace(tmp_name, out_path)
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        except OSError:
            pass
        raise

    # Round-trip self-check
    parse_and_verify_spkg(out_path, expected_version=version)

    bundle_sha256 = hashlib.sha256(gz_bytes).hexdigest()
    return {
        "path": str(out_path),
        "version": manifest["version"],
        "min_core_version": manifest["min_core_version"],
        "file_count": len(manifest["files"]),
        "raw_bytes": raw_bytes_total,
        "compressed_bytes": len(gz_bytes),
        "sha256": bundle_sha256,
    }


def parse_and_verify_spkg(
    spkg_path: Path | str,
    expected_version: Optional[str] = None,
    bundled_version: Optional[str] = None,
) -> Tuple[dict, List[Tuple[str, bytes]]]:
    """Decompress, parse, and cryptographically verify an SPKG1 hot-patch bundle."""
    path = Path(spkg_path)
    if not path.is_file():
        raise BundleVerificationError(f"Bundle file not found: {path}")

    try:
        with gzip.GzipFile(filename=str(path), mode="rb") as gz:
            raw = gz.read(MAX_UNCOMPRESSED_BYTES + 1)
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        raise BundleVerificationError(f"Invalid gzip archive in bundle: {exc}") from exc

    if len(raw) > MAX_UNCOMPRESSED_BYTES:
        raise BundleVerificationError("Bundle exceeds maximum uncompressed safety limit")
    if len(raw) < 9 or raw[:5] != SPKG_MAGIC:
        raise BundleVerificationError("Invalid SPKG1 magic header")

    meta_len = struct.unpack(">I", raw[5:9])[0]
    if meta_len <= 0 or meta_len > len(raw) - 9:
        raise BundleVerificationError("Invalid SPKG1 metadata length")

    try:
        manifest = json.loads(raw[9 : 9 + meta_len].decode("utf-8"))
    except Exception as exc:
        raise BundleVerificationError(f"Malformed SPKG1 manifest JSON: {exc}") from exc

    if not isinstance(manifest, dict):
        raise BundleVerificationError("SPKG1 manifest must be a JSON object")
    if manifest.get("format") != "SPKG1":
        raise BundleVerificationError("Unsupported SPKG manifest format")

    bundle_version = str(manifest.get("version") or "").strip().lstrip("vV")
    if not bundle_version:
        raise BundleVerificationError("SPKG1 manifest missing version")

    if expected_version is not None:
        if version_key(bundle_version) != version_key(expected_version):
            raise BundleVerificationError(
                f"Bundle version mismatch: expected {expected_version}, got {bundle_version}"
            )

    min_core = str(manifest.get("min_core_version") or "").strip().lstrip("vV")
    if bundled_version is not None and min_core:
        if version_key(bundled_version) < version_key(min_core):
            raise HotpatchRequiresFullUpdateError(
                f"Hot-patch v{bundle_version} requires core v{min_core}+ (installed core: v{bundled_version})"
            )

    files_meta = manifest.get("files")
    if not isinstance(files_meta, list) or not files_meta:
        raise BundleVerificationError("SPKG1 manifest contains no files")

    offset = 9 + meta_len
    seen_paths = set()
    extracted: List[Tuple[str, bytes]] = []

    for entry in files_meta:
        if not isinstance(entry, dict):
            raise BundleVerificationError("Invalid file entry in SPKG1 manifest")
        raw_rel = entry.get("path")
        rel_posix = safe_relative_path(raw_rel).as_posix()
        if rel_posix in seen_paths:
            raise BundleVerificationError(f"Duplicate path in SPKG1 manifest: {rel_posix}")
        seen_paths.add(rel_posix)

        size = entry.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise BundleVerificationError(f"Invalid size for {rel_posix}")
        expected_sha = str(entry.get("sha256") or "").lower()
        if not _HEX64_RE.match(expected_sha):
            raise BundleVerificationError(f"Invalid SHA-256 format for {rel_posix}")

        end_offset = offset + size
        if end_offset > len(raw):
            raise BundleVerificationError(f"Truncated payload for {rel_posix}")
        data = raw[offset:end_offset]
        offset = end_offset

        actual_sha = hashlib.sha256(data).hexdigest().lower()
        if actual_sha != expected_sha:
            raise BundleVerificationError(f"SHA-256 mismatch for {rel_posix}")

        extracted.append((rel_posix, data))

    if offset != len(raw):
        raise BundleVerificationError("Unexpected trailing bytes in SPKG1 payload")
    if "ui/index.html" not in seen_paths:
        raise BundleVerificationError("SPKG1 bundle is missing required ui/index.html")

    return manifest, extracted


def stage_spkg_bundle(
    spkg_path: Path | str,
    expected_version: Optional[str] = None,
    bundled_version: Optional[str] = None,
    base_dir: Optional[os.PathLike | str] = None,
) -> dict:
    """Verify an SPKG1 bundle and extract it into the live-update staging directory."""
    manifest, extracted = parse_and_verify_spkg(
        spkg_path,
        expected_version=expected_version,
        bundled_version=bundled_version,
    )
    paths = get_live_update_paths(base_dir)
    paths["root"].mkdir(parents=True, exist_ok=True)
    staging_dir = paths["staging_dir"]

    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    staging_root = staging_dir.resolve()

    for rel_posix, data in extracted:
        rel_path = safe_relative_path(rel_posix)
        dest = staging_dir / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        resolved_dest = _assert_within_root(staging_root, dest)
        resolved_dest.write_bytes(data)

    staged_manifest = dict(manifest)
    staged_manifest["staged_at"] = datetime.now(timezone.utc).isoformat()
    (staging_dir / "manifest.json").write_text(
        json.dumps(staged_manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return staged_manifest


def verify_extracted_dir(target_dir: Path | str) -> dict:
    """Verify every file listed in target_dir/manifest.json against size and SHA-256 on disk."""
    target = Path(target_dir)
    manifest_file = target / "manifest.json"
    if not manifest_file.is_file():
        raise BundleVerificationError(f"Missing manifest.json in {target}")

    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except Exception as exc:
        raise BundleVerificationError(f"Corrupt manifest.json: {exc}") from exc

    if not isinstance(manifest, dict) or manifest.get("format") != "SPKG1":
        raise BundleVerificationError("Invalid extracted bundle manifest")
    files_meta = manifest.get("files")
    if not isinstance(files_meta, list) or not files_meta:
        raise BundleVerificationError("Extracted manifest contains no files")

    target_root = target.resolve()
    seen_paths = set()
    for entry in files_meta:
        if not isinstance(entry, dict):
            raise BundleVerificationError("Invalid entry in extracted manifest")
        rel_posix = safe_relative_path(entry.get("path")).as_posix()
        seen_paths.add(rel_posix)
        size = entry.get("size")
        expected_sha = str(entry.get("sha256") or "").lower()
        if not isinstance(size, int) or isinstance(size, bool) or size < 0 or not _HEX64_RE.match(expected_sha):
            raise BundleVerificationError(f"Invalid metadata for {rel_posix}")

        fpath = _assert_within_root(target_root, target / safe_relative_path(rel_posix))
        if not fpath.is_file():
            raise BundleVerificationError(f"Missing extracted file: {rel_posix}")
        data = fpath.read_bytes()
        if len(data) != size:
            raise BundleVerificationError(f"Size mismatch for extracted file: {rel_posix}")
        if hashlib.sha256(data).hexdigest().lower() != expected_sha:
            raise BundleVerificationError(f"SHA-256 mismatch for extracted file: {rel_posix}")

    if "ui/index.html" not in seen_paths:
        raise BundleVerificationError("Extracted bundle missing required ui/index.html")

    return manifest


def commit_staged_bundle(
    base_dir: Optional[os.PathLike | str] = None,
    fallback_spkg_path: Optional[Path | str] = None,
    expected_version: Optional[str] = None,
    bundled_version: Optional[str] = None,
) -> dict:
    """Re-verify staging directory and atomically promote it to live-update."""
    paths = get_live_update_paths(base_dir)
    staging_dir = paths["staging_dir"]
    live_dir = paths["live_dir"]
    backup_dir = paths["backup_dir"]
    boot_marker = paths["boot_marker"]

    if not (staging_dir / "manifest.json").is_file() and fallback_spkg_path is not None:
        stage_spkg_bundle(
            fallback_spkg_path,
            expected_version=expected_version,
            bundled_version=bundled_version,
            base_dir=base_dir,
        )

    manifest = verify_extracted_dir(staging_dir)

    if backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)

    had_live = live_dir.exists()
    if had_live:
        shutil.move(str(live_dir), str(backup_dir))

    try:
        shutil.move(str(staging_dir), str(live_dir))
    except Exception:
        if had_live and backup_dir.exists() and not live_dir.exists():
            try:
                shutil.move(str(backup_dir), str(live_dir))
            except Exception:
                pass
        raise

    if backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)
    try:
        boot_marker.unlink(missing_ok=True)
    except OSError:
        pass

    return manifest


def activate_live_update(
    bundled_version: str,
    base_dir: Optional[os.PathLike | str] = None,
    inject_sys_path: bool = True,
) -> Optional[dict]:
    """
    Validate and activate an installed live-update directory if newer than bundled_version.
    Includes automatic stale-cleanup and crash-loop rollback protection.
    """
    paths = get_live_update_paths(base_dir)
    live_dir = paths["live_dir"]
    boot_marker = paths["boot_marker"]

    if not (live_dir / "manifest.json").is_file():
        return None

    try:
        manifest = verify_extracted_dir(live_dir)
    except Exception:
        shutil.rmtree(live_dir, ignore_errors=True)
        try:
            boot_marker.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    live_ver = str(manifest.get("version") or "").strip().lstrip("vV")
    if not live_ver or version_key(live_ver) <= version_key(bundled_version):
        shutil.rmtree(live_dir, ignore_errors=True)
        try:
            boot_marker.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    min_core = str(manifest.get("min_core_version") or "").strip().lstrip("vV")
    if min_core and version_key(bundled_version) < version_key(min_core):
        return None

    prev_attempts = 0
    if boot_marker.is_file():
        try:
            marker_data = json.loads(boot_marker.read_text(encoding="utf-8"))
            if isinstance(marker_data, dict) and marker_data.get("version") == live_ver:
                prev_attempts = int(marker_data.get("attempts") or 0)
        except Exception:
            prev_attempts = 0

    if prev_attempts >= MAX_BOOT_FAILURES:
        # Auto-rollback after repeated startup failures before health check
        shutil.rmtree(live_dir, ignore_errors=True)
        try:
            boot_marker.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    try:
        boot_marker.parent.mkdir(parents=True, exist_ok=True)
        boot_marker.write_text(
            json.dumps({"version": live_ver, "attempts": prev_attempts + 1, "ts": time.time()}),
            encoding="utf-8",
        )
    except OSError:
        pass

    live_str = str(live_dir.resolve())
    if inject_sys_path:
        if live_str in sys.path:
            try:
                sys.path.remove(live_str)
            except ValueError:
                pass
        sys.path.insert(0, live_str)

    return {
        "dir": live_str,
        "version": live_ver,
        "manifest": manifest,
    }


def mark_live_update_healthy(base_dir: Optional[os.PathLike | str] = None) -> None:
    """Clear the boot-attempt marker once the app has started successfully."""
    try:
        paths = get_live_update_paths(base_dir)
        paths["boot_marker"].unlink(missing_ok=True)
    except OSError:
        pass
