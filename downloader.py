# -*- coding: utf-8 -*-
"""Reliable yt-dlp based media engine used by the desktop application."""

from __future__ import annotations

import glob
import hashlib
import html as _html
import importlib
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


def _user_ytdlp_path() -> str:
    """Directory holding an optional user-updated copy of yt-dlp."""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".cache"
    return str(root / "SDN" / "yt_dlp_update")


def _read_ytdlp_version_file(pkg_dir: str) -> str:
    try:
        vfile = os.path.join(pkg_dir, "version.py")
        if os.path.isfile(vfile):
            text = Path(vfile).read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
            if m:
                return m.group(1).strip()
    except Exception:
        pass
    return ""


def _parse_ver_nums(ver: str) -> tuple[int, ...]:
    nums = [int(p) for p in re.findall(r"\d+", str(ver or ""))]
    return tuple(nums) if nums else (0,)


def _activate_user_ytdlp() -> None:
    """Activate user-updated yt-dlp ONLY when strictly newer than the bundled version."""
    override = _user_ytdlp_path()
    override_pkg = os.path.join(override, "yt_dlp")
    if not os.path.isfile(os.path.join(override_pkg, "__init__.py")):
        return
    user_ver = _read_ytdlp_version_file(override_pkg)
    bundled_ver = ""
    try:
        import importlib.util
        spec = importlib.util.find_spec("yt_dlp")
        if spec and spec.submodule_search_locations:
            bundled_ver = _read_ytdlp_version_file(list(spec.submodule_search_locations)[0])
    except Exception:
        pass
    # Never allow an older or broken cached yt_dlp_update (e.g. 2026.12.06) to downgrade bundled yt_dlp!
    if user_ver and (not bundled_ver or _parse_ver_nums(user_ver) > _parse_ver_nums(bundled_ver)):
        sys.path.insert(0, override)


_activate_user_ytdlp()

import yt_dlp

try:
    from app_logger import setup_logger
except ImportError:
    import logging as _logging

    def setup_logger(name="SDN"):
        _logging.basicConfig(level=_logging.DEBUG)
        return _logging.getLogger(name)

_log = setup_logger("SDN.Downloader")



ProgressCallback = Callable[[dict[str, Any]], None]
StatusCallback = Callable[[str], None]

AUDIO_EXTENSIONS = {
    ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav", ".wma",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".flv", ".3gp", ".ts",
}
IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".tiff", ".tif", ".heic", ".svg",
}
_DIRECT_FILE_EXTENSIONS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".pdf", ".apk", ".exe", ".msi",
    ".iso", ".dmg", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
}
MEDIA_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS
_MIME_TO_EXT = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "image/avif": "avif",
    "image/svg+xml": "svg",
    "image/heic": "heic",
    "image/tiff": "tiff",
    "application/pdf": "pdf",
    "application/zip": "zip",
    "application/x-zip-compressed": "zip",
    "application/x-rar-compressed": "rar",
    "application/vnd.rar": "rar",
    "application/x-7z-compressed": "7z",
    "application/gzip": "gz",
    "application/x-tar": "tar",
    "application/vnd.android.package-archive": "apk",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
}
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36"
)
_BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": _CHROME_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,video/*,audio/*,*/*;q=0.8",
    "Accept-Language": "ar,en-US;q=0.9,en;q=0.8",
    "Upgrade-Insecure-Requests": "1",
}
_RESOLVED_SOURCE_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_RESOLVED_CACHE_LOCK = threading.Lock()
_DOH_CACHE: dict[str, tuple[float, list[str]]] = {}
_DOH_LOCK = threading.Lock()
_ORIG_GETADDRINFO = socket.getaddrinfo
_DOH_INSTALLED = False


def _is_ip_or_local_host(host: str) -> bool:
    h = (host or "").strip().lower()
    if not h or h in {"localhost", "127.0.0.1", "::1", "1.1.1.1", "8.8.8.8"} or h.endswith(".local"):
        return True
    try:
        socket.inet_aton(h)
        return True
    except OSError:
        return ":" in h


def _resolve_via_doh(hostname: str) -> list[str]:
    """Resolve IPv4 A records via direct-IP DNS-over-HTTPS (Cloudflare 1.1.1.1 / Google 8.8.8.8)."""
    host = (hostname or "").strip().lower().rstrip(".")
    if _is_ip_or_local_host(host):
        return []
    now = time.monotonic()
    with _DOH_LOCK:
        cached = _DOH_CACHE.get(host)
        if cached and cached[0] > now:
            return list(cached[1])

    ips: list[str] = []
    try:
        import requests
        for endpoint in ("https://1.1.1.1/dns-query", "https://8.8.8.8/resolve"):
            try:
                resp = requests.get(
                    endpoint,
                    params={"name": host, "type": "A"},
                    headers={"Accept": "application/dns-json"},
                    timeout=3,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    for ans in data.get("Answer") or []:
                        if ans.get("type") == 1 and ans.get("data"):
                            ips.append(str(ans["data"]).strip())
                    if ips or data.get("Status") == 3:
                        break
            except Exception:
                continue
    except Exception:
        pass

    ttl = 600.0 if ips else 30.0
    with _DOH_LOCK:
        _DOH_CACHE[host] = (time.monotonic() + ttl, list(ips))
    return ips


def _doh_getaddrinfo(host: Any, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0) -> list[Any]:
    host_str = host.decode("ascii", errors="ignore") if isinstance(host, bytes) else str(host or "")
    host_key = host_str.strip().lower().rstrip(".")
    if _is_ip_or_local_host(host_key) or (family and family not in (socket.AF_UNSPEC, socket.AF_INET)):
        return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)

    def _resolve_port_num(p: Any) -> int:
        if isinstance(p, int):
            return p
        s = str(p or "").strip()
        if s.isdigit():
            return int(s)
        if s:
            try:
                return socket.getservbyname(s)
            except OSError:
                return 0
        return 0

    with _DOH_LOCK:
        cached = _DOH_CACHE.get(host_key)
        if cached and cached[0] > time.monotonic() and cached[1]:
            p_num = _resolve_port_num(port)
            return [(socket.AF_INET, type or socket.SOCK_STREAM, proto, "", (ip, p_num)) for ip in cached[1]]

    # Bypass DoH when a proxy is configured so DNS isn't leaked outside the proxy
    if any(os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")):
        return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)

    result_box: list[Any] = []
    err_box: list[BaseException] = []
    done = threading.Event()

    def _sys_lookup() -> None:
        try:
            result_box.extend(_ORIG_GETADDRINFO(host, port, family, type, proto, flags))
        except BaseException as exc:
            err_box.append(exc)
        finally:
            done.set()

    threading.Thread(target=_sys_lookup, daemon=True).start()
    if done.wait(timeout=2.0) and result_box:
        return result_box

    ips = _resolve_via_doh(host_key)
    if ips:
        p_num = _resolve_port_num(port)
        return [(socket.AF_INET, type or socket.SOCK_STREAM, proto, "", (ip, p_num)) for ip in ips]

    if err_box:
        raise err_box[0]
    done.wait(timeout=4.0)
    if result_box:
        return result_box
    if err_box:
        raise err_box[0]
    raise socket.gaierror(11001, f"Failed to resolve {host_str}")


def _install_doh_fallback() -> None:
    global _DOH_INSTALLED
    if not _DOH_INSTALLED:
        socket.getaddrinfo = _doh_getaddrinfo
        _DOH_INSTALLED = True


_install_doh_fallback()


class DownloadCancelled(Exception):
    """Raised from a yt-dlp hook when the user cancels the active download."""


class _AbortPlaylistNow(BaseException):
    """Internal BaseException so yt-dlp ignoreerrors=True cannot swallow cancellation mid-playlist."""


def get_ffmpeg_path() -> str:
    if getattr(sys, "frozen", False):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(os.path.abspath(__file__))

    candidate = os.path.join(base, "ffmpeg.exe")
    if os.path.isfile(candidate):
        return candidate

    try:
        import importlib
        imageio_ffmpeg = importlib.import_module("imageio_ffmpeg")
        get_ffmpeg = getattr(imageio_ffmpeg, "get_ffmpeg_exe", None)
        if callable(get_ffmpeg):
            ffmpeg_exe = get_ffmpeg()
            if ffmpeg_exe and os.path.isfile(ffmpeg_exe):
                return ffmpeg_exe
    except Exception:
        pass

    return shutil.which("ffmpeg") or "ffmpeg"


def _parse_ffmpeg_probe_output(stderr_text: str) -> dict[str, Any]:
    """Parse `ffmpeg -hide_banner -i <file>` stderr into an ffprobe-compatible dict."""
    text = str(stderr_text or "")
    fmt: dict[str, Any] = {}
    dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if dur_match:
        h, m, s = int(dur_match.group(1)), int(dur_match.group(2)), float(dur_match.group(3))
        total_sec = h * 3600.0 + m * 60.0 + s
        if total_sec > 0:
            fmt["duration"] = f"{total_sec:.6f}"

    streams: list[dict[str, Any]] = []
    current_stream: dict[str, Any] | None = None
    in_stream_metadata = False

    for raw_line in text.splitlines():
        s_match = re.match(
            r"^\s*Stream\s+#\d+:(\d+)(?:\[[^\]]*\])?(?:\([^)]*\))?:\s*(Video|Audio|Subtitle|Data|Attachment):\s*([a-zA-Z0-9_+-]+)(.*)$",
            raw_line,
        )
        if s_match:
            rest = s_match.group(4) or ""
            current_stream = {
                "index": int(s_match.group(1)),
                "codec_type": s_match.group(2).lower(),
                "codec_name": s_match.group(3).lower(),
                "disposition": {
                    "attached_pic": 1 if "(attached pic)" in rest.lower() else 0,
                },
                "tags": {},
            }
            streams.append(current_stream)
            in_stream_metadata = False
            continue

        if current_stream is not None:
            stripped = raw_line.strip()
            if stripped == "Metadata:":
                in_stream_metadata = True
                continue
            if in_stream_metadata:
                if raw_line.startswith("      ") and ":" in stripped:
                    k, v = stripped.split(":", 1)
                    k_clean = k.strip().lower()
                    if k_clean:
                        current_stream["tags"][k_clean] = v.strip()
                elif not raw_line.startswith("      "):
                    in_stream_metadata = False

    return {"format": fmt, "streams": streams}


def _install_ytdlp_postprocessor_guards() -> None:
    """Enable ffmpeg-based metadata fallback (no ffprobe.exe required) and non-fatal thumbnail embedding."""
    try:
        from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
        from yt_dlp.postprocessor.embedthumbnail import EmbedThumbnailPP
        from yt_dlp.utils import PostProcessingError
    except Exception:
        return

    if not getattr(FFmpegPostProcessor, "_sdn_ffmpeg_probe_patched", False):
        _orig_get_metadata_object = FFmpegPostProcessor.get_metadata_object

        def _sdn_get_metadata_object(self, path, opts=()):
            if getattr(self, "probe_basename", None) == "ffprobe":
                return _orig_get_metadata_object(self, path, opts=opts)
            if not getattr(self, "available", False):
                raise PostProcessingError("ffmpeg not found. Please install or provide the path using --ffmpeg-location")
            self.check_version()
            cmd = [self.executable, "-hide_banner", "-i", self._ffmpeg_filename_argument(path)]
            run_kwargs: dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
            }
            if sys.platform == "win32":
                run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.run(cmd, **run_kwargs)
            except OSError as exc:
                raise PostProcessingError(f"Unable to inspect media metadata with ffmpeg: {exc}") from exc
            parsed = _parse_ffmpeg_probe_output(proc.stderr)
            if not parsed.get("streams") and not parsed.get("format"):
                raise PostProcessingError("Unable to extract media metadata with ffmpeg")
            return parsed

        FFmpegPostProcessor.get_metadata_object = _sdn_get_metadata_object
        FFmpegPostProcessor._sdn_ffmpeg_probe_patched = True

    if not getattr(EmbedThumbnailPP, "_sdn_resilient_patched", False):
        _orig_embed_run = EmbedThumbnailPP.run

        def _sdn_resilient_embed_run(self, info):
            try:
                return _orig_embed_run(self, info)
            except Exception as exc:
                _log.warning(f"Thumbnail embedding skipped (non-fatal): {exc}")
                try:
                    fp = info.get("filepath") if isinstance(info, dict) else None
                    if fp:
                        stem, ext = os.path.splitext(str(fp))
                        temp_cand = f"{stem}.temp{ext}"
                        if os.path.isfile(temp_cand):
                            try:
                                os.remove(temp_cand)
                            except OSError:
                                pass
                        if not getattr(self, "_already_have_thumbnail", False):
                            thumb_paths: set[str] = set()
                            for t in (info.get("thumbnails") or []):
                                if isinstance(t, dict) and t.get("filepath"):
                                    thumb_paths.add(str(t["filepath"]))
                            for t_ext in (".webp", ".png", ".jpg", ".jpeg"):
                                cand = f"{stem}{t_ext}"
                                if os.path.isfile(cand):
                                    thumb_paths.add(cand)
                            for tp in thumb_paths:
                                if tp and os.path.normcase(tp) != os.path.normcase(str(fp)) and os.path.isfile(tp):
                                    try:
                                        os.remove(tp)
                                    except OSError:
                                        pass
                except Exception:
                    pass
                return [], info

        EmbedThumbnailPP.run = _sdn_resilient_embed_run
        EmbedThumbnailPP._sdn_resilient_patched = True


_install_ytdlp_postprocessor_guards()


def is_unviewable_playlist_id(playlist_id: str) -> bool:
    if not playlist_id:
        return False
    upper = str(playlist_id).strip().upper()
    return upper.startswith(("RD", "UL", "PU")) or upper in {"WL", "LL", "LM"}


def extract_video_id_from_mix(playlist_id: str) -> str | None:
    if not playlist_id:
        return None
    match = re.search(r"^RD(?:MM|AMVM)?([a-zA-Z0-9_-]{11})$", str(playlist_id).strip(), re.IGNORECASE)
    if match:
        return match.group(1)
    return None


def extract_youtube_mix(
    video_id: str,
    playlist_id: str,
    proxy: str | None = None,
) -> list[dict[str, Any]] | None:
    """Extract tracks from YouTube mixes (RD/RDMM/RDAMVM...), radios, and playlist panels via Innertube next endpoint."""
    v_id = (video_id or "").strip()
    p_id = (playlist_id or "").strip()
    if not v_id and p_id:
        v_id = extract_video_id_from_mix(p_id) or ""
    if not v_id and not p_id:
        return None

    # Personalized mixes like RDMM<vid> / RDAMVM<vid> / RDEM... often return empty
    # to unauthenticated Innertube calls. Try the exact playlist_id first, then
    # fall back to the public Radio Mix `RD<video_id>` seeded by the same video.
    candidate_pids: list[str] = []
    if p_id:
        candidate_pids.append(p_id)
    if v_id:
        upper_pid = p_id.upper()
        public_rd = f"RD{v_id}"
        if upper_pid.startswith(("RDMM", "RDAMVM", "RDEM", "RDQM", "RDCM")) and public_rd not in candidate_pids:
            candidate_pids.append(public_rd)
        elif not p_id:
            candidate_pids.append(public_rd)

    api_url = "https://www.youtube.com/youtubei/v1/next"

    def find_all(obj: Any, key: str) -> list[Any]:
        results: list[Any] = []
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == key:
                    results.append(v)
                results.extend(find_all(v, key))
        elif isinstance(obj, list):
            for it in obj:
                results.extend(find_all(it, key))
        return results

    def _query_innertube(target_pid: str) -> list[dict[str, Any]] | None:
        payload: dict[str, Any] = {
            "context": {
                "client": {
                    "clientName": "WEB",
                    "clientVersion": "2.20260301.00.00",
                    "hl": "ar",
                    "gl": "US",
                }
            },
        }
        if v_id:
            payload["videoId"] = v_id
        if target_pid:
            payload["playlistId"] = target_pid

        req = urllib.request.Request(
            api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/122.0.0.0 Safari/537.36"
                ),
            },
        )

        try:
            opener = urllib.request.build_opener()
            if proxy and proxy.strip():
                opener.add_handler(urllib.request.ProxyHandler({"http": proxy.strip(), "https": proxy.strip()}))
            with opener.open(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

        panels = find_all(data, "playlistPanelVideoRenderer")
        if not panels:
            return None

        items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, p in enumerate(panels, 1):
            vid = p.get("videoId") or ""
            if not vid or vid in seen_ids:
                continue
            seen_ids.add(vid)

            title = p.get("title", {}).get("simpleText")
            if not title:
                runs = p.get("title", {}).get("runs") or []
                title = "".join(r.get("text", "") for r in runs) or f"مقطع {idx}"

            length = p.get("lengthText", {}).get("simpleText")
            if not length:
                runs = p.get("lengthText", {}).get("runs") or []
                length = "".join(r.get("text", "") for r in runs) or ""

            thumbs = p.get("thumbnail", {}).get("thumbnails") or []
            thumb_url = thumbs[-1].get("url") if thumbs else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

            items.append(
                {
                    "index": len(items) + 1,
                    "title": title,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "duration": length,
                    "thumbnail": thumb_url,
                    "selected": True,
                }
            )
        return items if items else None

    for cand_pid in candidate_pids:
        found = _query_innertube(cand_pid)
        if found and len(found) >= 2:
            return found

    return None


def _find_youtube_video_fallback(url: str) -> str | None:
    try:
        parsed = urllib.parse.urlsplit(url or "")
        host = (parsed.hostname or "").lower()
        if not (host in {"youtu.be", "www.youtu.be"} or host.endswith("youtube.com")):
            return None
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        v = (query.get("v") or [""])[0].strip()
        if v:
            return f"https://www.youtube.com/watch?v={v}"
        if host in {"youtu.be", "www.youtu.be"}:
            path_part = parsed.path.strip("/").split("/", 1)[0]
            if path_part:
                return f"https://www.youtube.com/watch?v={path_part}"
        if parsed.path.startswith("/shorts/"):
            parts = parsed.path.split("/shorts/", 1)[1].split("/", 1)
            if parts and parts[0]:
                return f"https://www.youtube.com/watch?v={parts[0]}"
        playlist_id = (query.get("list") or [""])[0].strip()
        if playlist_id:
            mix_vid = extract_video_id_from_mix(playlist_id)
            if mix_vid:
                return f"https://www.youtube.com/watch?v={mix_vid}"
    except Exception:
        pass
    return None


def _normalize_input_url(raw_url: str) -> str:
    """Clean pasted text, extract embedded URLs, and add https:// if scheme is omitted."""
    cleaned = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff\u2066-\u2069]", "", str(raw_url or "")).strip()
    if not cleaned:
        return ""
    match = re.search(r"https?://[^\s<>\"'`]+", cleaned, re.IGNORECASE)
    if match:
        cleaned = match.group(0).rstrip(".,;!?'\")>]}")
    elif cleaned.startswith("//"):
        cleaned = "https:" + cleaned
    elif "://" not in cleaned and re.match(
        r"^(?:localhost|(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}|\d{1,3}(?:\.\d{1,3}){3})(?::\d+)?(?:[/?#].*)?$",
        cleaned,
    ):
        cleaned = "https://" + cleaned
    return cleaned


def _is_youtube_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        return host in {"youtu.be", "www.youtu.be"} or host.endswith("youtube.com")
    except Exception:
        return False


def clean_url(url: str, keep_mix_playlist: bool = False) -> str:
    """Normalize arbitrary links and YouTube links without breaking mixes or playlists."""
    value = _normalize_input_url(url)
    if not value:
        return ""

    try:
        parsed = urllib.parse.urlsplit(value)
        host = (parsed.hostname or "").lower()
        if not (host in {"youtu.be", "www.youtu.be"} or host.endswith("youtube.com")):
            return value

        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        playlist_id = (query.get("list") or [""])[0].strip()

        video_id = (query.get("v") or [""])[0].strip()
        if not video_id:
            if host in {"youtu.be", "www.youtu.be"}:
                video_id = parsed.path.strip("/").split("/", 1)[0]
            elif parsed.path.startswith("/shorts/"):
                video_id = parsed.path.split("/shorts/", 1)[1].split("/", 1)[0]
            elif parsed.path.startswith("/embed/"):
                video_id = parsed.path.split("/embed/", 1)[1].split("/", 1)[0]

        if not video_id and playlist_id:
            video_id = extract_video_id_from_mix(playlist_id) or ""

        if playlist_id:
            upper_list = playlist_id.upper()
            # YouTube Mixes & special radio lists (RD, UL, PU) must be accessed via /watch?v=...&list=...
            # because YouTube has no /playlist page for them and returns 'unviewable'.
            if upper_list.startswith(("RD", "UL", "PU")):
                if video_id:
                    clean_query: dict[str, Any] = {"v": video_id}
                    if keep_mix_playlist:
                        clean_query["list"] = playlist_id
                    if "t" in query:
                        clean_query["t"] = query["t"][0]
                    return f"https://www.youtube.com/watch?{urllib.parse.urlencode(clean_query)}"
                return value

            # Account private lists like Watch Later (WL) and Liked Videos (LL/LM):
            if upper_list in {"WL", "LL", "LM"}:
                if video_id:
                    clean_query = {"v": video_id}
                    if keep_mix_playlist:
                        clean_query["list"] = playlist_id
                    if "t" in query:
                        clean_query["t"] = query["t"][0]
                    return f"https://www.youtube.com/watch?{urllib.parse.urlencode(clean_query)}"
                return f"https://www.youtube.com/playlist?{urllib.parse.urlencode({'list': playlist_id})}"

            # Standard playlists (PL..., OLAK..., etc.)
            if not keep_mix_playlist and video_id:
                clean_query = {"v": video_id}
                if "t" in query:
                    clean_query["t"] = query["t"][0]
                return f"https://www.youtube.com/watch?{urllib.parse.urlencode(clean_query)}"

            return urllib.parse.urlunsplit(
                (
                    "https",
                    "www.youtube.com",
                    "/playlist",
                    urllib.parse.urlencode({"list": playlist_id}),
                    "",
                )
            )

        if video_id:
            clean_query = {"v": video_id}
            if "t" in query:
                clean_query["t"] = query["t"][0]
            return f"https://www.youtube.com/watch?{urllib.parse.urlencode(clean_query)}"

    except Exception:
        return value

    return value


clean_media_url = clean_url


def _is_web_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
    except Exception:
        return False


def _extract_full_error_chain(err: Exception | str) -> str:
    """Collect the error message together with any wrapped __cause__/__context__/exc_info messages."""
    parts: list[str] = []
    seen: set[int] = set()
    cur: Any = err
    for _ in range(10):
        if cur is None:
            break
        obj_id = id(cur)
        if obj_id in seen:
            break
        seen.add(obj_id)
        try:
            s = str(cur).strip()
            if s and s not in parts:
                parts.append(s)
        except Exception:
            pass
        if isinstance(cur, BaseException):
            ei = getattr(cur, "exc_info", None)
            if isinstance(ei, tuple) and len(ei) >= 2 and isinstance(ei[1], BaseException):
                s_ei = str(ei[1]).strip()
                if s_ei and s_ei not in parts:
                    parts.append(s_ei)
            nxt = cur.__cause__ or cur.__context__
            if nxt is None and isinstance(ei, tuple) and len(ei) >= 2 and isinstance(ei[1], BaseException):
                nxt = ei[1]
            cur = nxt
        else:
            break
    return " | ".join(parts)


_ISP_BLOCK_MARKERS = (
    "10054",
    "forcibly closed",
    "connection was reset",
    "connection reset by peer",
    "getaddrinfo failed",
    "nameresolutionerror",
    "failed to resolve",
    "handshake operation timed out",
    "ssl handshake",
    "tls handshake",
    "ssl connect error",
    "curl: (28)",
    "curl: (35)",
    "curl: (56)",
)

_HTTP_403_RE = re.compile(
    r"(?:http\s*(?:error|status)?\s*:?\s*403\b|\bstatus\s*(?:code)?\s*[:=]?\s*403\b|\bforbidden\b)",
    re.IGNORECASE,
)
_HTTP_429_RE = re.compile(
    r"(?:http\s*(?:error|status)?\s*:?\s*429\b|\bstatus\s*(?:code)?\s*[:=]?\s*429\b|\btoo many requests\b)",
    re.IGNORECASE,
)
_HTTP_404_RE = re.compile(
    r"(?:http\s*(?:error|status)?\s*:?\s*404\b|\bstatus\s*(?:code)?\s*[:=]?\s*404\b|\bnot found\b)",
    re.IGNORECASE,
)


def _is_isp_network_block(err: Exception | str, has_proxy: bool = False) -> bool:
    if has_proxy:
        return False
    chain = _extract_full_error_chain(err).lower()
    return any(marker in chain for marker in _ISP_BLOCK_MARKERS)


def _is_definitive_platform_error(err: Exception | str) -> bool:
    chain = _extract_full_error_chain(err)
    low = chain.lower()
    return bool(
        _HTTP_429_RE.search(chain)
        or _HTTP_404_RE.search(chain)
        or any(tok in low for tok in (
            "private video",
            "login required",
            "sign in to confirm",
            "members-only",
            "video unavailable",
            "is unavailable",
            "not available in your country",
            "your ip address is blocked",
            "do not have permission to view",
        ))
    )


def clean_error_message(err: Exception | str, url: str | None = None) -> str:
    text = str(err or "").strip()
    chain_lowered = _extract_full_error_chain(err).lower()
    lowered = chain_lowered or text.lower()
    url_lowered = str(url or "").lower()

    if isinstance(err, DownloadCancelled) or "download cancelled by user" in lowered:
        return "تم إلغاء التنزيل."
    if "the page needs to be reloaded" in lowered or "page needs to be reloaded" in lowered:
        return "⚠️ خوادم YouTube تطلب تحديث الجلسة. أعد المحاولة أو سجّل الدخول مجدداً من الإعدادات إذا كان المحتوى خاصاً."
    if "unviewable" in lowered or "this playlist type is unviewable" in lowered:
        return "❌ قائمة التشغيل هذه من نوع ميكس (Mix) أو خاصة وغير متاحة كقائمة كاملة."
    if "playlist does not exist" in lowered:
        if "wl" in lowered or "watch later" in lowered or "list=wl" in url_lowered:
            return "🔒 قائمة «المشاهدة لاحقاً» (Watch Later) خاصة بحسابك في يوتيوب ولا يمكن الوصول إليها بدون تسجيل دخول. الحل السريع: انقل الفيديوهات إلى قائمة تشغيل جديدة (غير مدرجة أو عامة)، أو استخدم ملف cookies.txt من الإعدادات."
        if "ll" in lowered or "liked" in lowered or "list=ll" in url_lowered:
            return "🔒 قائمة «الفيديوهات التي أعجبتني» (Liked Videos) خاصة بحسابك الشخصي. الحل السريع: انقل الفيديوهات إلى قائمة تشغيل جديدة (غير مدرجة أو عامة)، أو استخدم ملف cookies.txt من الإعدادات."
        return "❌ قائمة التشغيل غير موجودة أو تم حذفها، أو أنها خاصة وتتطلب تسجيل الدخول عبر الكوكيز (Cookies)."
    if "failed to decrypt with dpapi" in lowered or "could not copy chrome cookie database" in lowered or "cookie database" in lowered:
        return "🔒 تعذر قراءة كوكيز المتصفح بسبب تشفير النظام أو قفل المتصفح. أغلق المتصفح أولاً، أو استخدم ملف cookies.txt من الإعدادات."
    if "video unavailable" in lowered or "is unavailable" in lowered:
        return "❌ هذا المقطع غير متوفر أو حُذف من المنصة."
    if "private video" in lowered or "sign in if you've been granted access" in lowered or "this is a private video" in lowered:
        return "🔒 هذا المحتوى خاص. اختر ملف Cookies أو سجّل الدخول في المتصفح."
    if "members-only" in lowered or "login required" in lowered or "sign in to confirm" in lowered:
        return "🔐 يتطلب هذا المحتوى تسجيل الدخول. استخدم Cookies من المتصفح."
    if "unsupported url" in lowered:
        return "❌ هذا الرابط غير مدعوم أو لم يتم العثور على ملف أو صورة أو فيديو قابل للتنزيل فيه."
    if "redirect loop" in lowered or "too many redirects" in lowered or "exceeded 30 redirects" in lowered:
        return "🔄 الموقع يعيد توجيه الرابط بشكل دائري مستمر (Redirect Loop) أو يحجب الطلبات الآلية. جرب البروكسي أو الكوكيز من الإعدادات."
    if _HTTP_403_RE.search(text) or _HTTP_403_RE.search(chain_lowered):
        return "🔒 خوادم المنصة رفضت الطلب مؤقتًا (HTTP 403: Forbidden). جرب جودة أخرى أو أعد المحاولة بعد قليل."
    if _HTTP_429_RE.search(text) or _HTTP_429_RE.search(chain_lowered):
        return "⏳ المنصة حدّت عدد الطلبات مؤقتًا (HTTP 429: Too Many Requests). انتظر قليلًا أو استخدم Cookies/Proxy."
    if "geo" in lowered or "not available in your country" in lowered:
        return "🌍 هذا المحتوى غير متاح في منطقتك الجغرافية."
    if "ffprobe" in lowered and ("not found" in lowered or "not installed" in lowered):
        return "⚙️ تعذر فحص خصائص الملف عبر ffprobe أثناء المعالجة اللاحقة."
    if "mutagen" in lowered and ("not found" in lowered or "not installed" in lowered):
        return "⚙️ تعذر تضمين صورة الغلاف (مكتبة mutagen غير متوفرة)."
    if "ffmpeg" in lowered and ("not found" in lowered or "not installed" in lowered):
        return "⚙️ ملف FFmpeg المطلوب لدمج الفيديو والصوت غير موجود."
    if _HTTP_404_RE.search(text) or _HTTP_404_RE.search(chain_lowered):
        return "❌ الرابط غير موجود أو القائمة خاصة."
    if any(marker in lowered for marker in _ISP_BLOCK_MARKERS):
        return "🚫 الموقع محجوب على شبكتك أو تعذر الاتصال به (حجب DNS/TLS من مزود الإنترنت). شغّل VPN أو أضف Proxy في الإعدادات ثم أعد المحاولة."
    if any(part in lowered for part in ("network", "connection", "timed out", "temporary failure")):
        return "🌐 تعذر الاتصال بالشبكة. تحقق من الإنترنت ثم أعد المحاولة."

    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    text = re.sub(r"(?i)ERROR:\s*(?:\[.*?\]\s*)?", "", text)
    text = re.sub(r"^[a-zA-Z0-9_-]{11}:\s*", "", text)
    return text.strip() or "حدث خطأ غير متوقع أثناء معالجة الرابط."


def _resolve_js_runtimes() -> dict[str, dict[str, str]]:
    """Locate supported JS runtimes for yt-dlp EJS (Deno/Bun/Node/bundled QuickJS)."""
    runtimes: dict[str, dict[str, str]] = {}
    search_dirs: list[str] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            search_dirs.append(meipass)
        search_dirs.append(os.path.dirname(sys.executable))
    search_dirs.append(os.path.dirname(os.path.abspath(__file__)))
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        search_dirs.append(os.path.join(local_app, "SDN", "bin"))

    for name, exe_names in (
        ("deno", ("deno.exe", "deno")),
        ("bun", ("bun.exe", "bun")),
        ("node", ("node.exe", "node")),
        ("quickjs", ("qjs.exe", "qjs")),
    ):
        found = None
        for d in search_dirs:
            for en in exe_names:
                cand = os.path.join(d, en)
                if os.path.isfile(cand):
                    found = cand
                    break
            if found:
                break
        if not found:
            found = shutil.which(exe_names[0]) or shutil.which(exe_names[-1])
        if found:
            runtimes[name] = {"path": found}
    return runtimes


_DENO_BOOTSTRAP_LOCK = threading.Lock()
_DENO_BOOTSTRAP_STARTED = False
_DENO_WIN_ZIP_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"


def ensure_fast_js_runtime_async() -> bool:
    """Download official Deno (V8 JIT) into %LOCALAPPDATA%\\SDN\\bin\\deno.exe in the background
    so YouTube JS challenges solve in ~8s instead of ~45s under QuickJS."""
    global _DENO_BOOTSTRAP_STARTED
    if os.name != "nt" or os.environ.get("SDN_DISABLE_RUNTIME_DOWNLOAD") or "unittest" in sys.modules:
        return False
    runtimes = _resolve_js_runtimes()
    if "deno" in runtimes or "bun" in runtimes:
        return False
    with _DENO_BOOTSTRAP_LOCK:
        if _DENO_BOOTSTRAP_STARTED:
            return False
        _DENO_BOOTSTRAP_STARTED = True

    def _worker() -> None:
        try:
            local_app = os.environ.get("LOCALAPPDATA")
            if not local_app:
                return
            bin_dir = Path(local_app) / "SDN" / "bin"
            bin_dir.mkdir(parents=True, exist_ok=True)
            target_exe = bin_dir / "deno.exe"
            if target_exe.is_file() and target_exe.stat().st_size > 10_000_000:
                return
            tmp_zip = bin_dir / "deno.zip.tmp"
            tmp_exe = bin_dir / "deno.exe.tmp"
            _log.info("Downloading fast JS runtime (Deno) in background for YouTube acceleration...")
            req = urllib.request.Request(_DENO_WIN_ZIP_URL, headers={"User-Agent": _CHROME_UA})
            with urllib.request.urlopen(req, timeout=45) as resp, open(tmp_zip, "wb") as out:
                shutil.copyfileobj(resp, out, length=256 * 1024)
            import zipfile as _zf
            with _zf.ZipFile(tmp_zip, "r") as zf:
                with zf.open("deno.exe") as src, open(tmp_exe, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=256 * 1024)
            os.replace(tmp_exe, target_exe)
            tmp_zip.unlink(missing_ok=True)
            _log.info(f"Fast JS runtime ready: {target_exe}")
        except Exception as exc:
            _log.debug(f"Background Deno bootstrap skipped: {exc}")
            try:
                if "tmp_zip" in locals():
                    tmp_zip.unlink(missing_ok=True)
                if "tmp_exe" in locals():
                    tmp_exe.unlink(missing_ok=True)
            except Exception:
                pass

    threading.Thread(target=_worker, daemon=True, name="DenoBootstrap").start()
    return True


def _resolve_ytdlp_cache_dir() -> str | bool:
    """Return a writable cache dir for yt-dlp player JS/EJS caching, or False if unavailable."""
    try:
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / ".cache"
        cdir = root / "SDN" / "yt_dlp_cache"
        cdir.mkdir(parents=True, exist_ok=True)
        probe = cdir / ".probe"
        probe.write_bytes(b"1")
        probe.unlink(missing_ok=True)
        return str(cdir)
    except OSError:
        return False


def _common_ydl_options(proxy: str | None = None) -> dict[str, Any]:
    options: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 10,
        "retries": 2,
        "fragment_retries": 4,
        "extractor_retries": 1,
        "file_access_retries": 3,
        "concurrent_fragment_downloads": 12,
        "continuedl": True,
        "windowsfilenames": True,
        "http_chunk_size": 10485760,
        "buffersize": 1024 * 1024,
        "cachedir": _resolve_ytdlp_cache_dir(),
    }
    if proxy and proxy.strip():
        options["proxy"] = proxy.strip()
    js_rt = _resolve_js_runtimes()
    if js_rt:
        options["js_runtimes"] = js_rt
    return options


def get_youtube_session_cookie_path() -> str:
    """Path to the internally saved YouTube login cookie file."""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / ".config"
    target_dir = root / "SDN"
    target_dir.mkdir(parents=True, exist_ok=True)
    return str(target_dir / "youtube_session_cookies.txt")


def save_cookies_to_netscape_file(cookies: list[Any], output_file: str) -> bool:
    """Convert SimpleCookie objects or cookie dictionaries to standard Netscape cookie file."""
    lines = [
        "# Netscape HTTP Cookie File\n",
        "# https://curl.haxx.se/rfc/cookie_spec.html\n",
        "# This is a generated file by SDN Downloader. Do not edit.\n\n",
    ]
    seen = set()
    now = int(time.time())
    default_expiry = now + 365 * 24 * 3600

    from http.cookies import BaseCookie
    import tempfile

    def _clean_ck_field(raw: Any) -> str:
        return re.sub(r"[\t\r\n]+", "", str("" if raw is None else raw))

    def _is_truthy(val: Any) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.strip().lower() in {"1", "true", "yes"}
        return bool(val)

    for item in cookies or []:
        if isinstance(item, BaseCookie):
            for morsel in item.values():
                name = _clean_ck_field(getattr(morsel, "key", ""))
                val = _clean_ck_field(getattr(morsel, "value", ""))
                if not name:
                    continue
                domain = _clean_ck_field(morsel.get("domain") or ".youtube.com")
                if not domain.startswith(".") and not domain.startswith("www"):
                    domain = "." + domain
                path = _clean_ck_field(morsel.get("path") or "/")
                secure = "TRUE" if _is_truthy(morsel.get("secure")) else "FALSE"
                exp_raw = morsel.get("expires")
                expires = default_expiry
                if exp_raw:
                    try:
                        import email.utils
                        parsed = email.utils.parsedate_to_datetime(str(exp_raw))
                        expires = int(parsed.timestamp())
                    except Exception:
                        try:
                            expires = int(float(exp_raw))
                        except Exception:
                            expires = default_expiry
                key = (domain, path, name)
                if key not in seen:
                    seen.add(key)
                    sub = "TRUE" if domain.startswith(".") else "FALSE"
                    lines.append(f"{domain}\t{sub}\t{path}\t{secure}\t{expires}\t{name}\t{val}\n")
        elif isinstance(item, dict):
            name = _clean_ck_field(item.get("name") or item.get("key") or "")
            raw_val = item["value"] if "value" in item else item.get("val", "")
            val = _clean_ck_field(raw_val)
            if not name:
                continue
            domain = _clean_ck_field(item.get("domain") or ".youtube.com")
            if not domain.startswith(".") and not domain.startswith("www"):
                domain = "." + domain
            path = _clean_ck_field(item.get("path") or "/")
            secure = "TRUE" if _is_truthy(item.get("secure")) else "FALSE"
            exp_raw = item.get("expires")
            expires = default_expiry
            if exp_raw:
                try:
                    expires = int(float(exp_raw))
                except Exception:
                    expires = default_expiry
            key = (domain, path, name)
            if key not in seen:
                seen.add(key)
                sub = "TRUE" if domain.startswith(".") else "FALSE"
                lines.append(f"{domain}\t{sub}\t{path}\t{secure}\t{expires}\t{name}\t{val}\n")
        elif hasattr(item, "key") and hasattr(item, "value"):
            name = _clean_ck_field(getattr(item, "key", ""))
            val = _clean_ck_field(getattr(item, "value", ""))
            if not name:
                continue
            domain = _clean_ck_field(getattr(item, "domain", None) or ".youtube.com")
            if not domain.startswith(".") and not domain.startswith("www"):
                domain = "." + domain
            path = _clean_ck_field(getattr(item, "path", "/") or "/")
            secure = "TRUE" if _is_truthy(getattr(item, "secure", False)) else "FALSE"
            key = (domain, path, name)
            if key not in seen:
                seen.add(key)
                sub = "TRUE" if domain.startswith(".") else "FALSE"
                lines.append(f"{domain}\t{sub}\t{path}\t{secure}\t{default_expiry}\t{name}\t{val}\n")

    if not seen:
        return False

    target_path = Path(output_file)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".sdn_ck_", dir=str(target_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(lines)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
    return True


def is_youtube_logged_in() -> bool:
    """Check if valid YouTube session cookies exist."""
    path = get_youtube_session_cookie_path()
    if not os.path.isfile(path) or os.path.getsize(path) < 20:
        return False
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
        return "LOGIN_INFO" in content or ("SID" in content and "SAPISID" in content)
    except Exception:
        return False


def logout_youtube() -> bool:
    """Remove saved YouTube session cookies."""
    path = get_youtube_session_cookie_path()
    try:
        if os.path.isfile(path):
            os.remove(path)
        return True
    except Exception:
        return False


def _apply_cookies(options: dict[str, Any], browser_cookies: str | None) -> None:
    cookie_source = (browser_cookies or "").strip()
    session_path = get_youtube_session_cookie_path()
    has_session = os.path.isfile(session_path) and os.path.getsize(session_path) > 20

    if cookie_source in ("no_cookies", "disabled", "off", "none", "without_cookies"):
        return

    if not cookie_source or cookie_source in ("auto", "youtube_login", "saved_session"):
        if has_session:
            options["cookiefile"] = session_path
        return

    if os.path.isfile(cookie_source):
        options["cookiefile"] = cookie_source
    else:
        options["cookiesfrombrowser"] = (cookie_source,)


def _cache_resolved_source(source_url: str, data: dict[str, Any]) -> None:
    if not source_url or not data:
        return
    with _RESOLVED_CACHE_LOCK:
        _RESOLVED_SOURCE_CACHE[source_url] = dict(data)
        _RESOLVED_SOURCE_CACHE.move_to_end(source_url)
        while len(_RESOLVED_SOURCE_CACHE) > 128:
            _RESOLVED_SOURCE_CACHE.popitem(last=False)


def _get_cached_source(source_url: str) -> dict[str, Any] | None:
    with _RESOLVED_CACHE_LOCK:
        item = _RESOLVED_SOURCE_CACHE.get(source_url)
        return dict(item) if item else None


def _browser_ydl_options(
    base_options: dict[str, Any],
    *,
    referer: str | None = None,
    cookie_header: str | None = None,
    user_agent: str | None = None,
) -> dict[str, Any]:
    opts = dict(base_options)
    headers = dict(opts.get("http_headers") or {})
    headers.setdefault("User-Agent", user_agent or _CHROME_UA)
    headers.setdefault("Accept", _BROWSER_HEADERS["Accept"])
    headers.setdefault("Accept-Language", _BROWSER_HEADERS["Accept-Language"])
    if referer:
        headers["Referer"] = referer
    if cookie_header:
        headers["Cookie"] = cookie_header
    opts["http_headers"] = headers
    opts["legacy_server_connect"] = True
    return opts


def _canonical_url_variants(url: str) -> list[str]:
    """Generate canonical URL variants to break 301/302 trailing-slash, www, or scheme loops."""
    variants: list[str] = []
    try:
        parsed = urllib.parse.urlsplit(url)
        schemes = ["https", "http"] if parsed.scheme == "https" else ["http", "https"]
        host = parsed.netloc
        hostname = parsed.hostname or ""
        hosts = [host]
        if hostname and not _is_ip_or_local_host(hostname):
            alt_host = host[4:] if host.lower().startswith("www.") else f"www.{host}"
            hosts.append(alt_host)
        path = parsed.path or "/"
        alt_path = path.rstrip("/") or "/" if path != "/" and path.endswith("/") else (path + "/" if not path.endswith("/") else path)
        for sch in schemes:
            for h in hosts:
                for p in (path, alt_path):
                    candidate = urllib.parse.urlunsplit((sch, h, p, parsed.query, ""))
                    if candidate != url and candidate not in variants:
                        variants.append(candidate)
    except Exception:
        pass
    return variants[:6]


def _extract_meta_refresh_url(html_text: str, base_url: str) -> str | None:
    match = re.search(
        r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\'][^"\']*url\s*=\s*([^"\'\s>]+)',
        html_text,
        re.IGNORECASE,
    )
    if match:
        target = _html.unescape(match.group(1).strip().strip("'\""))
        if target:
            return urllib.parse.urljoin(base_url, target)
    return None


def _ext_from_content_type(content_type: str, fallback_ext: str = "") -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _MIME_TO_EXT:
        return _MIME_TO_EXT[ct]
    if ct.startswith("image/"):
        sub = ct.split("/", 1)[1].split("+", 1)[0].strip()
        if sub == "jpeg":
            return "jpg"
        if re.fullmatch(r"[a-z0-9]{2,5}", sub):
            return sub
    if fallback_ext:
        return fallback_ext.lstrip(".").lower()
    guessed = (mimetypes.guess_extension(ct) or "").lstrip(".").lower()
    return "jpg" if guessed == "jpe" else guessed


def _is_direct_media_or_file_response(url: str, content_type: str, content_disposition: str) -> tuple[bool, bool, str]:
    """Return (is_direct, is_media_stream, extension_without_dot)."""
    ct = (content_type or "").split(";")[0].strip().lower()
    cd = (content_disposition or "").lower()
    ext = ""
    fn_match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)', content_disposition or "", re.IGNORECASE)
    if fn_match:
        ext = Path(fn_match.group(1).strip()).suffix.lower()
    if not ext:
        ext = Path(urllib.parse.urlsplit(url).path).suffix.lower()

    stream_exts = {".m3u8", ".mpd"}
    if ext in stream_exts or ct in {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "audio/mpegurl",
        "audio/x-mpegurl",
        "application/dash+xml",
    }:
        return True, True, (ext.lstrip(".") or ("mpd" if "dash" in ct else "m3u8"))

    if ct.startswith(("video/", "audio/")) or ext in MEDIA_EXTENSIONS:
        fallback_ext = ext.lstrip(".") or (mimetypes.guess_extension(ct) or ".mp4").lstrip(".")
        return True, True, fallback_ext

    if ct.startswith("image/"):
        img_ext = _ext_from_content_type(ct, ext) or "jpg"
        return True, False, img_ext

    if "attachment" in cd or (
        ct
        and not ct.startswith(("text/html", "application/xhtml", "text/plain", "application/json", "application/javascript", "text/javascript", "text/css"))
        and (
            ct == "application/octet-stream"
            or ct in _MIME_TO_EXT
            or ext in (IMAGE_EXTENSIONS | _DIRECT_FILE_EXTENSIONS)
        )
    ):
        guessed = _ext_from_content_type(ct, ext) or "bin"
        return True, False, guessed

    return False, False, ext.lstrip(".")


def _curl_fetch_probe(url: str, proxy: str | None = None, referer: str | None = None) -> dict[str, Any] | None:
    """Fallback HTTP probe using Windows system curl.exe (Schannel TLS + cookie jar)."""
    curl_exe = shutil.which("curl.exe") or shutil.which("curl")
    if not curl_exe:
        return None
    temp_dir = tempfile.mkdtemp(prefix="sdn-probe-")
    cookie_jar = os.path.join(temp_dir, "cookies.txt")
    header_file = os.path.join(temp_dir, "headers.txt")
    body_file = os.path.join(temp_dir, "body.bin")
    try:
        def _run_curl(range_header: str | None) -> tuple[int, str, str, int]:
            cmd = [
                curl_exe, "-sSL", "--max-redirs", "8", "--connect-timeout", "4", "--max-time", "8",
                "-A", _CHROME_UA,
                "-H", f"Accept: {_BROWSER_HEADERS['Accept']}",
                "-H", f"Accept-Language: {_BROWSER_HEADERS['Accept-Language']}",
                "-c", cookie_jar, "-b", cookie_jar,
                "-D", header_file, "-o", body_file,
                "-w", "%{http_code}\n%{url_effective}\n%{content_type}",
            ]
            if referer:
                cmd.extend(["-e", referer])
            if proxy and proxy.strip():
                cmd.extend(["-x", proxy.strip()])
            else:
                try:
                    p_u = urllib.parse.urlsplit(url)
                    h_low = (p_u.hostname or "").lower()
                    with _DOH_LOCK:
                        doh_hit = _DOH_CACHE.get(h_low)
                    if doh_hit and doh_hit[0] > time.monotonic() and doh_hit[1]:
                        port_n = p_u.port or (443 if p_u.scheme == "https" else 80)
                        cmd.extend(["--resolve", f"{h_low}:{port_n}:{doh_hit[1][0]}"])
                except Exception:
                    pass
            if range_header:
                cmd.extend(["-r", range_header])
            cmd.append(url)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW)
            lines = (proc.stdout or "").strip().splitlines()
            code = int(lines[0]) if lines and lines[0].isdigit() else 0
            eff_url = lines[1].strip() if len(lines) > 1 and lines[1].strip() else url
            ct = lines[2].strip() if len(lines) > 2 else ""
            return proc.returncode, eff_url, ct, code

        rc, final_url, ct, status = _run_curl("0-524287")
        if rc != 0 and not status:
            rc, final_url, ct, status = _run_curl(None)
        if not status:
            return None

        headers_raw = Path(header_file).read_text(encoding="utf-8", errors="ignore") if os.path.isfile(header_file) else ""
        cd_match = re.findall(r"^content-disposition:\s*(.+)$", headers_raw, re.IGNORECASE | re.MULTILINE)
        cl_match = re.findall(r"^content-length:\s*(\d+)$", headers_raw, re.IGNORECASE | re.MULTILINE)
        cd = cd_match[-1].strip() if cd_match else ""
        cl = int(cl_match[-1]) if cl_match else None

        is_direct, is_media, _ = _is_direct_media_or_file_response(final_url, ct, cd)
        html_text = ""
        if not is_direct and os.path.isfile(body_file):
            with open(body_file, "rb") as fh:
                html_text = fh.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            if status == 206 and len(html_text) >= 500000 and not re.search(r"\.(?:m3u8|mp4|mpd)|<video|og:video", html_text, re.I):
                _run_curl(None)
                with open(body_file, "rb") as fh:
                    html_text = fh.read(2 * 1024 * 1024).decode("utf-8", errors="replace")

        cookie_pairs: list[str] = []
        if os.path.isfile(cookie_jar):
            for line in Path(cookie_jar).read_text(encoding="utf-8", errors="ignore").splitlines():
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7:
                    cookie_pairs.append(f"{parts[5]}={parts[6]}")

        return {
            "final_url": final_url,
            "status": status,
            "content_type": ct,
            "content_disposition": cd,
            "content_length": cl,
            "html": html_text,
            "cookies": "; ".join(cookie_pairs),
            "is_html": not is_direct and ("html" in ct.lower() or "<html" in html_text[:512].lower() or "<video" in html_text.lower()),
        }
    except Exception as exc:
        _log.debug(f"curl probe note: {exc}")
        return None
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _fetch_url_resilient(url: str, proxy: str | None = None, referer: str | None = None, budget_sec: float = 5.5) -> dict[str, Any] | None:
    """Fetch URL metadata/HTML while breaking redirect loops and preserving session cookies."""
    deadline = time.monotonic() + max(2.0, budget_sec)
    try:
        import requests
    except Exception:
        return _curl_fetch_probe(url, proxy=proxy, referer=referer)

    proxies = {"http": proxy.strip(), "https": proxy.strip()} if (proxy and proxy.strip()) else None

    def _attempt(start_url: str) -> tuple[dict[str, Any] | None, bool]:
        session = requests.Session()
        session.headers.update(_BROWSER_HEADERS)
        if referer:
            session.headers["Referer"] = referer
        current = start_url
        visited: set[str] = set()
        last_resp = None
        looped = False

        for _ in range(5):
            if current in visited or time.monotonic() >= deadline:
                looped = current in visited
                break
            visited.add(current)
            rem = max(1.5, min(4.0, deadline - time.monotonic()))
            try:
                resp = session.get(
                    current,
                    proxies=proxies,
                    timeout=rem,
                    allow_redirects=False,
                    stream=True,
                )
            except Exception as req_exc:
                if _is_isp_network_block(req_exc, has_proxy=bool(proxies)):
                    return {
                        "final_url": current,
                        "status": 0,
                        "blocked": True,
                        "error": _extract_full_error_chain(req_exc),
                        "html": "",
                        "cookies": "",
                        "is_html": False,
                    }, False
                return None, False

            last_resp = resp
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("Location") or "").strip()
                if not loc:
                    break
                next_url = urllib.parse.urljoin(current, loc)
                if next_url in visited:
                    looped = True
                    break
                session.headers["Referer"] = current
                resp.close()
                current = next_url
                continue
            break

        if last_resp is None:
            return None, looped

        try:
            ct = last_resp.headers.get("Content-Type", "")
            cd = last_resp.headers.get("Content-Disposition", "")
            cl_raw = last_resp.headers.get("Content-Length")
            cl = int(cl_raw) if (cl_raw and cl_raw.isdigit()) else None
            final_url = last_resp.url or current
            is_direct, _, _ = _is_direct_media_or_file_response(final_url, ct, cd)

            html_text = ""
            if not is_direct:
                chunks: list[bytes] = []
                total_read = 0
                for chunk in last_resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    chunks.append(chunk)
                    total_read += len(chunk)
                    if total_read >= 2 * 1024 * 1024:
                        break
                html_text = b"".join(chunks).decode(last_resp.encoding or "utf-8", errors="replace")

            cookie_str = "; ".join(f"{k}={v}" for k, v in session.cookies.get_dict().items())
            is_html = not is_direct and (
                "html" in ct.lower()
                or "<html" in html_text[:512].lower()
                or "<video" in html_text.lower()
                or "og:video" in html_text.lower()
            )
            result = {
                "final_url": final_url,
                "status": last_resp.status_code,
                "content_type": ct,
                "content_disposition": cd,
                "content_length": cl,
                "html": html_text,
                "cookies": cookie_str,
                "is_html": is_html,
            }
            return result, looped
        finally:
            try:
                last_resp.close()
            except Exception:
                pass

    res, looped = _attempt(url)
    if res and res.get("blocked"):
        return res
    if res and 200 <= res["status"] < 400 and not looped:
        if res["is_html"] and res["html"]:
            refresh_url = _extract_meta_refresh_url(res["html"], res["final_url"])
            if refresh_url and refresh_url != res["final_url"]:
                refreshed, ref_looped = _attempt(refresh_url)
                if refreshed and not ref_looped and 200 <= refreshed["status"] < 400:
                    return refreshed
        return res

    # If redirected in a loop or blocked, probe top 3 canonical variants in parallel within remaining budget
    variants = _canonical_url_variants(url)[:3]
    if variants and time.monotonic() < deadline and (looped or not res or res["status"] in (403, 406, 503) or res["status"] >= 500):
        from concurrent.futures import ThreadPoolExecutor, as_completed
        pool = ThreadPoolExecutor(max_workers=len(variants))
        try:
            futures = [pool.submit(_attempt, v) for v in variants]
            rem_wait = max(1.0, deadline - time.monotonic())
            for fut in as_completed(futures, timeout=rem_wait):
                try:
                    v_res, v_looped = fut.result()
                    if v_res and 200 <= v_res["status"] < 300 and not v_looped:
                        return v_res
                except Exception:
                    continue
        except Exception:
            pass
        finally:
            pool.shutdown(wait=False)

    if time.monotonic() < deadline + 1.0:
        curl_res = _curl_fetch_probe(url, proxy=proxy, referer=referer)
        if curl_res and 200 <= curl_res["status"] < 400:
            return curl_res

    return res


def _decode_kvs_url(raw_url: str, license_code: str) -> str:
    """Decode KVS kt_player obfuscated URLs ('function/0/https://.../get_file/...') using license_code."""
    val = str(raw_url or "").strip()
    m_fn = re.match(r"^function/(\d+)/(https?://.+)$", val, re.IGNORECASE)
    if not m_fn:
        return val
    target = m_fn.group(2)
    clean_code = re.sub(r"[^\d]", "", str(license_code or ""))
    if len(clean_code) < 2:
        return target
    try:
        parsed = urllib.parse.urlparse(target)
        urlparts = parsed.path.split("/")
        if len(urlparts) <= 3 or len(urlparts[3]) < 32:
            return target
        modlicense = clean_code.replace("0", "1")
        center = len(modlicense) // 2
        fronthalf = int(modlicense[:center + 1])
        backhalf = int(modlicense[center:])
        modstr = str(4 * abs(fronthalf - backhalf))[:center + 1]
        license_values = [int(ch) for ch in clean_code]
        license_token = [
            (license_values[idx + offset] + current) % 10
            for idx, current in enumerate(map(int, modstr))
            for offset in range(4)
        ]
        hash_len = 32
        hash_ = urlparts[3][:hash_len]
        indices = list(range(hash_len))
        accum = 0
        for src in range(hash_len - 1, -1, -1):
            accum += license_token[src]
            dest = (src + accum) % hash_len
            indices[src], indices[dest] = indices[dest], indices[src]
        urlparts[3] = "".join(hash_[i] for i in indices) + urlparts[3][hash_len:]
        return urllib.parse.urlunparse(parsed._replace(path="/".join(urlparts)))
    except Exception:
        return target


def _clean_candidate_url(raw: str, base_url: str, kvs_license_code: str = "") -> str:
    val = _html.unescape(str(raw or "").strip().strip("'\""))
    val = val.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/").replace("\\u0026", "&")
    # KVS (kt_player) obfuscated URLs look like "function/0/https://.../get_file/..."
    if re.match(r"^function/\d+/", val, re.IGNORECASE):
        val = _decode_kvs_url(val, kvs_license_code)
    val = re.sub(r"^function/\d+/", "", val, flags=re.IGNORECASE)
    if not val or val.startswith(("data:", "blob:", "javascript:", "mailto:", "#")):
        return ""
    resolved = urllib.parse.urljoin(base_url, val)
    return resolved if _is_web_url(resolved) else ""


def _extract_media_from_html(html_text: str, page_url: str) -> dict[str, Any]:
    """Extract media streams, videos, audio, iframes, and metadata from raw HTML."""
    title = ""
    thumbnail = ""
    kvs_license_match = re.search(r"""license_code\s*[:=]\s*['"](\$\d+)['"]""", html_text, re.IGNORECASE)
    kvs_license_code = kvs_license_match.group(1) if kvs_license_match else ""
    for pattern in (
        r'<meta[^>]+(?:property|name)=["\'](?:og:title|twitter:title)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:title|twitter:title)["\']',
        r"<title[^>]*>(.*?)</title>",
    ):
        m = re.search(pattern, html_text, re.IGNORECASE | re.DOTALL)
        if m:
            title = re.sub(r"\s+", " ", _html.unescape(m.group(1))).strip()
            if title:
                break

    for pattern in (
        r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
        r'<video[^>]+poster=["\']([^"\']+)["\']',
    ):
        m = re.search(pattern, html_text, re.IGNORECASE)
        if m:
            thumb_cand = _clean_candidate_url(m.group(1), page_url)
            if thumb_cand:
                thumbnail = thumb_cand
                break

    seen: set[str] = set()
    candidates: list[dict[str, str]] = []
    ignore_re = re.compile(
        r"(doubleclick|googlesyndication|googletagmanager|google-analytics|facebook\.com/plugins|"
        r"recaptcha|favicon|sprite|preview_sprite|1x1|\.svg(?:$|\?)|\.css(?:$|\?)|\.js(?:$|\?))",
        re.IGNORECASE,
    )

    def _add(raw_url: str, kind: str) -> None:
        cleaned = _clean_candidate_url(raw_url, page_url, kvs_license_code)
        if not cleaned or cleaned in seen or cleaned == page_url:
            return
        if kind != "file" and ignore_re.search(cleaned):
            return
        seen.add(cleaned)
        path_lower = urllib.parse.urlsplit(cleaned).path.lower().rstrip("/")
        ext = Path(path_lower).suffix.lower().lstrip(".")
        candidates.append({"url": cleaned, "kind": kind, "ext": ext})

    # 1. Meta tags & JSON-LD
    for pat in (
        r'<meta[^>]+(?:property|name)=["\'](?:og:video(?::secure_url|:url)?|twitter:player:stream)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:video(?::secure_url|:url)?|twitter:player:stream)["\']',
        r'itemprop=["\']contentUrl["\'][^>]+content=["\']([^"\']+)["\']',
        r'"(?:contentUrl|embedUrl)"\s*:\s*"([^"]+)"',
    ):
        for m in re.finditer(pat, html_text, re.IGNORECASE):
            _add(m.group(1), "video")

    # 2. <video>, <audio>, <source> tags
    for m in re.finditer(
        r'<(?:video|audio|source)\b[^>]*?\b(?:src|data-src|data-url|data-hd|data-sd|data-file|data-video)=["\']([^"\']+)["\']',
        html_text,
        re.IGNORECASE,
    ):
        _add(m.group(1), "video")

    # 3. Tube/player config keys (KVS flashvars, VideoJS, JWPlayer, FluidPlayer)
    unescaped_html = (
        html_text.replace("\\/", "/")
        .replace("\\u002F", "/")
        .replace("\\u002f", "/")
        .replace("\\u0026", "&")
    )
    for m in re.finditer(
        r'(?:video_alt_url\d*|video_url_hd|video_url|hls_url|hls|stream_url|videoUrl|contentUrl|mp4|file|src)\s*["\']?\s*[:=]\s*["\']((?:function/\d+/)?(?:https?:|//|/)[^"\'\s<>]+?)["\']',
        unescaped_html,
        re.IGNORECASE,
    ):
        val = m.group(1)
        if re.search(r"\.(?:m3u8|mpd|mp4|webm|mkv|mov|m4v|mp3|m4a)(?:[/?#&]|$)|/get_file/", val, re.IGNORECASE):
            _add(val, "stream" if ".m3u8" in val.lower() or ".mpd" in val.lower() else "video")

    # 4. Inline HLS / DASH / MP4 / Audio URLs in scripts or HTML (supports trailing / before ?)
    for m in re.finditer(r'(?:https?:)?//[^\s"\'<>\\]+\.(?:m3u8|mpd)(?:[/?#&][^\s"\'<>\\]*)?', unescaped_html, re.IGNORECASE):
        _add(m.group(0), "stream")
    for m in re.finditer(
        r'(?:https?:)?//[^\s"\'<>\\]+\.(?:mp4|webm|mkv|mov|m4v|mp3|m4a|aac|ogg|opus|flac|wav)(?:[/?#&][^\s"\'<>\\]*)?',
        unescaped_html,
        re.IGNORECASE,
    ):
        _add(m.group(0), "video")

    # 5. Base64-encoded atob('...') media URLs
    import base64
    for m in re.finditer(r"atob\(\s*['\"]([A-Za-z0-9+/=]{20,500})['\"]\s*\)", unescaped_html):
        try:
            decoded = base64.b64decode(m.group(1)).decode("utf-8", errors="ignore")
            if re.search(r"https?://.*\.(?:m3u8|mpd|mp4|webm|mp3|m4a)", decoded, re.IGNORECASE):
                _add(decoded, "stream" if ".m3u8" in decoded.lower() else "video")
        except Exception:
            pass

    # 6. <iframe> / <embed> players
    for m in re.finditer(r'<(?:iframe|embed)\b[^>]*?\b(?:src|data-src)=["\']([^"\']+)["\']', html_text, re.IGNORECASE):
        _add(m.group(1), "iframe")

    # 7. Direct downloadable <a href="..."> links as fallback
    for m in re.finditer(
        r'<a\b[^>]*?\bhref=["\']([^"\']+\.(?:mp4|mkv|webm|mov|mp3|m4a|wav|flac|zip|rar|7z|tar|gz|pdf|apk|exe|msi|iso|dmg|docx?|xlsx?|pptx?|jpg|jpeg|png|webp|gif|avif|bmp)(?:\?[^"\']*)?)["\']',
        html_text,
        re.IGNORECASE,
    ):
        _add(m.group(1), "file")

    # 8. High-resolution webpage images (og:image, twitter:image, <picture>, <img>) kept separately for photo pages/galleries
    junk_img_re = re.compile(
        r"(?:favicon|apple-touch-icon|sprite|spacer|blank|pixel|1x1|tracking|beacon|"
        r"avatar|emoji|smiley|badge|flag|rating|loader|spinner|placeholder|doubleclick|"
        r"googlesyndication|googletagmanager|google-analytics|adservice|/ads/|"
        r"\.(?:ico|svg|css|js)(?:[?#]|$))",
        re.IGNORECASE,
    )
    img_seen: set[str] = set()
    images: list[dict[str, str]] = []

    def _add_image(raw_url: str) -> None:
        cleaned = _clean_candidate_url(raw_url, page_url, kvs_license_code)
        if not cleaned or cleaned in img_seen or cleaned == page_url:
            return
        if junk_img_re.search(cleaned):
            return
        img_seen.add(cleaned)
        path_lower = urllib.parse.urlsplit(cleaned).path.lower().rstrip("/")
        ext = Path(path_lower).suffix.lower().lstrip(".")
        if ext and f".{ext}" not in IMAGE_EXTENSIONS:
            ext = ""
        if not ext:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(cleaned).query)
            fmt_q = (qs.get("format") or qs.get("fm") or qs.get("ext") or [""])[0].lower().strip(".")
            if fmt_q == "jpeg":
                fmt_q = "jpg"
            if f".{fmt_q}" in IMAGE_EXTENSIONS:
                ext = fmt_q
        images.append({"url": cleaned, "kind": "image", "ext": ext or "jpg"})

    if thumbnail:
        _add_image(thumbnail)

    for pat in (
        r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::secure_url|:url)?|twitter:image(?::src)?)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image(?::secure_url|:url)?|twitter:image(?::src)?)["\']',
        r'<link[^>]+rel=["\']image_src["\'][^>]+href=["\']([^"\']+)["\']',
    ):
        for m in re.finditer(pat, html_text, re.IGNORECASE):
            _add_image(m.group(1))

    for m in re.finditer(r'<(?:img|source)\b([^>]{1,1200})>', html_text, re.IGNORECASE):
        attrs = m.group(1)
        w_m = re.search(r'\bwidth=["\']?(\d+)', attrs, re.IGNORECASE)
        h_m = re.search(r'\bheight=["\']?(\d+)', attrs, re.IGNORECASE)
        if (w_m and int(w_m.group(1)) < 64) or (h_m and int(h_m.group(1)) < 64):
            continue
        srcset_m = re.search(r'\b(?:data-srcset|srcset)=["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        if srcset_m:
            best_ss_url = ""
            best_ss_score = -1
            for part in srcset_m.group(1).split(","):
                tokens = part.strip().split()
                if not tokens:
                    continue
                u_tok = tokens[0]
                score = 0
                if len(tokens) > 1:
                    num_m = re.match(r"(\d+(?:\.\d+)?)(w|x)", tokens[1], re.IGNORECASE)
                    if num_m:
                        val = float(num_m.group(1))
                        score = int(val * (1000 if num_m.group(2).lower() == "x" else 1))
                if score >= best_ss_score:
                    best_ss_score = score
                    best_ss_url = u_tok
            if best_ss_url:
                _add_image(best_ss_url)
        for attr_m in re.finditer(r'\b(?:data-original|data-lazy-src|data-src|src)=["\']([^"\']+)["\']', attrs, re.IGNORECASE):
            _add_image(attr_m.group(1))
        if len(images) >= 20:
            break

    # Rank full/HD streams above low-res & preview thumbnails while keeping iframe/file order
    def _candidate_rank(idx_cand: tuple[int, dict[str, str]]) -> tuple[int, int, int]:
        idx, cand = idx_cand
        kind = cand.get("kind", "")
        u_low = cand.get("url", "").lower()
        kind_group = 0 if kind in {"stream", "video"} else (1 if kind == "iframe" else 2)
        if kind_group != 0:
            return (kind_group, 0, idx)
        is_preview = 1 if any(p in u_low for p in ("preview", "trailer", "teaser", "sample", "videos_screenshots", "_thumb")) else 0
        res_score = 0
        for height_pat, pts in (
            (r"(?:2160|4k)", -2160),
            (r"1440", -1440),
            (r"1080", -1080),
            (r"720", -720),
            (r"(?:_hd\b|hd\.mp4)", -600),
            (r"480", -480),
            (r"360", -360),
            (r"240", -240),
        ):
            if re.search(height_pat, u_low):
                res_score = pts
                break
        if res_score == 0 and ".m3u8" in u_low:
            res_score = -500
        return (0, is_preview * 10000 + res_score, idx)

    candidates = [c for _, c in sorted(enumerate(candidates), key=_candidate_rank)]
    return {"title": title, "thumbnail": thumbnail, "candidates": candidates, "images": images}


def _build_universal_info_dict(
    *,
    source_url: str,
    target_url: str,
    title: str,
    uploader: str,
    thumbnail: str = "",
    ext: str = "mp4",
    is_direct_file: bool = False,
    is_image: bool = False,
    is_audio_only: bool = False,
    content_length: int | None = None,
    referer: str | None = None,
    cookie_header: str | None = None,
    extra_images: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    ext_clean = (ext or ("jpg" if is_image else "bin" if is_direct_file else "mp4")).lower().lstrip(".")
    is_img_file = bool(is_image or (is_direct_file and f".{ext_clean}" in IMAGE_EXTENSIONS))
    effective_thumb = thumbnail or (target_url if is_img_file else "")

    _cache_resolved_source(
        source_url,
        {
            "target_url": target_url,
            "referer": referer or source_url,
            "cookie_header": cookie_header or "",
            "user_agent": _CHROME_UA,
            "is_direct_file": is_direct_file or is_img_file,
            "is_image": is_img_file,
            "ext": ext_clean,
            "title": title,
        },
    )
    if is_direct_file or is_img_file:
        size_str = format_bytes(content_length) or ext_clean.upper()
        if is_img_file:
            img_options: list[dict[str, Any]] = []
            all_imgs = [{"url": target_url, "ext": ext_clean}]
            seen_img_u = {target_url}
            for extra in (extra_images or []):
                eu = str(extra.get("url") or "").strip()
                if eu and eu not in seen_img_u:
                    seen_img_u.add(eu)
                    all_imgs.append({"url": eu, "ext": (extra.get("ext") or "jpg").lower().lstrip(".")})
            multi = len(all_imgs) > 1
            for idx_img, img_item in enumerate(all_imgs[:10], 1):
                i_ext = img_item["ext"] or "jpg"
                lbl = (
                    f"🖼️ الصورة {idx_img}{' (الرئيسية)' if idx_img == 1 else ''} ({i_ext.upper()})"
                    if multi
                    else f"🖼️ تنزيل الصورة مباشرة ({i_ext.upper()})"
                )
                img_options.append(
                    {
                        "label": lbl,
                        "format_id": f"direct_img_{idx_img}",
                        "ext": i_ext,
                        "type": "file",
                        "media_kind": "image",
                        "quality_tag": i_ext.upper(),
                        "size_str": size_str if idx_img == 1 else i_ext.upper(),
                        "direct_url": img_item["url"],
                    }
                )
            return {
                "is_playlist": False,
                "is_image": True,
                "media_kind": "image",
                "title": title,
                "uploader": uploader,
                "duration": f"{len(img_options)} صور متاحة" if multi else "صورة مباشرة",
                "thumbnail": effective_thumb,
                "extractor": "DirectFile",
                "is_live": False,
                "live_status": "",
                "video_options": img_options,
                "audio_options": [],
                "cleaned_url": source_url,
            }

        return {
            "is_playlist": False,
            "is_image": False,
            "media_kind": "file",
            "title": title,
            "uploader": uploader,
            "duration": "ملف مباشر",
            "thumbnail": effective_thumb,
            "extractor": "DirectFile",
            "is_live": False,
            "live_status": "",
            "video_options": [
                {
                    "label": f"📦 تنزيل الملف مباشرة ({ext_clean.upper()})",
                    "format_id": "direct",
                    "ext": ext_clean,
                    "type": "file",
                    "media_kind": "file",
                    "quality_tag": ext_clean.upper(),
                    "size_str": size_str,
                    "direct_url": target_url,
                }
            ],
            "audio_options": [],
            "cleaned_url": source_url,
        }

    video_options, audio_options = build_download_options()
    if is_audio_only:
        video_options = []
    return {
        "is_playlist": False,
        "title": title,
        "uploader": uploader,
        "duration": "غير معروف",
        "thumbnail": thumbnail,
        "extractor": "Universal",
        "is_live": False,
        "live_status": "",
        "video_options": video_options,
        "audio_options": audio_options,
        "cleaned_url": source_url,
    }


def _probe_universal_source(
    url: str,
    *,
    proxy: str | None = None,
    browser_cookies: str = "none",
    ffmpeg_path: str = "ffmpeg",
    referer: str | None = None,
    depth: int = 0,
    prefetched: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """
    Universal fallback returning either (ydl_info, resolved_meta) or (synthetic_card, None).
    """
    fetched = prefetched if prefetched is not None else _fetch_url_resilient(url, proxy=proxy, referer=referer)
    if not fetched or fetched.get("blocked"):
        return None, None

    final_url = fetched["final_url"] or url
    host = urllib.parse.urlsplit(final_url).hostname or "Web"
    slug = Path(urllib.parse.urlsplit(final_url).path).stem or host
    fallback_title = re.sub(r"[_-]+", " ", slug).strip() or host

    base_opts = _common_ydl_options(proxy)
    base_opts.update({
        "extract_flat": "in_playlist",
        "ffmpeg_location": ffmpeg_path,
        "socket_timeout": 5,
        "retries": 0,
        "extractor_retries": 0,
        "fragment_retries": 0,
    })
    _apply_cookies(base_opts, browser_cookies)

    # 1. Direct media or direct downloadable file
    is_direct, is_media, ext = _is_direct_media_or_file_response(
        final_url,
        fetched.get("content_type", ""),
        fetched.get("content_disposition", ""),
    )
    if is_direct:
        is_audio = ext in {e.lstrip(".") for e in AUDIO_EXTENSIONS} or fetched.get("content_type", "").lower().startswith("audio/")
        is_img = (not is_media) and (
            fetched.get("content_type", "").lower().startswith("image/")
            or f".{ext}" in IMAGE_EXTENSIONS
        )
        card = _build_universal_info_dict(
            source_url=url,
            target_url=final_url,
            title=fallback_title,
            uploader=host,
            thumbnail=final_url if is_img else "",
            ext=ext or ("jpg" if is_img else "mp4"),
            is_direct_file=not is_media,
            is_image=is_img,
            is_audio_only=is_audio,
            content_length=fetched.get("content_length"),
            referer=referer or final_url,
            cookie_header=fetched.get("cookies"),
        )
        return None, card

    # 2. Parse HTML first for instant direct video/stream extraction (avoids extra yt-dlp round-trips)
    html_text = fetched.get("html") or ""
    extracted = _extract_media_from_html(html_text, final_url) if html_text else {"title": "", "thumbnail": "", "candidates": []}
    title = extracted["title"] or fallback_title
    thumbnail = extracted["thumbnail"]
    candidates = extracted["candidates"]

    direct_media = [c for c in candidates if c["kind"] in ("stream", "video")]
    if direct_media:
        # Prefer full streams/videos over preview/trailer clips when multiple exist
        direct_media.sort(
            key=lambda c: (
                1 if re.search(r"(preview|trailer|teaser|sample)", c["url"], re.I) else 0,
                0 if c["kind"] == "stream" else 1,
            )
        )
        top = direct_media[0]
        is_aud = top["ext"] in {e.lstrip(".") for e in AUDIO_EXTENSIONS}
        card = _build_universal_info_dict(
            source_url=url,
            target_url=top["url"],
            title=title,
            uploader=host,
            thumbnail=thumbnail,
            ext=top["ext"] or "mp4",
            is_direct_file=False,
            is_audio_only=is_aud,
            referer=final_url,
            cookie_header=fetched.get("cookies"),
        )
        if len(direct_media) > 1:
            cached = _get_cached_source(url) or {}
            cached["backup_urls"] = [c["url"] for c in direct_media[1:4]]
            _cache_resolved_source(url, cached)
        return None, card

    # 3. If URL redirected cleanly to a different canonical URL, try yt-dlp once quickly
    if final_url != url:
        try:
            opts = _browser_ydl_options(base_opts, referer=url, cookie_header=fetched.get("cookies"))
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl_info = ydl.extract_info(final_url, download=False)
            if ydl_info:
                _cache_resolved_source(
                    url,
                    {
                        "target_url": final_url,
                        "referer": url,
                        "cookie_header": fetched.get("cookies") or "",
                        "user_agent": _CHROME_UA,
                        "is_direct_file": False,
                    },
                )
                return ydl_info, None
        except Exception:
            pass

    # 4. Try top iframe embed quickly via yt-dlp, or probe top iframe once recursively
    iframes = [c for c in candidates if c["kind"] == "iframe"][:1]
    for cand in iframes:
        cand_url = cand["url"]
        try:
            opts = _browser_ydl_options(base_opts, referer=final_url, cookie_header=fetched.get("cookies"))
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl_info = ydl.extract_info(cand_url, download=False)
            if ydl_info:
                if not ydl_info.get("title"):
                    ydl_info["title"] = title
                if not ydl_info.get("thumbnail") and thumbnail:
                    ydl_info["thumbnail"] = thumbnail
                _cache_resolved_source(
                    url,
                    {
                        "target_url": cand_url,
                        "referer": final_url,
                        "cookie_header": fetched.get("cookies") or "",
                        "user_agent": _CHROME_UA,
                        "is_direct_file": False,
                    },
                )
                return ydl_info, None
        except Exception:
            pass

    if depth == 0 and iframes:
        cand = iframes[0]
        sub_ydl, sub_card = _probe_universal_source(
            cand["url"],
            proxy=proxy,
            browser_cookies=browser_cookies,
            ffmpeg_path=ffmpeg_path,
            referer=final_url,
            depth=1,
        )
        if sub_ydl:
            sub_meta = _get_cached_source(cand["url"]) or {
                "target_url": cand["url"],
                "referer": final_url,
                "cookie_header": fetched.get("cookies") or "",
                "user_agent": _CHROME_UA,
                "is_direct_file": False,
            }
            _cache_resolved_source(url, sub_meta)
            if not sub_ydl.get("title"):
                sub_ydl["title"] = title
            if not sub_ydl.get("thumbnail") and thumbnail:
                sub_ydl["thumbnail"] = thumbnail
            return sub_ydl, None
        if sub_card:
            sub_meta = _get_cached_source(cand["url"])
            if sub_meta:
                _cache_resolved_source(url, sub_meta)
            sub_card["cleaned_url"] = url
            if sub_card.get("title") in ("", host) and title:
                sub_card["title"] = title
            if not sub_card.get("thumbnail") and thumbnail:
                sub_card["thumbnail"] = thumbnail
            return None, sub_card

    # 5. Fallback to direct file links found in HTML <a href="...">
    file_cands = [c for c in candidates if c["kind"] == "file"]
    if file_cands:
        top = file_cands[0]
        ext_f = top["ext"] or "bin"
        is_media_ext = f".{ext_f}" in MEDIA_EXTENSIONS
        is_img_ext = f".{ext_f}" in IMAGE_EXTENSIONS
        card = _build_universal_info_dict(
            source_url=url,
            target_url=top["url"],
            title=title,
            uploader=host,
            thumbnail=top["url"] if is_img_ext else thumbnail,
            ext=ext_f,
            is_direct_file=not is_media_ext,
            is_image=is_img_ext,
            is_audio_only=f".{ext_f}" in AUDIO_EXTENSIONS,
            referer=final_url,
            cookie_header=fetched.get("cookies"),
        )
        return None, card

    # 6. Fallback to webpage images / photo galleries when page has no video or direct file
    image_cands = list(extracted.get("images") or [])
    if image_cands:
        top = image_cands[0]
        card = _build_universal_info_dict(
            source_url=url,
            target_url=top["url"],
            title=title,
            uploader=host,
            thumbnail=top["url"],
            ext=top["ext"] or "jpg",
            is_direct_file=True,
            is_image=True,
            referer=final_url,
            cookie_header=fetched.get("cookies"),
            extra_images=image_cands[1:10],
        )
        return None, card

    return None, None


def validate_link(url: str, proxy: str | None = None) -> dict[str, Any]:
    normalized = clean_url(url, keep_mix_playlist=True)
    if not _is_web_url(normalized):
        return {"valid": False, "reason": "أدخل رابطًا يبدأ بـ http:// أو https://"}

    options = _common_ydl_options(proxy)
    options.update({"extract_flat": True, "playlistend": 1, "socket_timeout": 6, "retries": 0, "extractor_retries": 0})
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(normalized, download=False)
        if not info:
            return {"valid": False, "reason": "تعذر الوصول للرابط أو المنصة غير مدعومة."}
        return {
            "valid": True,
            "title": info.get("title") or "مقطع وسائط",
            "platform": info.get("extractor_key") or info.get("extractor") or "منصة وسائط",
            "cleaned_url": normalized,
        }
    except Exception as exc:
        if _is_isp_network_block(exc, has_proxy=bool(proxy)):
            return {"valid": False, "reason": clean_error_message(exc, url=normalized)}
        if "unviewable" in str(exc).lower():
            fallback = _find_youtube_video_fallback(url) or _find_youtube_video_fallback(normalized)
            if fallback and fallback != normalized:
                try:
                    with yt_dlp.YoutubeDL(options) as ydl:
                        fallback_info = ydl.extract_info(fallback, download=False)
                    if fallback_info:
                        return {
                            "valid": True,
                            "title": fallback_info.get("title") or "مقطع وسائط",
                            "platform": fallback_info.get("extractor_key") or fallback_info.get("extractor") or "منصة وسائط",
                            "cleaned_url": fallback,
                        }
                except Exception:
                    pass
        if not _is_youtube_url(normalized):
            try:
                ydl_info, card = _probe_universal_source(normalized, proxy=proxy)
                if ydl_info:
                    return {
                        "valid": True,
                        "title": ydl_info.get("title") or "مقطع وسائط",
                        "platform": ydl_info.get("extractor_key") or ydl_info.get("extractor") or "منصة وسائط",
                        "cleaned_url": normalized,
                    }
                if card:
                    return {
                        "valid": True,
                        "title": card.get("title") or "ملف وسائط",
                        "platform": card.get("extractor") or "رابط مباشر",
                        "cleaned_url": normalized,
                    }
            except Exception:
                pass
        return {"valid": False, "reason": clean_error_message(exc, url=normalized)}


def _current_ytdlp_version() -> str:
    return str(getattr(getattr(yt_dlp, "version", None), "__version__", "unknown"))


def _version_tuple(value: str) -> tuple:
    numbers = [int(part) for part in re.findall(r"\d+", str(value or ""))[:4]]
    return tuple((numbers + [0, 0, 0, 0])[:4])


def _write_ytdlp_state(state_path: str, checked_at: float, returncode: int, version: str | None = None) -> None:
    try:
        with open(state_path, "w", encoding="utf-8") as handle:
            json.dump(
                {"checked_at": checked_at, "returncode": returncode, "version": version or _current_ytdlp_version()},
                handle,
            )
    except Exception:
        pass


def _extract_ytdlp_wheel(wheel_path: str, target_dir: str) -> None:
    import zipfile

    staging = target_dir + ".staging"
    backup_dir = target_dir + ".old"
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging, exist_ok=True)
    try:
        with zipfile.ZipFile(wheel_path) as archive:
            members = [name for name in archive.namelist() if name.startswith("yt_dlp/")]
            if "yt_dlp/__init__.py" not in members:
                raise RuntimeError("حزمة yt-dlp المنزّلة غير صالحة")
            archive.extractall(staging, members=members)
        moved_old = False
        if os.path.isdir(target_dir):
            shutil.rmtree(backup_dir, ignore_errors=True)
            os.replace(target_dir, backup_dir)
            moved_old = True
        try:
            os.replace(staging, target_dir)
        except Exception:
            if moved_old and os.path.isdir(backup_dir) and not os.path.exists(target_dir):
                os.replace(backup_dir, target_dir)
            raise
        if moved_old:
            shutil.rmtree(backup_dir, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _update_ytdlp_frozen(state_path: str, force: bool) -> dict[str, Any]:
    """Download the latest yt-dlp wheel from PyPI and stage it for the next run."""
    import tempfile
    import urllib.request

    now = time.time()
    current_version = _current_ytdlp_version()

    if not force:
        try:
            with open(state_path, "r", encoding="utf-8") as handle:
                state = json.load(handle)
            wait_sec = 24 * 60 * 60 if int(state.get("returncode", 1)) == 0 else 600
            if now - float(state.get("checked_at", 0)) < wait_sec:
                return {"updated": False, "reason": "recently_checked", "version": current_version}
        except Exception:
            pass

    try:
        request = urllib.request.Request(
            "https://pypi.org/pypi/yt-dlp/json",
            headers={"User-Agent": "SDN-Downloader-Ultra"},
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode("utf-8"))

        latest_version = str((data.get("info") or {}).get("version") or "")
        wheel_url = ""
        wheel_sha256 = ""
        for file_info in data.get("urls") or []:
            if file_info.get("packagetype") == "bdist_wheel" and str(file_info.get("filename", "")).endswith(".whl"):
                wheel_url = str(file_info.get("url") or "")
                wheel_sha256 = str((file_info.get("digests") or {}).get("sha256") or "")
                break

        if not latest_version or not wheel_url:
            return {"updated": False, "reason": "no_release_found", "version": current_version}

        if _version_tuple(latest_version) <= _version_tuple(current_version):
            _write_ytdlp_state(state_path, now, 0, current_version)
            return {"updated": False, "reason": "up_to_date", "version": current_version}

        with tempfile.TemporaryDirectory(prefix="sdn-ytdlp-") as temp_dir:
            wheel_path = os.path.join(temp_dir, "yt_dlp_update.whl")
            wheel_request = urllib.request.Request(wheel_url, headers={"User-Agent": "SDN-Downloader-Ultra"})
            with urllib.request.urlopen(wheel_request, timeout=180) as response, open(wheel_path, "wb") as output:
                shutil.copyfileobj(response, output)

            if not wheel_sha256:
                raise RuntimeError("تعذر التحقق من بصمة حزمة yt-dlp (SHA-256 مفقودة)")
            digest = hashlib.sha256()
            with open(wheel_path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest().lower() != wheel_sha256.lower():
                raise RuntimeError("فشل التحقق من بصمة حزمة yt-dlp")

            _extract_ytdlp_wheel(wheel_path, _user_ytdlp_path())

        _write_ytdlp_state(state_path, now, 0, latest_version)
        _log.info(f"yt-dlp engine updated: {current_version} -> {latest_version} (restart required)")
        return {"updated": True, "reason": "installed", "version": latest_version, "restart_required": True}
    except Exception as exc:
        _log.warning(f"yt-dlp engine update failed: {exc}")
        _write_ytdlp_state(state_path, now, 1, current_version)
        return {"updated": False, "reason": clean_error_message(exc), "version": current_version}


def auto_update_ytdlp(force: bool = False) -> dict[str, Any]:
    """Update yt-dlp: pip in development, verified PyPI wheel in packaged builds."""
    state_path = os.path.join(os.path.expanduser("~"), ".sdn_ytdlp_update.json")

    if getattr(sys, "frozen", False):
        return _update_ytdlp_frozen(state_path, force)

    now = time.time()
    if not force:
        try:
            with open(state_path, "r", encoding="utf-8") as handle:
                state = json.load(handle)
            wait_sec = 24 * 60 * 60 if int(state.get("returncode", 1)) == 0 else 600
            if now - float(state.get("checked_at", 0)) < wait_sec:
                return {
                    "updated": False,
                    "reason": "recently_checked",
                    "version": _current_ytdlp_version(),
                }
        except Exception:
            pass

    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--upgrade",
                "yt-dlp",
            ],
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=_NO_WINDOW,
        )
        _write_ytdlp_state(state_path, now, result.returncode)
        return {
            "updated": result.returncode == 0,
            "reason": "checked",
            "version": _current_ytdlp_version(),
        }
    except Exception as exc:
        return {"updated": False, "reason": clean_error_message(exc), "version": _current_ytdlp_version()}



def format_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return "غير معروف"
    try:
        total = max(0, int(seconds))
        minutes, secs = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
    except Exception:
        return "غير معروف"


def format_bytes(bytes_num: int | float | None) -> str:
    if bytes_num is None:
        return ""
    try:
        size = float(bytes_num)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024 or unit == "TB":
                precision = 0 if unit == "B" else (2 if unit in {"GB", "TB"} else 1)
                return f"{size:.{precision}f} {unit}"
            size /= 1024
    except Exception:
        return ""
    return ""


def get_format_size(fmt: dict[str, Any], duration: int | float | None = None) -> str:
    file_size = fmt.get("filesize") or fmt.get("filesize_approx")
    if file_size:
        return format_bytes(file_size)
    total_bitrate = fmt.get("tbr")
    if total_bitrate and duration:
        return format_bytes((float(total_bitrate) * 1000 / 8) * float(duration))
    return ""


def _video_selector(height: int | None) -> str:
    height_filter = f"[height<={height}]" if height else ""
    # Prefer H.264 + M4A for broad Windows/Android compatibility, with resilient fallbacks.
    return (
        f"bestvideo{height_filter}[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
        f"bestvideo{height_filter}[ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo{height_filter}+bestaudio/"
        f"best{height_filter}[ext=mp4]/best{height_filter}/best"
    )


def build_download_options() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    video_specs = [
        ("🎬 أفضل جودة متاحة", None, "Best"),
        ("🎥 جودة 4K Ultra HD (2160p)", 2160, "2160p"),
        ("📺 جودة 2K Quad HD (1440p)", 1440, "1440p"),
        ("💻 جودة Full HD (1080p)", 1080, "1080p"),
        ("📱 جودة HD (720p)", 720, "720p"),
        ("⚙️ جودة SD (480p)", 480, "480p"),
        ("⚡ جودة خفيفة (360p)", 360, "360p"),
        ("📉 جودة اقتصادية (240p)", 240, "240p"),
        ("📦 أصغر حجم فيديو متاح", 144, "144p"),
    ]
    video_options = [
        {
            "label": label,
            "format_id": _video_selector(height),
            "ext": "mp4",
            "type": "video",
            "quality_tag": tag,
            "size_str": "أعلى جودة" if height is None else tag,
        }
        for label, height, tag in video_specs
    ]

    audio_options = [
        {
            "label": f"🎵 صوت MP3 بجودة {quality} kbps",
            "format_id": "bestaudio[ext=m4a]/bestaudio/best",
            "ext": "mp3",
            "type": "audio",
            "quality": str(quality),
            "quality_tag": f"MP3-{quality}k",
            "size_str": f"{quality}k",
        }
        for quality in (320, 256, 192, 128, 64)
    ]
    audio_options.extend(
        [
            {
                "label": "🎶 صوت M4A/AAC متوافق وعالي الجودة",
                "format_id": "bestaudio[ext=m4a]/bestaudio/best",
                "ext": "m4a",
                "type": "audio",
                "quality": "256",
                "quality_tag": "M4A",
                "size_str": "M4A",
            },
            {
                "label": "🎼 صوت FLAC بدون فقدان",
                "format_id": "bestaudio/best",
                "ext": "flac",
                "type": "audio",
                "quality": "0",
                "quality_tag": "FLAC",
                "size_str": "Lossless",
            },
        ]
    )
    return video_options, audio_options


def _safe_quality_tag(option: dict[str, Any]) -> str:
    raw = option.get("quality_tag") or option.get("quality") or option.get("ext") or option.get("type") or "media"
    return re.sub(r"[^0-9A-Za-z._-]+", "-", str(raw)).strip("-")[:32] or "media"


def _path_to_uri(path: str | None) -> str:
    if not path:
        return ""
    try:
        return Path(path).resolve().as_uri()
    except Exception:
        return ""


_MAJOR_YTDLP_HOSTS = {
    "youtube.com", "youtu.be", "tiktok.com", "instagram.com", "facebook.com",
    "fb.watch", "twitter.com", "x.com", "soundcloud.com", "vimeo.com",
    "dailymotion.com", "twitch.tv", "reddit.com", "bilibili.com", "kick.com",
}


def _is_major_platform(url: str) -> bool:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        return any(host == d or host.endswith("." + d) for d in _MAJOR_YTDLP_HOSTS)
    except Exception:
        return False


def _sanitize_filename_template(
    raw_template: str | None,
    *,
    is_playlist: bool,
    quality_tag: str,
    run_token: str,
) -> str:
    """Build a safe yt-dlp filename template matching YTDLnis custom templates or SDN defaults."""
    tmpl = str(raw_template or "").strip()
    if tmpl:
        tmpl = re.sub(r"^[A-Za-z]:", "", tmpl).replace("\\", "/").lstrip("/")
        tmpl = "/".join(seg for seg in tmpl.split("/") if seg and seg not in (".", ".."))
        tmpl = re.sub(r'[<>:"|?*\x00-\x1f]+', "_", tmpl).strip(" .")
    if not tmpl:
        if is_playlist:
            return f"%(playlist_index,autonumber)03d - %(title).160B [%(id)s] [{quality_tag}].%(ext)s"
        return f"%(title).180B [%(id)s] [{quality_tag}] [{run_token}].%(ext)s"
    if "%(ext)" not in tmpl:
        tmpl = f"{tmpl}.%(ext)s"
    if is_playlist and "%(playlist_index" not in tmpl:
        tmpl = f"%(playlist_index,autonumber)03d - {tmpl}"
    return tmpl


_ALL_SPONSORBLOCK_CATS = [
    "sponsor",
    "intro",
    "outro",
    "selfpromo",
    "preview",
    "filler",
    "interaction",
    "music_offtopic",
]


def _parse_sponsorblock_categories(raw: Any) -> list[str]:
    if not raw or raw is True:
        return ["sponsor", "selfpromo", "interaction", "intro", "outro"]
    if isinstance(raw, (list, tuple, set)):
        items = [str(x).strip().lower() for x in raw if str(x).strip()]
    else:
        items = [x.strip().lower() for x in str(raw).split(",") if x.strip()]
    if "all" in items:
        return list(_ALL_SPONSORBLOCK_CATS)
    valid = [x for x in items if x in _ALL_SPONSORBLOCK_CATS]
    return valid or ["sponsor", "selfpromo", "interaction", "intro", "outro"]


def _apply_safe_custom_ytdlp_args(ydl_options: dict[str, Any], custom_args: str | None) -> None:
    """Safely parse user-supplied yt-dlp flags (like YTDLnis Custom Commands) excluding shell/path escape flags."""
    raw = str(custom_args or "").strip()
    if not raw:
        return
    import shlex
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError:
        tokens = raw.split()
    allowed_no_val = {
        "--geo-bypass", "--no-playlist", "--yes-playlist", "--no-mtime", "--no-part",
        "--continue", "-c", "--no-overwrites", "--force-overwrites", "--embed-metadata",
        "--add-metadata", "--embed-thumbnail", "--embed-chapters", "--embed-subs",
        "--write-subs", "--write-auto-subs", "--split-chapters", "--force-keyframes-at-cuts",
        "--format-sort-force", "--prefer-free-formats", "--no-warnings", "--quiet", "-q",
        "--ignore-errors", "-i", "--no-abort-on-error", "--live-from-start",
        "--hls-use-mpegts", "--hls-prefer-native", "--hls-prefer-ffmpeg",
    }
    allowed_with_val = {
        "--geo-bypass-country", "--playlist-start", "--playlist-end", "--playlist-items",
        "--max-downloads", "--limit-rate", "-r", "--retries", "--fragment-retries",
        "--concurrent-fragments", "-N", "--buffer-size", "--http-chunk-size",
        "--socket-timeout", "--sleep-interval", "--max-sleep-interval", "--sub-langs",
        "--convert-subs", "--sub-format", "--sponsorblock-mark", "--sponsorblock-remove",
        "--merge-output-format", "--remux-video", "--recode-video", "--audio-format",
        "--audio-quality", "--format-sort", "-S", "--wait-for-video", "--fixup",
    }
    filtered: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok.startswith("-"):
            continue
        if "=" in tok:
            flag_raw, val = tok.split("=", 1)
            flag_key = flag_raw.lower() if flag_raw.startswith("--") else flag_raw
            if flag_key in allowed_with_val:
                filtered.append(f"{flag_raw}={val}")
        else:
            flag_key = tok.lower() if tok.startswith("--") else tok
            if flag_key in allowed_no_val:
                filtered.append(tok)
            elif flag_key in allowed_with_val:
                if i < len(tokens) and not tokens[i].startswith("-"):
                    filtered.append(tok)
                    filtered.append(tokens[i])
                    i += 1
    if not filtered:
        return
    try:
        _, _, _, baseline_opts = yt_dlp.parse_options([])
        _, _, _, parsed_opts = yt_dlp.parse_options(filtered)
    except BaseException:
        # Lightweight fallback for common flags if parser is mocked or unavailable
        if "--force-keyframes-at-cuts" in filtered:
            ydl_options["force_keyframes_at_cuts"] = True
        if "--no-check-certificates" in filtered or "--no-check-certificate" in filtered:
            ydl_options["nocheckcertificate"] = True
        if "--geo-bypass" in filtered:
            ydl_options["geo_bypass"] = True
        return
    safe_keys = {
        "format_sort", "format_sort_force", "concurrent_fragment_downloads",
        "ratelimit", "nocheckcertificate", "geo_bypass", "geo_bypass_country",
        "force_keyframes_at_cuts", "subtitleslangs", "subtitlesformat",
        "writesubtitles", "writeautomaticsub", "extractor_args",
        "retries", "fragment_retries", "compat_opts", "age_limit",
        "ignoreerrors", "hls_prefer_native", "sleep_interval",
    }
    for key in safe_keys:
        if key not in parsed_opts or parsed_opts[key] is None:
            continue
        if parsed_opts[key] == baseline_opts.get(key):
            continue
        if key == "extractor_args" and isinstance(parsed_opts[key], dict):
            existing = ydl_options.setdefault("extractor_args", {})
            for ext_k, ext_v in parsed_opts[key].items():
                if isinstance(ext_v, dict):
                    existing.setdefault(ext_k, {}).update(ext_v)
                else:
                    existing[ext_k] = ext_v
        else:
            ydl_options[key] = parsed_opts[key]


class MediaDownloader:
    def __init__(self, browser_sniffer: Callable[[str], dict[str, Any] | None] | None = None) -> None:
        _install_ytdlp_postprocessor_guards()
        self.ffmpeg_path = get_ffmpeg_path()
        self._cancel_event = threading.Event()
        self._download_lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self._active_procs: set[subprocess.Popen[Any]] = set()
        self._browser_sniffer = browser_sniffer

    def _register_proc(self, proc: subprocess.Popen[Any]) -> None:
        with self._proc_lock:
            self._active_procs.add(proc)

    def _unregister_proc(self, proc: subprocess.Popen[Any]) -> None:
        with self._proc_lock:
            self._active_procs.discard(proc)

    def _terminate_child_ffmpeg_procs(self) -> None:
        """Immediately terminate any child ffmpeg.exe spawned by THIS process during yt-dlp MP3/merge postprocessing."""
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes

            TH32CS_SNAPPROCESS = 0x00000002
            PROCESS_TERMINATE = 0x0001

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            k32 = ctypes.windll.kernel32
            snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if snap == wintypes.HANDLE(-1).value:
                return
            try:
                my_pid = os.getpid()
                entry = PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                if k32.Process32FirstW(snap, ctypes.byref(entry)):
                    while True:
                        exe_name = str(entry.szExeFile or "").lower()
                        if entry.th32ParentProcessID == my_pid and exe_name in ("ffmpeg.exe", "ffprobe.exe", "aria2c.exe"):
                            h = k32.OpenProcess(PROCESS_TERMINATE, False, entry.th32ProcessID)
                            if h:
                                try:
                                    k32.TerminateProcess(h, 1)
                                finally:
                                    k32.CloseHandle(h)
                        if not k32.Process32NextW(snap, ctypes.byref(entry)):
                            break
            finally:
                k32.CloseHandle(snap)
        except Exception:
            pass

    def cancel(self) -> bool:
        self._cancel_event.set()
        with self._proc_lock:
            procs = list(self._active_procs)
        for proc in procs:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception:
                pass
        self._terminate_child_ffmpeg_procs()
        return True

    def fetch_info(
        self,
        url: str,
        browser_cookies: str = "none",
        proxy: str | None = None,
    ) -> dict[str, Any]:
        normalized = clean_url(url, keep_mix_playlist=True)
        if not _is_web_url(normalized):
            raise ValueError("أدخل رابطًا صالحًا يبدأ بـ http:// أو https://")

        if _is_youtube_url(normalized):
            ensure_fast_js_runtime_async()

        is_major = _is_major_platform(normalized)
        ydl_options = _common_ydl_options(proxy)
        ydl_options.update(
            {
                "extract_flat": "in_playlist",
                "ffmpeg_location": self.ffmpeg_path,
                "socket_timeout": 6 if is_major else 4,
                "retries": 1 if is_major else 0,
                "extractor_retries": 1 if is_major else 0,
            }
        )
        parsed_norm = urllib.parse.urlsplit(normalized)
        norm_query = urllib.parse.parse_qs(parsed_norm.query)
        norm_list = (norm_query.get("list") or [""])[0].strip()
        norm_vid = (norm_query.get("v") or [""])[0].strip() or extract_video_id_from_mix(norm_list) or ""
        if norm_list.upper().startswith(("RD", "UL", "PU")):
            ydl_options["playlistend"] = 50

        _apply_cookies(ydl_options, browser_cookies)

        used_cookies = bool(ydl_options.get("cookiefile") or ydl_options.get("cookiesfrombrowser"))
        cookie_session_file = ydl_options.get("cookiefile")
        run_started_at = time.time()

        info = None
        prefetched_future = None
        prefetch_pool = None
        if not is_major:
            from concurrent.futures import ThreadPoolExecutor
            prefetch_pool = ThreadPoolExecutor(max_workers=1)
            prefetched_future = prefetch_pool.submit(_fetch_url_resilient, normalized, proxy)

        try:
            try:
                with yt_dlp.YoutubeDL(ydl_options) as ydl:
                    info = ydl.extract_info(normalized, download=False)
            except Exception as exc:
                exc_str = str(exc).lower()
                # If YouTube requested sign-in/bot confirmation and we have saved YouTube session cookies
                # that were not yet applied (even if dropdown defaulted to 'none'/'no_cookies'), retry with them.
                if (
                    not used_cookies
                    and _is_youtube_url(normalized)
                    and (browser_cookies or "").strip().lower() not in ("disabled", "off")
                    and any(p in exc_str for p in ("sign in to confirm", "not a bot", "login required"))
                ):
                    sess_path = get_youtube_session_cookie_path()
                    if os.path.isfile(sess_path) and os.path.getsize(sess_path) > 20:
                        try:
                            sess_opts = dict(ydl_options)
                            sess_opts["cookiefile"] = sess_path
                            with yt_dlp.YoutubeDL(sess_opts) as ydl_sess:
                                info = ydl_sess.extract_info(normalized, download=False)
                        except Exception:
                            pass

                # If cookies were used and extraction failed (e.g. YouTube session invalidation/reload),
                # automatically fallback to retry without cookies
                if not info and used_cookies:
                    is_cookie_block = any(p in exc_str for p in (
                        "the page needs to be reloaded",
                        "page needs to be reloaded",
                        "sign in to confirm",
                        "unplayable",
                        "playability",
                        "dpapi",
                        "cookie database",
                        "403",
                        "forbidden",
                    ))
                    if is_cookie_block:
                        try:
                            no_cookie_opts = dict(ydl_options)
                            no_cookie_opts.pop("cookiefile", None)
                            no_cookie_opts.pop("cookiesfrombrowser", None)
                            with yt_dlp.YoutubeDL(no_cookie_opts) as ydl_clean:
                                info = ydl_clean.extract_info(normalized, download=False)
                        except Exception:
                            pass

                if not info:
                    if norm_list:
                        mix_items = extract_youtube_mix(norm_vid, norm_list, proxy=proxy)
                        if mix_items:
                            video_options, audio_options = build_download_options()
                            return {
                                "is_playlist": True,
                                "title": f"قائمة تشغيل ({len(mix_items)} مقطع)",
                                "uploader": "YouTube Mix",
                                "thumbnail": mix_items[0].get("thumbnail") if mix_items else "",
                                "entry_count": len(mix_items),
                                "items": mix_items,
                                "video_options": video_options,
                                "audio_options": audio_options,
                                "cleaned_url": normalized,
                            }

                    if "unviewable" in str(exc).lower():
                        fallback_url = _find_youtube_video_fallback(url) or _find_youtube_video_fallback(normalized)
                        if fallback_url and fallback_url != normalized:
                            try:
                                try:
                                    with yt_dlp.YoutubeDL(ydl_options) as ydl:
                                        info = ydl.extract_info(fallback_url, download=False)
                                except Exception:
                                    if used_cookies:
                                        no_cookie_opts = dict(ydl_options)
                                        no_cookie_opts.pop("cookiefile", None)
                                        no_cookie_opts.pop("cookiesfrombrowser", None)
                                        with yt_dlp.YoutubeDL(no_cookie_opts) as ydl_clean:
                                            info = ydl_clean.extract_info(fallback_url, download=False)
                                    else:
                                        raise
                                normalized = fallback_url
                            except Exception:
                                raise RuntimeError(clean_error_message(exc, url=normalized)) from exc
                        else:
                            raise RuntimeError(clean_error_message(exc, url=normalized)) from exc
                    else:
                        if _is_isp_network_block(exc, has_proxy=bool(proxy)):
                            raise RuntimeError(clean_error_message(exc, url=normalized)) from exc

                        if not _is_youtube_url(normalized):
                            prefetched_data = None
                            if prefetched_future is not None:
                                try:
                                    prefetched_data = prefetched_future.result(timeout=5.0)
                                except Exception:
                                    prefetched_data = None
                            elif is_major:
                                try:
                                    prefetched_data = _fetch_url_resilient(normalized, proxy=proxy)
                                except Exception:
                                    prefetched_data = None

                            if prefetched_data and prefetched_data.get("blocked"):
                                raise RuntimeError(clean_error_message(prefetched_data.get("error") or "getaddrinfo failed", url=normalized)) from exc

                            try:
                                u_ydl_info, u_card = _probe_universal_source(
                                    normalized,
                                    proxy=proxy,
                                    browser_cookies=browser_cookies,
                                    ffmpeg_path=self.ffmpeg_path,
                                    prefetched=prefetched_data,
                                )
                                if u_ydl_info:
                                    info = u_ydl_info
                                elif u_card:
                                    return u_card
                            except Exception:
                                pass

                            if not info and callable(self._browser_sniffer):
                                try:
                                    sniffed = self._browser_sniffer(normalized)
                                    if sniffed and sniffed.get("target_url"):
                                        host = urllib.parse.urlsplit(normalized).hostname or "Web"
                                        card = _build_universal_info_dict(
                                            source_url=normalized,
                                            target_url=sniffed["target_url"],
                                            title=sniffed.get("title") or host,
                                            uploader=host,
                                            thumbnail=sniffed.get("thumbnail") or "",
                                            ext=sniffed.get("ext") or "mp4",
                                            is_direct_file=bool(sniffed.get("is_direct_file")),
                                            is_image=bool(sniffed.get("is_image")),
                                            is_audio_only=bool(sniffed.get("is_audio")),
                                            referer=sniffed.get("referer") or normalized,
                                            cookie_header=sniffed.get("cookie_header") or "",
                                            extra_images=sniffed.get("extra_images"),
                                        )
                                        cached = _get_cached_source(normalized) or {}
                                        if sniffed.get("user_agent"):
                                            cached["user_agent"] = sniffed["user_agent"]
                                        if sniffed.get("backup_urls"):
                                            cached["backup_urls"] = sniffed["backup_urls"]
                                        _cache_resolved_source(normalized, cached)
                                        return card
                                except Exception as _sniff_err:
                                    _log.debug(f"Browser sniffer note: {_sniff_err}")

                        if not info:
                            raise RuntimeError(clean_error_message(exc, url=normalized)) from exc

            # When yt-dlp's Generic extractor returns ext='unknown_video' on an extensionless direct image/file URL
            # (e.g. CDN photo URLs or /image/png), inspect the already-running prefetch response's Content-Type.
            if isinstance(info, dict) and not info.get("entries") and info.get("_type") not in {"playlist", "multi_video"}:
                g_ext = str(info.get("ext") or "").lower().lstrip(".")
                g_key = str(info.get("extractor_key") or info.get("extractor") or "").lower()
                g_has_codecs = any(
                    str(info.get(k) or "none").lower() not in ("", "none")
                    for k in ("vcodec", "acodec")
                )
                if g_key == "generic" and g_ext in ("", "unknown_video", "bin") and not info.get("formats") and not g_has_codecs:
                    probe_data = None
                    if prefetched_future is not None:
                        try:
                            probe_data = prefetched_future.result(timeout=3.5)
                        except Exception:
                            probe_data = None
                    elif not _is_youtube_url(normalized):
                        try:
                            probe_data = _fetch_url_resilient(normalized, proxy=proxy, budget_sec=3.5)
                        except Exception:
                            probe_data = None
                    if probe_data and not probe_data.get("blocked"):
                        p_url = probe_data.get("final_url") or normalized
                        p_ct = probe_data.get("content_type") or ""
                        p_cd = probe_data.get("content_disposition") or ""
                        p_direct, p_media, p_ext = _is_direct_media_or_file_response(p_url, p_ct, p_cd)
                        if p_direct and not p_media:
                            p_is_img = p_ct.lower().startswith("image/") or f".{p_ext}" in IMAGE_EXTENSIONS
                            p_host = urllib.parse.urlsplit(p_url).hostname or "Web"
                            return _build_universal_info_dict(
                                source_url=normalized,
                                target_url=p_url,
                                title=info.get("title") or Path(urllib.parse.urlsplit(p_url).path).stem or p_host,
                                uploader=info.get("uploader") or info.get("channel") or p_host,
                                thumbnail=p_url if p_is_img else (info.get("thumbnail") or ""),
                                ext=p_ext or ("jpg" if p_is_img else "bin"),
                                is_direct_file=True,
                                is_image=p_is_img,
                                content_length=probe_data.get("content_length"),
                                referer=normalized,
                                cookie_header=probe_data.get("cookies"),
                            )
        finally:
            if prefetch_pool is not None:
                prefetch_pool.shutdown(wait=False)

        if not info:
            raise RuntimeError("تعذر جلب معلومات الرابط. تحقق من الرابط ثم أعد المحاولة.")

        video_options, audio_options = build_download_options()
        entries = info.get("entries")
        is_playlist = info.get("_type") in {"playlist", "multi_video"} or isinstance(entries, (list, tuple))

        if not is_playlist and norm_list:
            mix_items = extract_youtube_mix(norm_vid, norm_list, proxy=proxy)
            if mix_items:
                return {
                    "is_playlist": True,
                    "title": info.get("title") or f"قائمة تشغيل ({len(mix_items)} مقطع)",
                    "uploader": info.get("uploader") or info.get("channel") or "YouTube",
                    "thumbnail": info.get("thumbnail") or (mix_items[0].get("thumbnail") if mix_items else ""),
                    "entry_count": len(mix_items),
                    "items": mix_items,
                    "video_options": video_options,
                    "audio_options": audio_options,
                    "cleaned_url": normalized,
                }

        if is_playlist:
            items: list[dict[str, Any]] = []
            for fallback_index, entry in enumerate(entries or [], 1):
                if not entry:
                    continue
                media_id = entry.get("id") or ""
                entry_url = entry.get("webpage_url") or entry.get("original_url") or entry.get("url") or ""
                if entry_url and not str(entry_url).startswith(("http://", "https://")) and media_id:
                    entry_url = f"https://www.youtube.com/watch?v={media_id}"
                index = entry.get("playlist_index") or fallback_index
                thumbnail = entry.get("thumbnail")
                if not thumbnail and media_id:
                    thumbnail = f"https://i.ytimg.com/vi/{media_id}/hqdefault.jpg"
                items.append(
                    {
                        "index": int(index),
                        "title": entry.get("title") or f"مقطع {fallback_index}",
                        "url": entry_url,
                        "duration": format_duration(entry.get("duration")),
                        "thumbnail": thumbnail or "",
                        "selected": True,
                    }
                )

            if not items:
                raise RuntimeError("القائمة فارغة أو خاصة ولا تحتوي عناصر قابلة للتنزيل.")

            return {
                "is_playlist": True,
                "title": info.get("title") or "قائمة تشغيل",
                "uploader": info.get("uploader") or info.get("channel") or info.get("extractor_key") or "منصة وسائط",
                "thumbnail": info.get("thumbnail") or items[0].get("thumbnail") or "",
                "entry_count": len(items),
                "items": items,
                "video_options": video_options,
                "audio_options": audio_options,
                "cleaned_url": normalized,
            }

        # Direct image or direct non-media file matched by yt-dlp's Generic extractor
        if not is_playlist:
            info_ext = str(info.get("ext") or "").lower().lstrip(".")
            info_direct_url = str(info.get("url") or normalized).strip()
            has_media_codecs = any(
                str(info.get(k) or "none").lower() not in ("", "none")
                for k in ("vcodec", "acodec")
            )
            info_formats = info.get("formats") or []
            if info_ext and f".{info_ext}" in IMAGE_EXTENSIONS and (not info_formats or not has_media_codecs):
                host = urllib.parse.urlsplit(normalized).hostname or "Web"
                return _build_universal_info_dict(
                    source_url=normalized,
                    target_url=info_direct_url,
                    title=info.get("title") or Path(urllib.parse.urlsplit(info_direct_url).path).stem or host,
                    uploader=info.get("uploader") or info.get("channel") or host,
                    thumbnail=info.get("thumbnail") or info_direct_url,
                    ext=info_ext,
                    is_direct_file=True,
                    is_image=True,
                    content_length=info.get("filesize") or info.get("filesize_approx"),
                    referer=info.get("webpage_url") or normalized,
                )
            if info_ext and f".{info_ext}" in _DIRECT_FILE_EXTENSIONS and not has_media_codecs:
                host = urllib.parse.urlsplit(normalized).hostname or "Web"
                return _build_universal_info_dict(
                    source_url=normalized,
                    target_url=info_direct_url,
                    title=info.get("title") or Path(urllib.parse.urlsplit(info_direct_url).path).stem or host,
                    uploader=info.get("uploader") or info.get("channel") or host,
                    thumbnail=info.get("thumbnail") or "",
                    ext=info_ext,
                    is_direct_file=True,
                    is_image=False,
                    content_length=info.get("filesize") or info.get("filesize_approx"),
                    referer=info.get("webpage_url") or normalized,
                )

        duration = info.get("duration")
        media_id = info.get("id") or ""
        thumbnail = info.get("thumbnail") or (
            f"https://i.ytimg.com/vi/{media_id}/hqdefault.jpg"
            if (media_id and _is_youtube_url(normalized))
            else ""
        )
        return {
            "is_playlist": False,
            "title": info.get("title") or "وسائط بدون عنوان",
            "uploader": info.get("uploader") or info.get("channel") or "غير معروف",
            "duration": format_duration(duration),
            "thumbnail": thumbnail,
            "extractor": info.get("extractor_key") or info.get("extractor") or "منصة وسائط",
            "is_live": bool(info.get("is_live")),
            "live_status": info.get("live_status") or "",
            "video_options": video_options,
            "audio_options": audio_options,
            "cleaned_url": normalized,
        }

    def download(
        self,
        url: str,
        option: dict[str, Any],
        save_dir: str,
        progress_callback: ProgressCallback | None = None,
        status_callback: StatusCallback | None = None,
        browser_cookies: str = "none",
        item_complete_callback: Any = None,
    ) -> dict[str, Any]:
        normalized = clean_url(url, keep_mix_playlist=bool(option.get("is_playlist")))
        if not _is_web_url(normalized):
            raise ValueError("الرابط غير صالح.")
        if not os.path.isdir(save_dir):
            os.makedirs(save_dir, exist_ok=True)

        if not self._download_lock.acquire(blocking=False):
            raise RuntimeError("يوجد تنزيل آخر قيد التنفيذ. انتظر اكتماله أو ألغِه أولًا.")

        self._cancel_event.clear()
        try:
            return self._download_locked(
                normalized,
                option,
                save_dir,
                progress_callback,
                status_callback,
                browser_cookies,
                item_complete_callback,
            )
        finally:
            self._download_lock.release()
            self._cancel_event.clear()

    def _download_locked(
        self,
        url: str,
        option: dict[str, Any],
        save_dir: str,
        progress_callback: ProgressCallback | None,
        status_callback: StatusCallback | None,
        browser_cookies: str,
        item_complete_callback: Any = None,
    ) -> dict[str, Any]:
        is_audio = option.get("type") == "audio"
        is_playlist = bool(option.get("is_playlist"))
        format_id = option.get("format_id") or ("bestaudio[ext=m4a]/bestaudio/best" if is_audio else _video_selector(None))
        output_ext = str(option.get("ext") or ("mp3" if is_audio else "mp4")).lower()
        quality_tag = _safe_quality_tag(option)
        run_token = f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')[:-3]}-{uuid.uuid4().hex[:6]}"

        selected_indices: list[int] = []
        for value in option.get("playlist_items") or []:
            try:
                index = int(value)
                if 0 < index <= 100000 and index not in selected_indices:
                    selected_indices.append(index)
            except (TypeError, ValueError):
                continue
        selected_indices.sort()

        rel_tmpl = _sanitize_filename_template(
            option.get("filename_template"),
            is_playlist=is_playlist,
            quality_tag=quality_tag,
            run_token=run_token,
        )
        if is_playlist:
            target_save_dir = option.get("playlist_dir")
            if not target_save_dir:
                raw_pl = str(option.get("playlist_title") or option.get("media_title") or "").strip()
                raw_pl = re.split(
                    r'(?:التالي\s*:|Next\s*:|Up\s+next\s*:|الميكسات\s+عبارة\s+عن|Mixes\s+are\s+playlists)',
                    raw_pl,
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0].strip()
                raw_pl = re.sub(r'\b\d+\s*/\s*(?:NaN|\d+)\b', '', raw_pl, flags=re.IGNORECASE).strip()
                clean_pl = re.sub(r'[<>:"/\\|?*\n\r\t]', '', raw_pl).strip().strip('.')
                clean_pl = re.sub(r'\s+', ' ', clean_pl).strip()
                if len(clean_pl) > 42:
                    cut = clean_pl[:42].strip()
                    last_sp = cut.rfind(' ')
                    if last_sp > 23:
                        cut = cut[:last_sp].strip()
                    clean_pl = cut.rstrip('-|–—•:،,([. ').strip()
                if not clean_pl or clean_pl.lower() in ("none", "playlist", "قائمة تشغيل", "فيديو", "صوت"):
                    clean_pl = "قائمة تشغيل"
                target_save_dir = os.path.join(save_dir, clean_pl)
            try:
                os.makedirs(target_save_dir, exist_ok=True)
            except OSError:
                target_save_dir = save_dir
        else:
            target_save_dir = save_dir
        template = os.path.join(target_save_dir, rel_tmpl)

        captured_files: list[str] = []
        captured_lock = threading.Lock()
        requested_count = len(selected_indices) if selected_indices else int(option.get("playlist_count") or 0)

        # Pre-scan existing files in save_dir and its subdirectories to prevent duplicate downloads
        allow_duplicate = bool(option.get("allow_duplicate"))
        target_exts = AUDIO_EXTENSIONS if is_audio else VIDEO_EXTENSIONS
        target_type_label = "صوت (Audio)" if is_audio else "فيديو (Video)"
        existing_disk_items: dict[str, str] = {}
        existing_disk_titles: dict[str, str] = {}
        if not allow_duplicate and os.path.isdir(save_dir):
            try:
                scan_targets = [save_dir]
                if is_playlist and target_save_dir != save_dir and os.path.isdir(target_save_dir):
                    scan_targets.append(target_save_dir)
                _skip_dup_dirs = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', 'build', 'dist', 'android', 'site-packages', 'temp', 'tmp'}
                with os.scandir(save_dir) as top_it:
                    for entry in top_it:
                        if entry.is_dir() and not entry.name.startswith(('.', '_', '$')) and entry.name.lower() not in _skip_dup_dirs:
                            scan_targets.append(entry.path)
                for s_dir in scan_targets:
                    try:
                        with os.scandir(s_dir) as it:
                            for entry in it:
                                if entry.is_file():
                                    fname = entry.name
                                    ext = os.path.splitext(fname)[1].lower()
                                    if ext in target_exts:
                                        full_p = entry.path
                                        try:
                                            if entry.stat().st_size > 1024:
                                                m = re.search(r'\[([a-zA-Z0-9_-]{11})\]', fname)
                                                if m:
                                                    existing_disk_items[m.group(1)] = full_p
                                                clean_stem = re.sub(r'^\d+\s*-\s*', '', os.path.splitext(fname)[0])
                                                clean_stem = re.sub(r'\[.*?\]', '', clean_stem).strip().lower()
                                                clean_key = "".join(c for c in clean_stem if c.isalnum())
                                                if clean_key:
                                                    existing_disk_titles[clean_key] = full_p
                                        except OSError:
                                            pass
                    except OSError:
                        pass
            except Exception as e:
                _log.debug(f"Failed scanning existing disk items: {e}")

        newly_downloaded_files: list[str] = []
        skipped_duplicate_files: list[str] = []
        skipped_lock = threading.Lock()
        newly_lock = threading.Lock()

        cur_pl_pos = [1]
        cur_pl_total = [requested_count if requested_count > 0 else int(option.get("playlist_count") or (50 if is_playlist else 1))]
        seen_track_ids: list[str] = []
        notified_item_keys: set[str] = set()
        track_lock = threading.Lock()

        def _resolve_track_pos(info_dict: dict[str, Any]) -> tuple[int, int]:
            if not is_playlist:
                return (1, 1)
            raw_id = info_dict.get("id") or info_dict.get("title") or info_dict.get("webpage_url") or ""
            with track_lock:
                if raw_id and raw_id not in seen_track_ids:
                    seen_track_ids.append(raw_id)
                pos = len(seen_track_ids) if seen_track_ids else 1

                p_idx = info_dict.get("playlist_index")
                if p_idx:
                    try:
                        p_val = int(p_idx)
                        if selected_indices and p_val in selected_indices:
                            pos = selected_indices.index(p_val) + 1
                        elif p_val > 0:
                            pos = max(pos, p_val)
                    except Exception:
                        pass

                raw_tot = (
                    (len(selected_indices) if selected_indices else None)
                    or info_dict.get("n_entries")
                    or info_dict.get("playlist_count")
                    or requested_count
                    or option.get("playlist_count")
                    or 50
                )
                total = max(cur_pl_total[0], pos, int(raw_tot))
                cur_pl_pos[0] = pos
                cur_pl_total[0] = total
                return (pos, total)

        def item_duplicate_filter(info_candidate: dict[str, Any], *, incomplete: bool = False) -> str | None:
            if self._cancel_event.is_set():
                raise _AbortPlaylistNow("Download cancelled by user")
            if allow_duplicate:
                return None
            vid = info_candidate.get("id")
            existing_path = None
            if vid and vid in existing_disk_items:
                existing_path = existing_disk_items[vid]
            elif not vid:
                raw_t = info_candidate.get("title") or ""
                clean_t = "".join(c for c in raw_t.lower() if c.isalnum())
                if clean_t and clean_t in existing_disk_titles:
                    existing_path = existing_disk_titles[clean_t]

            if existing_path:
                it_title = info_candidate.get("title") or vid or "مقطع"
                capture_path(existing_path)
                with skipped_lock:
                    if existing_path not in skipped_duplicate_files:
                        skipped_duplicate_files.append(existing_path)
                msg = f"⚠️ المقطع '{it_title[:35]}' موجود مسبقاً بنفس الصيغة ({target_type_label}) - تم تخطيه"
                if status_callback:
                    status_callback(msg)
                return msg
            return None

        def capture_path(candidate: str | None) -> None:
            if not candidate:
                return
            normalized_path = os.path.normpath(candidate)
            if Path(normalized_path).suffix.lower() not in MEDIA_EXTENSIONS:
                return
            with captured_lock:
                if normalized_path not in captured_files:
                    captured_files.append(normalized_path)

        def capture_new_path(candidate: str | None) -> None:
            if not candidate:
                return
            normalized_path = os.path.normpath(candidate)
            if Path(normalized_path).suffix.lower() not in MEDIA_EXTENSIONS:
                return
            with newly_lock:
                with skipped_lock:
                    is_skipped = normalized_path in skipped_duplicate_files
                if normalized_path not in newly_downloaded_files and not is_skipped:
                    newly_downloaded_files.append(normalized_path)

        def ydl_progress_hook(data: dict[str, Any]) -> None:
            if self._cancel_event.is_set():
                raise _AbortPlaylistNow("Download cancelled by user")

            status = data.get("status")
            info_dict = data.get("info_dict") or {}
            playlist_position, playlist_total = _resolve_track_pos(info_dict)

            raw_fn = str(data.get("filename") or info_dict.get("filepath") or info_dict.get("_filename") or "")
            clean_fn = re.sub(r'(\.part|\.ytdl|\.temp)$', '', raw_fn, flags=re.I)
            clean_ext = Path(clean_fn).suffix.lower()
            is_non_media = clean_ext in {'.srt', '.vtt', '.ass', '.lrc', '.jpg', '.jpeg', '.png', '.webp', '.json', '.description'}
            is_media = (clean_ext in MEDIA_EXTENSIONS) or (not is_non_media)

            if status == "finished":
                if is_media:
                    capture_path(raw_fn)
                    capture_new_path(raw_fn)
                    if status_callback:
                        cur_t = info_dict.get("title") or ""
                        if is_playlist and playlist_total > 0:
                            status_callback(f"🎵 {cur_t} ({playlist_position}/{playlist_total})" if cur_t else f"🎵 مقطع {playlist_position} من {playlist_total}")
                        else:
                            status_callback(f"🎵 {cur_t}" if cur_t else "🎵 جاري المعالجة السريعة...")
                    if item_complete_callback and not postprocessors:
                        try:
                            p_pos = playlist_position if is_playlist else 1
                            item_complete_callback(p_pos, info_dict.get("title") or "", raw_fn)
                        except Exception:
                            pass
                return

            if status != "downloading" or not progress_callback or not is_media:
                return

            downloaded = data.get("downloaded_bytes") or 0
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            item_percent = (float(downloaded) / float(total) * 100) if total else 0
            overall_percent = item_percent
            if is_playlist and playlist_total > 0:
                overall_percent = ((playlist_position - 1) + (item_percent / 100)) / playlist_total * 100

            speed = data.get("speed") or 0
            eta = data.get("eta")
            progress_callback(
                {
                    "status": "downloading",
                    "percent": max(0, min(overall_percent, 99.5)),
                    "item_percent": max(0, min(item_percent, 100)),
                    "downloaded_str": format_bytes(downloaded),
                    "total_str": format_bytes(total),
                    "speed_str": f"{format_bytes(speed)}/ثانية" if speed else "جاري الاتصال...",
                    "eta_str": f"{int(eta)} ثانية" if eta is not None else "",
                    "playlist_index": playlist_position if is_playlist else None,
                    "playlist_count": playlist_total if is_playlist else None,
                    "item_title": info_dict.get("title") or "",
                }
            )

        def postprocessor_hook(data: dict[str, Any]) -> None:
            if self._cancel_event.is_set():
                raise _AbortPlaylistNow("Download cancelled by user")
            pp_status = data.get("status")
            info_dict = data.get("info_dict") or {}
            cur_item_t = info_dict.get("title") or ""
            p_idx, p_tot = _resolve_track_pos(info_dict)

            if pp_status == "started":
                if status_callback:
                    if is_playlist and p_tot > 0:
                        status_callback(f"🎵 {cur_item_t} ({p_idx}/{p_tot})" if cur_item_t else f"🎵 مقطع {p_idx} من {p_tot}")
                    else:
                        status_callback(f"🎵 {cur_item_t}" if cur_item_t else "🎵 جاري المعالجة السريعة...")
                if progress_callback:
                    overall_percent = ((p_idx - 1 + 0.95) / p_tot * 100) if (is_playlist and p_tot > 0) else 95.0
                    progress_callback(
                        {
                            "status": "processing",
                            "percent": max(0.0, min(overall_percent, 99.0)),
                            "item_percent": 95.0,
                            "speed_str": f"مقطع {p_idx} من {p_tot}" if (is_playlist and p_tot > 1) else "⚡ معالجة سريعة",
                            "downloaded_str": "",
                            "total_str": "",
                            "eta_str": "",
                            "playlist_index": p_idx if is_playlist else None,
                            "playlist_count": p_tot if is_playlist else None,
                            "item_title": cur_item_t,
                        }
                    )

            elif pp_status == "finished":
                pp_name = str(data.get("postprocessor") or "")
                captured_fp = info_dict.get("filepath") or info_dict.get("_filename")
                fp_str = str(captured_fp) if captured_fp else ""
                fp_is_media_file = bool(
                    fp_str
                    and Path(fp_str).suffix.lower() in MEDIA_EXTENSIONS
                    and os.path.isfile(fp_str)
                    and os.path.getsize(fp_str) > 0
                )
                if fp_is_media_file:
                    capture_path(fp_str)
                    capture_new_path(fp_str)
                if status_callback:
                    if is_playlist and p_tot > 0:
                        status_callback(f"🎵 {cur_item_t} ({p_idx}/{p_tot})" if cur_item_t else f"🎵 مقطع {p_idx} من {p_tot}")
                    else:
                        status_callback(f"🎵 {cur_item_t}" if cur_item_t else "🎵 اكتمل التجهيز")
                # Never fire completion or poison notified_item_keys on pre-download/auxiliary
                # postprocessors (like SponsorBlock) or before the actual media file exists on disk.
                is_pre_or_aux_pp = pp_name in {
                    "SponsorBlock",
                    "FFmpegThumbnailsConvertor",
                    "FFmpegSubtitlesConvertor",
                }
                if item_complete_callback and not is_pre_or_aux_pp and fp_is_media_file:
                    real_pl_idx = info_dict.get("playlist_index") or p_idx
                    norm_fp_key = os.path.normcase(os.path.normpath(fp_str))
                    dedup_key = f"{info_dict.get('id') or real_pl_idx}|{norm_fp_key}"
                    with track_lock:
                        should_notify = dedup_key not in notified_item_keys
                        if should_notify:
                            notified_item_keys.add(dedup_key)
                    if should_notify:
                        try:
                            item_complete_callback(real_pl_idx, cur_item_t, fp_str)
                        except Exception:
                            pass

        ydl_options = _common_ydl_options(option.get("proxy"))
        ydl_options.update(
            {
                "format": format_id,
                "outtmpl": template,
                "match_filter": item_duplicate_filter,
                "progress_hooks": [ydl_progress_hook],
                "postprocessor_hooks": [postprocessor_hook],
                "postprocessor_args": {
                    "FFmpegVideoConvertor": ["-nostdin", "-threads", "0"],
                    "FFmpegExtractAudio": ["-nostdin", "-threads", "0", "-vn", "-sn", "-dn", "-compression_level", "7"],
                },
                "quiet": True,
                "no_warnings": True,
                "ffmpeg_location": self.ffmpeg_path,
                "noplaylist": not is_playlist,
                "ignoreerrors": is_playlist,
                "overwrites": False,
                "continuedl": True,
            }
        )
        if selected_indices:
            ydl_options["playlist_items"] = ",".join(str(index) for index in selected_indices)
        elif is_playlist:
            p_end = int(option.get("playlist_count") or 0)
            if p_end <= 0 and "list=rd" in url.lower():
                p_end = 50
            if p_end > 0:
                ydl_options["playlistend"] = p_end

        if option.get("download_subtitles"):
            ydl_options["writesubtitles"] = True
            ydl_options["writeautomaticsub"] = True
            sub_langs_raw = str(option.get("subtitle_langs") or "ar,en").strip()
            sub_langs = [s.strip() for s in sub_langs_raw.split(",") if s.strip()] or ["ar", "en"]
            # Use exact deduplicated language codes (never greedy `ar.*`/`en.*` wildcards) so
            # YouTube doesn't download duplicate `.ar-orig.srt` + `.ar.srt` + `.en-US.srt` files
            # or slam `/api/timedtext` into an immediate HTTP 429 rate-limit.
            clean_langs: list[str] = []
            seen_langs: set[str] = set()
            for lg in sub_langs:
                lg_norm = lg.lower()
                if lg_norm not in seen_langs:
                    seen_langs.add(lg_norm)
                    clean_langs.append(lg)
            ydl_options["subtitleslangs"] = clean_langs
            ydl_options["subtitlesformat"] = "srt/best"
            ydl_options["sleep_interval_subtitles"] = 1
            if is_playlist:
                ydl_options["ignoreerrors"] = True

        rate_limit = option.get("ratelimit")
        if rate_limit and isinstance(rate_limit, (int, float)) and rate_limit > 0:
            ydl_options["ratelimit"] = int(rate_limit)

        _apply_cookies(ydl_options, browser_cookies)

        turbo_active = option.get("turbo", True)
        try:
            cf_override = int(option.get("concurrent_fragments") or 0)
        except (TypeError, ValueError):
            cf_override = 0
        ydl_options["concurrent_fragment_downloads"] = max(1, min(32, cf_override or (24 if turbo_active else 12)))

        if option.get("use_aria2") and shutil.which("aria2c"):
            ydl_options["external_downloader"] = "aria2c"
            ydl_options["external_downloader_args"] = {"aria2c": ["-x", "8", "-s", "8", "-k", "1M"]}

        po_token = str(option.get("po_token") or "").strip()
        yt_client = str(option.get("yt_player_client") or "").strip()
        if po_token or yt_client:
            yt_args = ydl_options.setdefault("extractor_args", {}).setdefault("youtube", {})
            if po_token:
                yt_args["po_token"] = [po_token]
            if yt_client:
                yt_args["player_client"] = [c.strip() for c in yt_client.split(",") if c.strip()]

        if option.get("force_keyframes_at_cuts"):
            ydl_options["force_keyframes_at_cuts"] = True

        filter_fn = item_duplicate_filter
        if not option.get("allow_live", True):
            def combined_filter(info_candidate: dict[str, Any], *, incomplete: bool = False) -> str | None:
                if info_candidate.get("is_live"):
                    return "🔴 هذا المحتوى بث مباشر والتنزيل المباشر موقوف من الإعدادات"
                return item_duplicate_filter(info_candidate, incomplete=incomplete)

            filter_fn = combined_filter
        else:
            ydl_options["live_from_start"] = True
        ydl_options["match_filter"] = filter_fn

        postprocessors: list[dict[str, Any]] = []
        if option.get("sponsorblock"):
            sb_cats = _parse_sponsorblock_categories(option.get("sponsorblock_categories"))
            postprocessors.append({"key": "SponsorBlock", "categories": sb_cats, "when": "after_filter"})
            if str(option.get("sponsorblock_mode") or "remove").lower() != "mark":
                postprocessors.append(
                    {
                        "key": "ModifyChapters",
                        "remove_sponsor_segments": set(sb_cats),
                        "force_keyframes": bool(option.get("force_keyframes_at_cuts", False)),
                    }
                )

        if is_audio:
            codec = output_ext if output_ext in {"mp3", "m4a", "flac", "wav", "opus"} else "mp3"
            extract_audio: dict[str, Any] = {
                "key": "FFmpegExtractAudio",
                "preferredcodec": codec,
            }
            if codec == "mp3":
                default_mp3_q = "192" if is_playlist else "320"
                extract_audio["preferredquality"] = str(option.get("quality") or default_mp3_q)
            postprocessors.append(extract_audio)
            if option.get("embed_metadata", True) and not is_playlist:
                postprocessors.append(
                    {
                        "key": "FFmpegMetadata",
                        "add_metadata": True,
                        "add_chapters": bool(option.get("embed_chapters", True)),
                    }
                )
        else:
            ydl_options["merge_output_format"] = "mp4"
            if option.get("download_subtitles") and option.get("embed_subtitles"):
                postprocessors.append({"key": "FFmpegEmbedSubtitle"})
            if option.get("embed_metadata", True):
                postprocessors.append(
                    {
                        "key": "FFmpegMetadata",
                        "add_metadata": True,
                        "add_chapters": bool(option.get("embed_chapters", True)),
                    }
                )

        if option.get("embed_thumbnail"):
            thumb_codec = output_ext if is_audio else "mp4"
            if thumb_codec in {"mp3", "m4a", "mp4", "mkv", "opus", "flac", "mka", "mov"}:
                ydl_options["writethumbnail"] = True
                postprocessors.append({"key": "EmbedThumbnail"})

        if option.get("split_chapters"):
            postprocessors.append({"key": "FFmpegSplitChapters", "force_keyframes": bool(option.get("force_keyframes_at_cuts", False))})
            ydl_options["outtmpl"] = {
                "default": template,
                "chapter": os.path.join(target_save_dir, "%(title).100B - %(section_number)03d %(section_title).80B.%(ext)s"),
            }

        ydl_options["postprocessors"] = postprocessors
        _apply_safe_custom_ytdlp_args(ydl_options, option.get("custom_args"))

        cancel_evt = self._cancel_event

        class _YDLDownloadLogger:
            def __init__(self):
                self.errors: list[str] = []
                self.warnings: list[str] = []

            def debug(self, msg):
                if cancel_evt.is_set():
                    raise _AbortPlaylistNow("Download cancelled by user")

            def info(self, msg):
                if cancel_evt.is_set():
                    raise _AbortPlaylistNow("Download cancelled by user")

            def warning(self, msg):
                self.warnings.append(str(msg))
                if cancel_evt.is_set():
                    raise _AbortPlaylistNow("Download cancelled by user")

            def error(self, msg):
                self.errors.append(str(msg))
                if cancel_evt.is_set():
                    raise _AbortPlaylistNow("Download cancelled by user")

        ydl_logger = _YDLDownloadLogger()
        ydl_options["logger"] = ydl_logger

        used_cookies = bool(ydl_options.get("cookiefile") or ydl_options.get("cookiesfrombrowser"))
        cookie_session_file = ydl_options.get("cookiefile")
        run_started_at = time.time()

        def _cleanup_partial_files(include_failed_artifacts: bool = False) -> None:
            orphan_exts = (".srt", ".vtt", ".ass", ".ssa", ".lrc", ".webp", ".jpg", ".jpeg", ".png", ".info.json")
            try:
                if not os.path.isdir(target_save_dir):
                    return
                for fname in os.listdir(target_save_dir):
                    low = fname.lower()
                    is_partial = low.endswith((".part", ".ytdl")) or ".temp." in low
                    is_failed_sidecar = include_failed_artifacts and bool(run_token) and (run_token in fname) and low.endswith(orphan_exts)
                    if not (is_partial or is_failed_sidecar):
                        continue
                    fp = os.path.join(target_save_dir, fname)
                    try:
                        matches_run = (not run_token) or (run_token in fname) or (is_playlist and os.path.getmtime(fp) >= run_started_at - 2.0)
                        if matches_run and os.path.isfile(fp):
                            os.remove(fp)
                    except Exception:
                        pass
            except Exception:
                pass

        def _strip_subtitle_options(opts: dict[str, Any]) -> dict[str, Any]:
            cleaned = dict(opts)
            cleaned["writesubtitles"] = False
            cleaned["writeautomaticsub"] = False
            cleaned.pop("subtitleslangs", None)
            cleaned.pop("subtitlesformat", None)
            cleaned.pop("sleep_interval_subtitles", None)
            if isinstance(cleaned.get("postprocessors"), list):
                cleaned["postprocessors"] = [
                    pp for pp in cleaned["postprocessors"]
                    if not (isinstance(pp, dict) and pp.get("key") == "FFmpegEmbedSubtitle")
                ]
            return cleaned

        def _is_subtitle_failure(exc_obj: Exception, extra_errors: list[str] | None = None) -> bool:
            if not ydl_options.get("writesubtitles"):
                return False
            combined = " ".join([str(exc_obj or "")] + list(extra_errors or [])).lower()
            return any(tok in combined for tok in (
                "unable to download video subtitles",
                "timedtext",
                "subtitle",
                "429",
                "too many requests",
            ))

        m_title = option.get("media_title") or option.get("title") or ""
        if status_callback:
            if m_title:
                status_callback(f"🎵 {m_title}")
            else:
                status_callback("⚡ جاري الاتصال وبدء التنزيل السريع...")

        cached_meta = _get_cached_source(url)
        direct_opt_url = str(option.get("direct_url") or "").strip()
        active_url = direct_opt_url or (cached_meta or {}).get("target_url") or url
        if cached_meta or direct_opt_url:
            ydl_options = _browser_ydl_options(
                ydl_options,
                referer=(cached_meta or {}).get("referer") or url,
                cookie_header=(cached_meta or {}).get("cookie_header"),
                user_agent=(cached_meta or {}).get("user_agent"),
            )

        if option.get("type") == "file" or (cached_meta and cached_meta.get("is_direct_file")):
            return self._download_direct_http(
                active_url,
                save_dir=target_save_dir,
                title=m_title or (cached_meta or {}).get("title") or "SDN_File",
                ext=output_ext,
                headers=ydl_options.get("http_headers") or _BROWSER_HEADERS,
                proxy=option.get("proxy"),
                is_audio=is_audio,
                is_direct_file=True,
                quality_tag=quality_tag,
                progress_callback=progress_callback,
                status_callback=status_callback,
            )

        # Fast Parallel Playlist Accelerator: enumerate & download items concurrently
        # Also resolves explicit browser DOM items (for personalized RDMM Mixes / private
        # playlists) and Innertube Mix fallback whenever yt-dlp cannot view the list.
        parallel_used = False
        info: Any = None
        is_real_ytdlp = getattr(yt_dlp.YoutubeDL, "__module__", "").startswith("yt_dlp")

        def _extract_yt_vid(raw_u: str) -> str:
            try:
                pu = urllib.parse.urlsplit(raw_u)
                q = urllib.parse.parse_qs(pu.query)
                vid_q = (q.get("v") or [""])[0].strip()
                if vid_q:
                    return vid_q
                if (pu.hostname or "").lower().endswith("youtu.be"):
                    return pu.path.strip("/").split("/", 1)[0]
                if "/shorts/" in pu.path:
                    return pu.path.split("/shorts/", 1)[1].split("/", 1)[0]
            except Exception:
                pass
            return ""

        explicit_flat_entries: list[tuple[int, str, str, str]] = []
        raw_explicit_details = option.get("playlist_item_details")
        if is_playlist and isinstance(raw_explicit_details, list) and raw_explicit_details:
            selected_set = set(selected_indices) if selected_indices else None
            seen_exp_urls: set[str] = set()
            for pos_i, det in enumerate(raw_explicit_details, 1):
                if not isinstance(det, dict):
                    continue
                det_url = str(det.get("url") or det.get("webpage_url") or "").strip()
                det_id = str(det.get("id") or "").strip() or _extract_yt_vid(det_url)
                if not det_url and det_id:
                    det_url = f"https://www.youtube.com/watch?v={det_id}"
                if not det_url.startswith(("http://", "https://")):
                    continue
                try:
                    det_idx = int(det.get("index") or pos_i)
                except (TypeError, ValueError):
                    det_idx = pos_i
                if selected_set is not None and det_idx not in selected_set:
                    continue
                if det_url in seen_exp_urls:
                    continue
                seen_exp_urls.add(det_url)
                det_title = str(det.get("title") or "").strip()
                explicit_flat_entries.append((det_idx, det_url, det_id, det_title))

        parsed_active = urllib.parse.urlsplit(active_url)
        active_qs = urllib.parse.parse_qs(parsed_active.query)
        active_list_id = (active_qs.get("list") or [""])[0].strip()
        active_vid = (active_qs.get("v") or [""])[0].strip() or extract_video_id_from_mix(active_list_id) or ""
        is_personalized_mix = active_list_id.upper().startswith(("RDMM", "RDAMVM", "RDEM", "RDQM", "RDCM"))

        can_run_item_loop = (
            is_playlist
            and not option.get("disable_parallel_playlist")
            and (
                (turbo_active and (is_real_ytdlp or option.get("_force_parallel_for_test")))
                or bool(explicit_flat_entries)
                or (is_personalized_mix and is_real_ytdlp)
            )
        )
        if can_run_item_loop:
            try:
                p_workers = int(option.get("parallel_playlist_workers") or (4 if turbo_active else 1))
            except (TypeError, ValueError):
                p_workers = 4 if turbo_active else 1
            p_workers = max(1, min(6, p_workers))

            flat_entries: list[tuple[int, str, str, str]] = list(explicit_flat_entries)

            if not flat_entries:
                flat_opts = _common_ydl_options(option.get("proxy"))
                flat_opts.update({
                    "extract_flat": "in_playlist",
                    "skip_download": True,
                    "ignoreerrors": True,
                    "noplaylist": False,
                    "quiet": True,
                    "no_warnings": True,
                    "logger": ydl_logger,
                })
                if ydl_options.get("playlist_items"):
                    flat_opts["playlist_items"] = ydl_options["playlist_items"]
                elif ydl_options.get("playlistend"):
                    flat_opts["playlistend"] = ydl_options["playlistend"]
                if ydl_options.get("cookiefile"):
                    flat_opts["cookiefile"] = ydl_options["cookiefile"]
                elif ydl_options.get("cookiesfrombrowser"):
                    flat_opts["cookiesfrombrowser"] = ydl_options["cookiesfrombrowser"]
                if ydl_options.get("http_headers"):
                    flat_opts["http_headers"] = dict(ydl_options["http_headers"])

                try:
                    with yt_dlp.YoutubeDL(flat_opts) as ydl_flat:
                        flat_info = ydl_flat.extract_info(active_url, download=False)
                    raw_entries = list((flat_info or {}).get("entries") or []) if isinstance(flat_info, dict) else []
                    for idx_pos, ent in enumerate(raw_entries):
                        if self._cancel_event.is_set():
                            raise DownloadCancelled("Download cancelled by user")
                        if not isinstance(ent, dict):
                            continue
                        ent_id = str(ent.get("id") or "").strip()
                        ent_title = str(ent.get("title") or "").strip()
                        raw_u = str(ent.get("webpage_url") or ent.get("url") or "").strip()
                        if raw_u.startswith(("http://", "https://")):
                            ent_url = raw_u
                        elif ent_id and _is_youtube_url(active_url):
                            ent_url = f"https://www.youtube.com/watch?v={ent_id}"
                        else:
                            continue
                        if selected_indices and len(selected_indices) == len(raw_entries):
                            orig_idx = selected_indices[idx_pos]
                        else:
                            try:
                                orig_idx = int(ent.get("playlist_index") or (idx_pos + 1))
                            except (TypeError, ValueError):
                                orig_idx = idx_pos + 1
                        flat_entries.append((orig_idx, ent_url, ent_id, ent_title))
                except DownloadCancelled:
                    _cleanup_partial_files()
                    raise
                except Exception as _flat_ex:
                    _log.debug(f"Parallel playlist flat-extract fallback to sequential: {_flat_ex}")
                    flat_entries = []

                # If yt-dlp returned < 2 entries for a YouTube Mix/Radio (e.g. RDMM My Mix),
                # resolve the full Mix via Innertube before falling back to single-video download!
                if len(flat_entries) < 2 and active_list_id and _is_youtube_url(active_url):
                    try:
                        mix_items = extract_youtube_mix(active_vid, active_list_id, proxy=option.get("proxy"))
                        if mix_items and len(mix_items) >= 2:
                            limit_n = int(ydl_options.get("playlistend") or 0)
                            if limit_n > 0:
                                mix_items = mix_items[:limit_n]
                            sel_set = set(selected_indices) if selected_indices else None
                            resolved_mix: list[tuple[int, str, str, str]] = []
                            for m_pos, m_item in enumerate(mix_items, 1):
                                m_idx = int(m_item.get("index") or m_pos)
                                if sel_set is not None and m_idx not in sel_set:
                                    continue
                                m_url = str(m_item.get("url") or "").strip()
                                m_id = _extract_yt_vid(m_url)
                                m_title = str(m_item.get("title") or "").strip()
                                if m_url:
                                    resolved_mix.append((m_idx, m_url, m_id, m_title))
                            if resolved_mix:
                                _log.info(f"Resolved {len(resolved_mix)} YouTube Mix items via Innertube fallback for list={active_list_id}")
                                flat_entries = resolved_mix
                    except Exception as _mix_ex:
                        _log.debug(f"Innertube Mix fallback note: {_mix_ex}")

            if len(flat_entries) >= 2 or (bool(explicit_flat_entries) and len(flat_entries) >= 1):
                parallel_used = True
                total_pl_items = len(flat_entries)
                cur_pl_total[0] = total_pl_items
                done_items = [0]
                worker_speeds: dict[int, float] = {}
                worker_pcts: dict[int, float] = {}
                worker_titles: dict[int, str] = {}
                last_emit_ts = [0.0]
                par_lock = threading.Lock()
                collected_entries_map: dict[int, dict[str, Any]] = {}

                def _emit_parallel_progress(force: bool = False, cur_title_hint: str = "") -> None:
                    if not progress_callback:
                        return
                    now = time.monotonic()
                    with par_lock:
                        if not force and (now - last_emit_ts[0]) < 0.18:
                            return
                        last_emit_ts[0] = now
                        done_c = done_items[0]
                        active_frac = sum(worker_pcts.values()) / 100.0
                        overall_pct = max(0.0, min(99.5 if done_c < total_pl_items else 100.0, ((done_c + active_frac) / max(1, total_pl_items)) * 100.0))
                        total_spd = sum(worker_speeds.values())
                        active_n = max(1, len(worker_pcts))
                        disp_title = cur_title_hint or next(iter(worker_titles.values()), "")
                        cur_idx_disp = min(total_pl_items, done_c + 1)
                    spd_txt = f"⚡ {format_bytes(total_spd)}/ثانية • ×{min(p_workers, active_n)}" if total_spd > 0 else f"⚡ متوازي ×{min(p_workers, active_n)}"
                    progress_callback({
                        "status": "downloading",
                        "percent": overall_pct,
                        "item_percent": overall_pct,
                        "downloaded_str": f"{done_c}/{total_pl_items}",
                        "total_str": f"{total_pl_items} مقطع",
                        "speed_str": spd_txt,
                        "eta_str": "",
                        "playlist_index": cur_idx_disp,
                        "playlist_count": total_pl_items,
                        "item_title": disp_title,
                    })

                pending_entries: list[tuple[int, str, str, str]] = []
                for orig_idx, ent_url, ent_id, ent_title in flat_entries:
                    collected_entries_map[orig_idx] = {"id": ent_id, "title": ent_title, "webpage_url": ent_url}
                    existing_path = None
                    if not allow_duplicate:
                        if ent_id and ent_id in existing_disk_items:
                            existing_path = existing_disk_items[ent_id]
                        elif ent_title:
                            clean_k = "".join(c for c in ent_title.lower() if c.isalnum())
                            if clean_k and clean_k in existing_disk_titles:
                                existing_path = existing_disk_titles[clean_k]
                    if existing_path:
                        capture_path(existing_path)
                        with skipped_lock:
                            if existing_path not in skipped_duplicate_files:
                                skipped_duplicate_files.append(existing_path)
                        with par_lock:
                            done_items[0] += 1
                        if item_complete_callback:
                            try:
                                item_complete_callback(orig_idx, ent_title, existing_path)
                            except Exception:
                                pass
                    else:
                        pending_entries.append((orig_idx, ent_url, ent_id, ent_title))

                _emit_parallel_progress(force=True, cur_title_hint=(pending_entries[0][3] if pending_entries else ""))

                def _download_single_playlist_entry(task: tuple[int, str, str, str]) -> tuple[int, list[str]]:
                    orig_idx, ent_url, ent_id, ent_title = task
                    if self._cancel_event.is_set():
                        raise _AbortPlaylistNow("Download cancelled by user")

                    item_files: list[str] = []
                    item_opts = dict(ydl_options)
                    item_opts["noplaylist"] = True
                    item_opts["ignoreerrors"] = False
                    item_opts.pop("playlist_items", None)
                    item_opts.pop("playlistend", None)
                    item_opts.pop("match_filter", None)
                    item_opts["concurrent_fragment_downloads"] = max(4, min(10, 24 // p_workers))

                    if isinstance(item_opts.get("outtmpl"), dict):
                        item_opts["outtmpl"] = {
                            k: re.sub(r"%\(playlist_index[^)]*\)[0-9.#+\-]*[sd]", f"{orig_idx:03d}", str(v))
                            for k, v in item_opts["outtmpl"].items()
                        }
                    else:
                        item_opts["outtmpl"] = re.sub(
                            r"%\(playlist_index[^)]*\)[0-9.#+\-]*[sd]",
                            f"{orig_idx:03d}",
                            str(item_opts.get("outtmpl") or template),
                        )

                    with par_lock:
                        worker_pcts[orig_idx] = 0.0
                        worker_speeds[orig_idx] = 0.0
                        worker_titles[orig_idx] = ent_title

                    def _w_prog(data: dict[str, Any]) -> None:
                        if self._cancel_event.is_set():
                            raise _AbortPlaylistNow("Download cancelled by user")
                        st = data.get("status")
                        idict = data.get("info_dict") or {}
                        cur_t = str(idict.get("title") or ent_title or "")
                        if st == "downloading":
                            dl_b = data.get("downloaded_bytes") or 0
                            tot_b = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                            pct_i = (float(dl_b) / float(tot_b) * 90.0) if tot_b else 15.0
                            spd_i = float(data.get("speed") or 0.0)
                            with par_lock:
                                worker_pcts[orig_idx] = min(90.0, max(0.0, pct_i))
                                worker_speeds[orig_idx] = spd_i
                                if cur_t:
                                    worker_titles[orig_idx] = cur_t
                            _emit_parallel_progress(force=False, cur_title_hint=cur_t)
                        elif st == "finished":
                            fn = str(data.get("filename") or idict.get("filepath") or idict.get("_filename") or "")
                            if fn:
                                item_files.append(fn)
                                capture_path(fn)
                                capture_new_path(fn)
                            with par_lock:
                                worker_pcts[orig_idx] = 94.0
                                worker_speeds[orig_idx] = 0.0
                            _emit_parallel_progress(force=False, cur_title_hint=cur_t)

                    def _w_pp(data: dict[str, Any]) -> None:
                        if self._cancel_event.is_set():
                            raise _AbortPlaylistNow("Download cancelled by user")
                        if data.get("status") == "finished":
                            idict = data.get("info_dict") or {}
                            fp = idict.get("filepath") or idict.get("_filename")
                            if fp:
                                item_files.append(str(fp))
                                capture_path(str(fp))
                                capture_new_path(str(fp))

                    item_opts["progress_hooks"] = [_w_prog]
                    item_opts["postprocessor_hooks"] = [_w_pp]

                    def _run_item(opts_to_use: dict[str, Any]) -> Any:
                        with yt_dlp.YoutubeDL(opts_to_use) as ydl_item:
                            return ydl_item.extract_info(ent_url, download=True)

                    item_info = None
                    try:
                        item_info = _run_item(item_opts)
                    except (DownloadCancelled, _AbortPlaylistNow):
                        raise
                    except Exception as item_exc:
                        if self._cancel_event.is_set():
                            raise _AbortPlaylistNow("Download cancelled by user") from item_exc
                        item_recovered = False
                        if _is_subtitle_failure(item_exc):
                            try:
                                item_info = _run_item(_strip_subtitle_options(item_opts))
                                item_recovered = True
                            except (DownloadCancelled, _AbortPlaylistNow):
                                raise
                            except Exception as e_sub:
                                _log.debug(f"Parallel playlist item #{orig_idx} subtitle fallback failed: {e_sub}")
                        if not item_recovered and used_cookies:
                            try:
                                clean_item_opts = dict(item_opts)
                                clean_item_opts.pop("cookiefile", None)
                                clean_item_opts.pop("cookiesfrombrowser", None)
                                item_info = _run_item(clean_item_opts)
                                item_recovered = True
                            except (DownloadCancelled, _AbortPlaylistNow):
                                raise
                            except Exception as e2:
                                _log.debug(f"Parallel playlist item #{orig_idx} failed: {e2}")
                        if not item_recovered:
                            _log.debug(f"Parallel playlist item #{orig_idx} failed: {item_exc}")
                    finally:
                        resolved_t = (item_info.get("title") if isinstance(item_info, dict) else None) or ent_title
                        if isinstance(item_info, dict):
                            collected_entries_map[orig_idx] = item_info
                            for cand_p in (
                                item_info.get("filepath"),
                                item_info.get("_filename"),
                                *((req.get("filepath") for req in (item_info.get("requested_downloads") or []) if isinstance(req, dict))),
                            ):
                                if cand_p:
                                    item_files.append(str(cand_p))
                                    capture_path(str(cand_p))
                                    capture_new_path(str(cand_p))
                        with par_lock:
                            worker_pcts.pop(orig_idx, None)
                            worker_speeds.pop(orig_idx, None)
                            worker_titles.pop(orig_idx, None)
                            done_items[0] += 1
                        if item_complete_callback and not self._cancel_event.is_set():
                            valid_fps = [
                                fp for fp in item_files
                                if fp and Path(fp).suffix.lower() in MEDIA_EXTENSIONS and os.path.isfile(fp) and os.path.getsize(fp) > 0
                            ]
                            last_fp = valid_fps[-1] if valid_fps else None
                            if last_fp:
                                norm_fp_key = os.path.normcase(os.path.normpath(last_fp))
                                dedup_k = f"{ent_id or orig_idx}|{norm_fp_key}"
                                with track_lock:
                                    should_cb = dedup_k not in notified_item_keys
                                    if should_cb:
                                        notified_item_keys.add(dedup_k)
                                if should_cb:
                                    try:
                                        item_complete_callback(orig_idx, resolved_t, last_fp)
                                    except Exception:
                                        pass
                        _emit_parallel_progress(force=True, cur_title_hint=resolved_t)
                    return (orig_idx, item_files)

                if pending_entries:
                    executor = ThreadPoolExecutor(max_workers=p_workers, thread_name_prefix="SDN-PL")
                    ordered_results: dict[int, list[str]] = {}
                    try:
                        fut_map = {executor.submit(_download_single_playlist_entry, t): t[0] for t in pending_entries}
                        for fut in as_completed(fut_map):
                            if self._cancel_event.is_set():
                                raise _AbortPlaylistNow("Download cancelled by user")
                            orig_i, f_list = fut.result()
                            ordered_results[orig_i] = f_list
                    except (DownloadCancelled, _AbortPlaylistNow) as _abort:
                        self._cancel_event.set()
                        _terminate_child_ffmpeg_processes()
                        executor.shutdown(wait=False, cancel_futures=True)
                        _cleanup_partial_files()
                        raise DownloadCancelled("Download cancelled by user") from _abort
                    finally:
                        executor.shutdown(wait=False, cancel_futures=self._cancel_event.is_set())

                    # Keep captured_files in deterministic playlist order
                    with captured_lock:
                        ordered_all: list[str] = []
                        for o_idx, _, _, _ in flat_entries:
                            for fp in ordered_results.get(o_idx, []):
                                norm_fp = os.path.normpath(fp)
                                if Path(norm_fp).suffix.lower() in MEDIA_EXTENSIONS and norm_fp not in ordered_all:
                                    ordered_all.append(norm_fp)
                        for fp in captured_files:
                            if fp not in ordered_all:
                                ordered_all.append(fp)
                        captured_files[:] = ordered_all

                info = {
                    "_type": "playlist",
                    "entries": [collected_entries_map[o_idx] for o_idx, _, _, _ in flat_entries if o_idx in collected_entries_map],
                }

        if not parallel_used:
            try:
                with yt_dlp.YoutubeDL(ydl_options) as ydl:
                    info = ydl.extract_info(active_url, download=True)
            except (DownloadCancelled, _AbortPlaylistNow) as _abort:
                _cleanup_partial_files(include_failed_artifacts=True)
                raise DownloadCancelled("Download cancelled by user") from _abort
            except Exception as exc:
                if self._cancel_event.is_set():
                    _cleanup_partial_files(include_failed_artifacts=True)
                    raise DownloadCancelled("Download cancelled by user") from exc

                # Fail fast on ISP DNS/TLS blocks (never waste 60-80s retrying blocked hosts)
                if _is_isp_network_block(exc, has_proxy=bool(option.get("proxy"))):
                    _cleanup_partial_files(include_failed_artifacts=True)
                    raise RuntimeError(clean_error_message(exc, url=url)) from exc

                # If YouTube/platform rate-limited subtitles (HTTP 429 on timedtext), automatically
                # complete the video download cleanly without subtitles instead of aborting the video.
                download_recovered = False
                if _is_subtitle_failure(exc, ydl_logger.errors):
                    _cleanup_partial_files(include_failed_artifacts=True)
                    if status_callback:
                        status_callback("⚠️ المنصة قيّدت تحميل الترجمة مؤقتاً (429) — جاري إكمال تحميل الفيديو...")
                    try:
                        no_sub_opts = _strip_subtitle_options(ydl_options)
                        with yt_dlp.YoutubeDL(no_sub_opts) as ydl_nosub:
                            info = ydl_nosub.extract_info(active_url, download=True)
                        download_recovered = True
                    except (DownloadCancelled, _AbortPlaylistNow) as _abort:
                        _cleanup_partial_files(include_failed_artifacts=True)
                        raise DownloadCancelled("Download cancelled by user") from _abort
                    except Exception:
                        download_recovered = False

                # If download failed with cookie rejection, automatically retry without cookies
                if not download_recovered and used_cookies and not self._cancel_event.is_set():
                    exc_chain_low = _extract_full_error_chain(exc).lower()
                    is_cookie_block = any(p in exc_chain_low for p in (
                        "the page needs to be reloaded",
                        "page needs to be reloaded",
                        "sign in to confirm",
                        "unplayable",
                        "playability",
                        "dpapi",
                        "cookie database",
                        "forbidden",
                    )) or bool(_HTTP_403_RE.search(exc_chain_low))
                    if is_cookie_block:
                        try:
                            no_cookie_opts = dict(ydl_options)
                            no_cookie_opts.pop("cookiefile", None)
                            no_cookie_opts.pop("cookiesfrombrowser", None)
                            with yt_dlp.YoutubeDL(no_cookie_opts) as ydl_clean:
                                info = ydl_clean.extract_info(active_url, download=True)
                            download_recovered = True
                        except (DownloadCancelled, _AbortPlaylistNow) as _abort:
                            _cleanup_partial_files()
                            raise DownloadCancelled("Download cancelled by user") from _abort
                        except Exception:
                            download_recovered = False

                if self._cancel_event.is_set():
                    _cleanup_partial_files(include_failed_artifacts=True)
                    raise DownloadCancelled("Download cancelled by user") from exc

                # For major platforms (TikTok/Instagram/Facebook/X/etc.), never waste 60s running
                # generic HTML probing or raw direct-HTTP on definitive errors (429/403/404/login/private).
                is_major_dl = _is_major_platform(url)
                if not download_recovered and is_major_dl and not _is_youtube_url(url):
                    if _is_definitive_platform_error(exc):
                        _cleanup_partial_files(include_failed_artifacts=True)
                        raise RuntimeError(clean_error_message(exc, url=url)) from exc
                    if _HTTP_403_RE.search(_extract_full_error_chain(exc)):
                        # Single fast fallback to progressive best[ext=mp4]/best without clobbering curl_cffi headers
                        if not is_audio and ydl_options.get("format") != "best[ext=mp4]/best":
                            try:
                                simple_opts = dict(ydl_options)
                                simple_opts.update({"format": "best[ext=mp4]/best", "retries": 1, "extractor_retries": 0})
                                with yt_dlp.YoutubeDL(simple_opts) as ydl_simple:
                                    info = ydl_simple.extract_info(active_url, download=True)
                                download_recovered = True
                            except (DownloadCancelled, _AbortPlaylistNow) as _abort:
                                _cleanup_partial_files(include_failed_artifacts=True)
                                raise DownloadCancelled("Download cancelled by user") from _abort
                            except Exception:
                                download_recovered = False
                        if not download_recovered:
                            _cleanup_partial_files(include_failed_artifacts=True)
                            raise RuntimeError(clean_error_message(exc, url=url)) from exc

                if not download_recovered and not _is_youtube_url(url) and not self._cancel_event.is_set():
                    if not cached_meta and not is_major_dl:
                        try:
                            retry_opts = _browser_ydl_options(ydl_options, referer=url)
                            retry_opts.update({"socket_timeout": 8, "retries": 1, "extractor_retries": 0})
                            with yt_dlp.YoutubeDL(retry_opts) as ydl_retry:
                                info = ydl_retry.extract_info(active_url, download=True)
                            download_recovered = True
                        except (DownloadCancelled, _AbortPlaylistNow) as _abort:
                            _cleanup_partial_files()
                            raise DownloadCancelled("Download cancelled by user") from _abort
                        except Exception:
                            pass

                    if self._cancel_event.is_set():
                        _cleanup_partial_files(include_failed_artifacts=True)
                        raise DownloadCancelled("Download cancelled by user") from exc

                    if not download_recovered:
                        if not cached_meta:
                            _probe_universal_source(
                                url,
                                proxy=option.get("proxy"),
                                browser_cookies=browser_cookies,
                                ffmpeg_path=self.ffmpeg_path,
                            )
                            cached_meta = _get_cached_source(url)
                        if self._cancel_event.is_set():
                            _cleanup_partial_files(include_failed_artifacts=True)
                            raise DownloadCancelled("Download cancelled by user") from exc
                        resolved_target = (cached_meta or {}).get("target_url") or active_url
                        resolved_headers = {
                            "User-Agent": (cached_meta or {}).get("user_agent") or _CHROME_UA,
                            "Referer": (cached_meta or {}).get("referer") or url,
                        }
                        if (cached_meta or {}).get("cookie_header"):
                            resolved_headers["Cookie"] = cached_meta["cookie_header"]

                        if resolved_target != active_url:
                            try:
                                probe_opts = _browser_ydl_options(
                                    ydl_options,
                                    referer=resolved_headers["Referer"],
                                    cookie_header=resolved_headers.get("Cookie"),
                                    user_agent=resolved_headers["User-Agent"],
                                )
                                probe_opts.update({"socket_timeout": 8, "retries": 1, "extractor_retries": 0})
                                with yt_dlp.YoutubeDL(probe_opts) as ydl_probe:
                                    info = ydl_probe.extract_info(resolved_target, download=True)
                                download_recovered = True
                            except (DownloadCancelled, _AbortPlaylistNow) as _abort:
                                _cleanup_partial_files()
                                raise DownloadCancelled("Download cancelled by user") from _abort
                            except Exception:
                                pass

                        if self._cancel_event.is_set():
                            _cleanup_partial_files(include_failed_artifacts=True)
                            raise DownloadCancelled("Download cancelled by user") from exc

                        if not download_recovered and not is_playlist:
                            candidates_to_try = [resolved_target] + [
                                u for u in ((cached_meta or {}).get("backup_urls") or []) if u and u != resolved_target
                            ]
                            for dl_cand in candidates_to_try:
                                if self._cancel_event.is_set():
                                    _cleanup_partial_files(include_failed_artifacts=True)
                                    raise DownloadCancelled("Download cancelled by user") from exc
                                if is_major_dl and dl_cand == url:
                                    continue
                                cand_ext = Path(urllib.parse.urlsplit(dl_cand).path.rstrip("/")).suffix.lower().lstrip(".") or (cached_meta or {}).get("ext") or output_ext
                                try:
                                    return self._download_direct_http(
                                        dl_cand,
                                        save_dir=target_save_dir,
                                        title=m_title or (cached_meta or {}).get("title") or "SDN_Media",
                                        ext=cand_ext,
                                        headers=resolved_headers,
                                        proxy=option.get("proxy"),
                                        is_audio=is_audio,
                                        target_audio_ext=output_ext,
                                        audio_bitrate=str(option.get("quality") or "320"),
                                        quality_tag=quality_tag,
                                        progress_callback=progress_callback,
                                        status_callback=status_callback,
                                    )
                                except DownloadCancelled:
                                    _cleanup_partial_files()
                                    raise
                                except Exception:
                                    continue

                if not download_recovered:
                    _cleanup_partial_files(include_failed_artifacts=True)
                    raise RuntimeError(clean_error_message(exc, url=url)) from exc

        # Resolve temporary merge files locked briefly by antivirus/indexing (scoped to current run)
        if os.path.isdir(target_save_dir):
            for fname in os.listdir(target_save_dir):
                if ".temp." not in fname:
                    continue
                if run_token and run_token not in fname:
                    continue
                temp_file = os.path.join(target_save_dir, fname)
                if not os.path.isfile(temp_file):
                    continue
                target = temp_file.replace(".temp.", ".")
                for _ in range(5):
                    try:
                        time.sleep(0.3)
                        if os.path.exists(temp_file):
                            if os.path.exists(target):
                                try:
                                    os.remove(target)
                                except Exception:
                                    pass
                            os.replace(temp_file, target)
                        if os.path.exists(target) and os.path.getsize(target) > 0:
                            capture_path(target)
                            break
                    except Exception:
                        pass

        if not info and not captured_files:
            fatal_errors = [
                e for e in ydl_logger.errors
                if "subtitle" not in e.lower()
                and "timedtext" not in e.lower()
                and "thumbnail" not in e.lower()
            ]
            if fatal_errors:
                raise RuntimeError(clean_error_message(fatal_errors[-1]))
            raise RuntimeError("فشل التنزيل ولم تُنتج المنصة أي ملف.")

        # Post-processing hooks can omit the final path on some extractors.
        if not captured_files:
            info_entries = info.get("entries") if isinstance(info, dict) else None
            candidates = info_entries or [info]
            for entry in candidates:
                if not isinstance(entry, dict):
                    continue
                capture_path(entry.get("filepath") or entry.get("_filename"))
                for requested in entry.get("requested_downloads") or []:
                    capture_path(requested.get("filepath"))

        # Resolve any converted audio/video extensions (e.g., .m4a -> .mp3)
        resolved_files: list[str] = []
        for path in captured_files:
            if os.path.isfile(path):
                if path not in resolved_files:
                    resolved_files.append(path)
            else:
                converted_candidate = os.path.splitext(path)[0] + "." + output_ext
                if os.path.isfile(converted_candidate) and converted_candidate not in resolved_files:
                    resolved_files.append(converted_candidate)

        if not resolved_files:
            # Last fallback: inspect the returned info structure.
            info_entries = info.get("entries") if isinstance(info, dict) else None
            candidates = info_entries or [info]
            for entry in candidates:
                if not isinstance(entry, dict):
                    continue
                capture_path(entry.get("filepath") or entry.get("_filename"))
                for requested in entry.get("requested_downloads") or []:
                    capture_path(requested.get("filepath"))
            for path in captured_files:
                if os.path.isfile(path):
                    if path not in resolved_files:
                        resolved_files.append(path)
                else:
                    converted_candidate = os.path.splitext(path)[0] + "." + output_ext
                    if os.path.isfile(converted_candidate) and converted_candidate not in resolved_files:
                        resolved_files.append(converted_candidate)

        if not resolved_files and os.path.isdir(target_save_dir):
            try:
                for fname in os.listdir(target_save_dir):
                    f_path = os.path.join(target_save_dir, fname)
                    if os.path.isfile(f_path) and Path(fname).suffix.lower() in MEDIA_EXTENSIONS:
                        if os.path.getmtime(f_path) >= run_started_at - 2.0:
                            if f_path not in resolved_files and f_path not in skipped_duplicate_files:
                                resolved_files.append(f_path)
            except Exception:
                pass

        # Automatic recovery: If download yielded 0 files and cookies were used, retry clean without cookies
        if not resolved_files and used_cookies and not self._cancel_event.is_set():
            _log.warning("Download with cookies yielded 0 files. Retrying automatically without cookies...")
            if status_callback:
                status_callback("⚡ إعادة المحاولة التلقائية بدون كوكيز...")
            try:
                no_cookie_opts = dict(ydl_options)
                no_cookie_opts.pop("cookiefile", None)
                no_cookie_opts.pop("cookiesfrombrowser", None)
                with yt_dlp.YoutubeDL(no_cookie_opts) as ydl_clean:
                    info = ydl_clean.extract_info(active_url, download=True)
                for path in captured_files:
                    if os.path.isfile(path):
                        if path not in resolved_files:
                            resolved_files.append(path)
                    else:
                        converted_candidate = os.path.splitext(path)[0] + "." + output_ext
                        if os.path.isfile(converted_candidate) and converted_candidate not in resolved_files:
                            resolved_files.append(converted_candidate)
                if not resolved_files and os.path.isdir(target_save_dir):
                    for fname in os.listdir(target_save_dir):
                        f_path = os.path.join(target_save_dir, fname)
                        if os.path.isfile(f_path) and Path(fname).suffix.lower() in MEDIA_EXTENSIONS:
                            if os.path.getmtime(f_path) >= run_started_at - 2.0:
                                if f_path not in resolved_files and f_path not in skipped_duplicate_files:
                                    resolved_files.append(f_path)
            except (DownloadCancelled, _AbortPlaylistNow) as _abort:
                _cleanup_partial_files()
                raise DownloadCancelled("Download cancelled by user") from _abort
            except Exception as _rec_err:
                _log.debug(f"Recovery without cookies note: {_rec_err}")

        final_files = resolved_files

        trim_start = option.get("trim_start")
        trim_end = option.get("trim_end")
        if final_files and (trim_start is not None or trim_end is not None):
            if status_callback:
                status_callback("جاري تطبيق وقت البداية والنهاية المحدد...")
            for file_path in list(final_files):
                self._trim_file(file_path, trim_start, trim_end)

        if not final_files:
            if self._cancel_event.is_set():
                raise DownloadCancelled("Download cancelled by user")
            raise RuntimeError("اكتمل الاستخراج لكن تعذر العثور على الملف النهائي.")

        actual_skipped = [p for p in skipped_duplicate_files if os.path.isfile(p)]
        actual_new = [p for p in final_files if p not in actual_skipped]

        directory = target_save_dir if is_playlist else (os.path.dirname(final_files[0]) if final_files else save_dir)
        info_entries = info.get("entries") if isinstance(info, dict) and isinstance(info.get("entries"), list) else []
        opt_title = str(option.get("media_title") or option.get("title") or "").strip()
        if opt_title.startswith(("http://", "https://")) or opt_title == "SDN_Media":
            opt_title = ""
        entries_by_id: dict[str, str] = {}
        for ent in info_entries:
            if isinstance(ent, dict) and ent.get("id") and ent.get("title"):
                entries_by_id[str(ent["id"])] = str(ent["title"]).strip()

        file_items = []
        for idx, path in enumerate(final_files):
            resolved_title = ""
            if is_playlist:
                id_match = re.search(r"\[([a-zA-Z0-9_-]{11})\]", os.path.basename(path))
                if id_match and id_match.group(1) in entries_by_id:
                    resolved_title = entries_by_id[id_match.group(1)]
                elif idx < len(info_entries) and isinstance(info_entries[idx], dict) and len(final_files) == len(info_entries):
                    resolved_title = str(info_entries[idx].get("title") or "").strip()
            elif not is_playlist and isinstance(info, dict):
                resolved_title = str(info.get("title") or info.get("fulltitle") or "").strip()
            if not resolved_title:
                resolved_title = Path(path).stem if is_playlist else (opt_title or Path(path).stem)
            file_items.append({
                "filepath": path,
                "playable_url": _path_to_uri(path) if Path(path).suffix.lower() in {
                    ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav", ".wma"
                } else "",
                "title": resolved_title,
            })
        return {
            "filepath": final_files[0] if final_files else "",
            "files": file_items,
            "count": len(final_files),
            "new_count": len(actual_new),
            "skipped_count": len(actual_skipped),
            "directory": directory,
            "playlist_dir": target_save_dir if is_playlist else None,
            "is_playlist": is_playlist,
            "media_type": "audio" if is_audio else "video",
            "quality_tag": quality_tag,
        }

    def _download_direct_http(
        self,
        target_url: str,
        *,
        save_dir: str,
        title: str,
        ext: str,
        headers: dict[str, str],
        proxy: str | None = None,
        is_audio: bool = False,
        is_direct_file: bool = False,
        target_audio_ext: str = "mp3",
        audio_bitrate: str = "320",
        quality_tag: str = "Direct",
        progress_callback: ProgressCallback | None = None,
        status_callback: StatusCallback | None = None,
    ) -> dict[str, Any]:
        """Download any direct file or stream URL when yt-dlp cannot extract it directly."""
        os.makedirs(save_dir, exist_ok=True)
        clean_title = re.sub(r'[<>:"/\\|?*\n\r\t]+', "_", str(title or "SDN_Media")).strip(" .")[:140] or "SDN_Media"
        ext_clean = (ext or "mp4").lower().lstrip(".")

        def _unique_dest(out_extension: str, with_tag: bool = False) -> str:
            base = f"{clean_title} [{quality_tag}]" if with_tag else clean_title
            candidate = os.path.join(save_dir, f"{base}.{out_extension}")
            idx = 1
            while os.path.exists(candidate):
                candidate = os.path.join(save_dir, f"{base} ({idx}).{out_extension}")
                idx += 1
            return candidate

        def _looks_like_html_bytes(raw_head: bytes) -> bool:
            head_l = raw_head[:256].lstrip().lower()
            if head_l.startswith((b"<!doctype", b"<html", b"<head", b"<script", b"<body")):
                return True
            return b"<html" in head_l[:128] and b"ftyp" not in raw_head[:64]

        def _run_ffmpeg_stream(stream_url: str) -> str:
            out_ext = target_audio_ext if is_audio else "mp4"
            out_file = _unique_dest(out_ext, with_tag=True)
            cmd = [self.ffmpeg_path, "-y"]
            hdr_lines = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items() if v)
            if hdr_lines:
                cmd.extend(["-headers", hdr_lines])
            cmd.extend(["-i", stream_url])
            if is_audio:
                cmd.extend(["-vn", "-b:a", f"{audio_bitrate}k", out_file])
            else:
                cmd.extend(["-c", "copy", "-bsf:a", "aac_adtstoasc", out_file])
            proc = subprocess.run(cmd, capture_output=True, timeout=600, creationflags=_NO_WINDOW)
            if self._cancel_event.is_set():
                raise DownloadCancelled("Download cancelled by user")
            if proc.returncode != 0 or not os.path.isfile(out_file) or os.path.getsize(out_file) == 0:
                if os.path.exists(out_file):
                    try:
                        os.remove(out_file)
                    except Exception:
                        pass
                raise RuntimeError("تعذر تنزيل البث المباشر عبر FFmpeg.")
            return out_file

        if self._cancel_event.is_set():
            raise DownloadCancelled("Download cancelled by user")

        if ext_clean in {"m3u8", "mpd"}:
            dest_path = _run_ffmpeg_stream(target_url)
        else:
            dest_path = _unique_dest(ext_clean, with_tag=False)
            part_path = dest_path + ".part"
            downloaded = 0
            total = 0
            ok = False
            switch_to_stream_url = ""

            def _remove_part() -> None:
                if os.path.exists(part_path):
                    try:
                        os.remove(part_path)
                    except Exception:
                        pass

            try:
                import requests
                proxies = {"http": proxy.strip(), "https": proxy.strip()} if (proxy and proxy.strip()) else None
                req_headers = dict(_BROWSER_HEADERS)
                req_headers.update(headers or {})
                with requests.get(target_url, headers=req_headers, proxies=proxies, stream=True, timeout=(6, 15)) as resp:
                    resp.raise_for_status()
                    resp_ct = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    final_resp_url = resp.url or target_url
                    if is_direct_file and resp_ct:
                        inferred_ext = _ext_from_content_type(resp_ct, "")
                        if inferred_ext and (ext_clean in {"", "bin", "php", "aspx"} or (resp_ct.startswith("image/") and f".{ext_clean}" not in IMAGE_EXTENSIONS)):
                            ext_clean = inferred_ext
                            dest_path = _unique_dest(ext_clean, with_tag=False)
                            part_path = dest_path + ".part"
                    if not is_direct_file:
                        if "mpegurl" in resp_ct or "dash+xml" in resp_ct or re.search(r"\.(?:m3u8|mpd)(?:$|\?)", final_resp_url, re.IGNORECASE):
                            switch_to_stream_url = final_resp_url
                        elif resp_ct.startswith(("text/html", "application/xhtml", "application/json")):
                            raise RuntimeError("الرابط أرجع صفحة ويب (HTML) بدلاً من ملف وسائط.")
                    if not switch_to_stream_url:
                        cl_raw = resp.headers.get("Content-Length")
                        total = int(cl_raw) if (cl_raw and cl_raw.isdigit()) else 0
                        started = time.time()
                        checked_magic = False
                        with open(part_path, "wb") as out_f:
                            for chunk in resp.iter_content(chunk_size=131072):
                                if self._cancel_event.is_set():
                                    raise DownloadCancelled("Download cancelled by user")
                                if not chunk:
                                    continue
                                if not checked_magic:
                                    checked_magic = True
                                    if not is_direct_file:
                                        if chunk.lstrip().startswith(b"#EXTM3U"):
                                            switch_to_stream_url = final_resp_url
                                            break
                                        if _looks_like_html_bytes(chunk):
                                            raise RuntimeError("الرابط أرجع صفحة HTML بدلاً من فيديو صالح.")
                                out_f.write(chunk)
                                downloaded += len(chunk)
                                if progress_callback:
                                    elapsed = max(0.05, time.time() - started)
                                    speed = downloaded / elapsed
                                    pct = (downloaded / total * 100.0) if total > 0 else 50.0
                                    progress_callback(
                                        {
                                            "status": "downloading",
                                            "percent": max(0.0, min(pct, 99.5)),
                                            "item_percent": max(0.0, min(pct, 100.0)),
                                            "downloaded_str": format_bytes(downloaded),
                                            "total_str": format_bytes(total),
                                            "speed_str": f"{format_bytes(speed)}/ثانية",
                                            "eta_str": "",
                                            "item_title": clean_title,
                                        }
                                    )
                if switch_to_stream_url:
                    _remove_part()
                    dest_path = _run_ffmpeg_stream(switch_to_stream_url)
                    ok = True
                elif os.path.isfile(part_path) and os.path.getsize(part_path) > 0:
                    os.replace(part_path, dest_path)
                    ok = True
                else:
                    _remove_part()
            except DownloadCancelled:
                _remove_part()
                raise
            except Exception:
                _remove_part()
                if self._cancel_event.is_set():
                    raise DownloadCancelled("Download cancelled by user")
                curl_exe = shutil.which("curl.exe") or shutil.which("curl")
                if curl_exe:
                    cmd = [curl_exe, "-fsSL", "--max-redirs", "15", "-A", _CHROME_UA, "-o", part_path]
                    if (headers or {}).get("Referer"):
                        cmd.extend(["-e", headers["Referer"]])
                    if (headers or {}).get("Cookie"):
                        cmd.extend(["-b", headers["Cookie"]])
                    if proxy and proxy.strip():
                        cmd.extend(["-x", proxy.strip()])
                    try:
                        curl_host = (urllib.parse.urlsplit(target_url).hostname or "").strip()
                        doh_ips = _resolve_via_doh(curl_host) if curl_host else []
                        if doh_ips and not (proxy and proxy.strip()):
                            curl_port = urllib.parse.urlsplit(target_url).port or (443 if target_url.lower().startswith("https") else 80)
                            cmd.extend(["--resolve", f"{curl_host}:{curl_port}:{doh_ips[0]}"])
                    except Exception:
                        pass
                    cmd.append(target_url)
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NO_WINDOW)
                    self._register_proc(proc)
                    try:
                        proc.communicate(timeout=600)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.communicate()
                    finally:
                        self._unregister_proc(proc)
                    if self._cancel_event.is_set():
                        _remove_part()
                        raise DownloadCancelled("Download cancelled by user")
                    if proc.returncode == 0 and os.path.isfile(part_path) and os.path.getsize(part_path) > 0:
                        with open(part_path, "rb") as chk_f:
                            head_bytes = chk_f.read(256)
                        if not is_direct_file and head_bytes.lstrip().startswith(b"#EXTM3U"):
                            _remove_part()
                            dest_path = _run_ffmpeg_stream(target_url)
                            ok = True
                        elif not is_direct_file and _looks_like_html_bytes(head_bytes):
                            _remove_part()
                        else:
                            os.replace(part_path, dest_path)
                            ok = True
                    else:
                        _remove_part()

            if not ok:
                raise RuntimeError("تعذر تنزيل الملف من الرابط.")

            if is_audio and Path(dest_path).suffix.lower() not in AUDIO_EXTENSIONS:
                audio_out = os.path.splitext(dest_path)[0] + f".{target_audio_ext}"
                conv_cmd = [self.ffmpeg_path, "-y", "-i", dest_path, "-vn", "-b:a", f"{audio_bitrate}k", audio_out]
                conv = subprocess.run(conv_cmd, capture_output=True, timeout=300, creationflags=_NO_WINDOW)
                if conv.returncode == 0 and os.path.isfile(audio_out) and os.path.getsize(audio_out) > 0:
                    try:
                        os.remove(dest_path)
                    except Exception:
                        pass
                    dest_path = audio_out

        if status_callback:
            status_callback(f"🎵 {clean_title}")

        final_files = [dest_path]
        raw_full_title = str(title or "").strip()
        if not raw_full_title or raw_full_title.startswith(("http://", "https://")) or raw_full_title == "SDN_Media":
            raw_full_title = Path(dest_path).stem
        return {
            "filepath": dest_path,
            "files": [
                {
                    "filepath": dest_path,
                    "playable_url": _path_to_uri(dest_path)
                    if Path(dest_path).suffix.lower() in AUDIO_EXTENSIONS
                    else "",
                    "title": raw_full_title,
                }
            ],
            "count": 1,
            "new_count": 1,
            "skipped_count": 0,
            "directory": os.path.dirname(dest_path),
            "playlist_dir": None,
            "is_playlist": False,
            "media_type": "audio" if is_audio else "video",
            "quality_tag": quality_tag,
        }

    def _trim_matching_subtitles(self, base_path: str, start_sec: float | None, end_sec: float | None) -> None:
        folder = os.path.dirname(base_path)
        prefix = os.path.basename(base_path)
        if not folder or not os.path.isdir(folder):
            return
        try:
            for item in os.listdir(folder):
                if (item == prefix or item.startswith(prefix + ".")) and item.lower().endswith(('.srt', '.vtt')):
                    srt_path = os.path.join(folder, item)
                    _trim_srt_file(srt_path, start_sec, end_sec)
        except Exception as ex:
            _log.debug(f"Subtitle trimming error: {ex}")

    def _trim_file(self, file_path: str, trim_start: Any, trim_end: Any) -> None:
        start_sec = parse_time_to_seconds(trim_start)
        end_sec = parse_time_to_seconds(trim_end)
        if start_sec is None and end_sec is None:
            return
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            return

        base, ext = os.path.splitext(file_path)
        is_audio_ext = ext.lower() in AUDIO_EXTENSIONS
        trimmed_path = f"{base}.trimmed{ext}"
        command = [self.ffmpeg_path, "-y", "-i", file_path]
        if start_sec is not None and start_sec > 0:
            command.extend(["-ss", str(start_sec)])
        if end_sec is not None and start_sec is not None:
            duration = end_sec - start_sec
            if duration > 0:
                command.extend(["-t", str(duration)])
        elif end_sec is not None:
            command.extend(["-to", str(end_sec)])

        command.extend(["-map", "0", "-c", "copy", trimmed_path])
        try:
            completed = subprocess.run(command, capture_output=True, timeout=120, creationflags=_NO_WINDOW)
            if completed.returncode == 0 and os.path.isfile(trimmed_path) and os.path.getsize(trimmed_path) > 0:
                os.replace(trimmed_path, file_path)
                self._trim_matching_subtitles(base, start_sec, end_sec)
                return
            elif os.path.exists(trimmed_path):
                os.remove(trimmed_path)
        except Exception:
            if os.path.exists(trimmed_path):
                try:
                    os.remove(trimmed_path)
                except Exception:
                    pass

        # Fallback to fast ultrafast re-encoding cut if stream copy fails
        command_reencode = [self.ffmpeg_path, "-y"]
        if start_sec is not None and start_sec > 0:
            command_reencode.extend(["-ss", str(start_sec)])
        command_reencode.extend(["-i", file_path])
        if end_sec is not None and start_sec is not None:
            duration = end_sec - start_sec
            if duration > 0:
                command_reencode.extend(["-t", str(duration)])
        elif end_sec is not None:
            command_reencode.extend(["-to", str(end_sec)])

        if is_audio_ext:
            command_reencode.extend(["-map", "0:a", "-c:a", "libmp3lame" if ext.lower() == ".mp3" else "aac", "-b:a", "192k", trimmed_path])
        else:
            command_reencode.extend(["-map", "0", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-c:a", "copy", trimmed_path])
        try:
            res = subprocess.run(command_reencode, capture_output=True, timeout=300, creationflags=_NO_WINDOW)
            if res.returncode == 0 and os.path.isfile(trimmed_path) and os.path.getsize(trimmed_path) > 0:
                os.replace(trimmed_path, file_path)
                self._trim_matching_subtitles(base, start_sec, end_sec)
            elif os.path.exists(trimmed_path):
                os.remove(trimmed_path)
        except Exception:
            if os.path.exists(trimmed_path):
                try:
                    os.remove(trimmed_path)
                except Exception:
                    pass


def _trim_srt_file(srt_path: str, start_sec: float | None, end_sec: float | None) -> None:
    if not os.path.isfile(srt_path):
        return
    if start_sec is None and end_sec is None:
        return
    s_cut = start_sec if start_sec is not None else 0.0
    e_cut = end_sec if end_sec is not None else float("inf")

    def parse_srt_time(t_str: str) -> float:
        t_str = t_str.strip().replace(",", ".")
        parts = t_str.split(":")
        if len(parts) == 3:
            return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
        elif len(parts) == 2:
            return float(parts[0]) * 60 + float(parts[1])
        try:
            return float(parts[0])
        except Exception:
            return 0.0

    is_vtt = srt_path.lower().endswith(".vtt")

    def format_srt_time(sec: float) -> str:
        total_ms = max(0, int(round(sec * 1000)))
        h = total_ms // 3600000
        m = (total_ms % 3600000) // 60000
        s = (total_ms % 60000) // 1000
        ms = total_ms % 1000
        sep = "." if is_vtt else ","
        return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"

    try:
        with open(srt_path, "r", encoding="utf-8-sig", errors="replace") as f:
            content = f.read()

        import re
        blocks = re.split(r'\n\s*\n', content.strip())
        new_blocks = []
        counter = 1
        for block in blocks:
            lines = [l.strip() for l in block.splitlines() if l.strip()]
            if len(lines) < 2:
                continue
            time_idx = 1 if lines[0].isdigit() else 0
            if time_idx >= len(lines) or "-->" not in lines[time_idx]:
                continue
            t_parts = lines[time_idx].split("-->")
            if len(t_parts) != 2:
                continue
            t_start = parse_srt_time(t_parts[0])
            t_end = parse_srt_time(t_parts[1])

            if t_end < s_cut or t_start > e_cut:
                continue

            new_start = max(0.0, t_start - s_cut)
            new_end = max(new_start, min(t_end, e_cut) - s_cut)
            time_line = f"{format_srt_time(new_start)} --> {format_srt_time(new_end)}"
            text_lines = lines[time_idx + 1:]
            if is_vtt:
                new_block = f"{time_line}\n" + "\n".join(text_lines)
            else:
                new_block = f"{counter}\n{time_line}\n" + "\n".join(text_lines)
            new_blocks.append(new_block)
            counter += 1

        prefix_hdr = "WEBVTT\n\n" if is_vtt else ""
        trimmed_srt = prefix_hdr + "\n\n".join(new_blocks) + "\n"
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write(trimmed_srt)
    except Exception as ex:
        _log.debug(f"Subtitle trimming exception: {ex}")


def parse_time_to_seconds(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val) if val >= 0 else None
    val_str = str(val).strip()
    if not val_str or val_str.startswith("-"):
        return None
    if val_str.replace(".", "", 1).isdigit():
        try:
            res = float(val_str)
            return res if res >= 0 else None
        except ValueError:
            return None
    parts = val_str.split(":")
    try:
        if len(parts) == 2:
            mins, secs = float(parts[0]), float(parts[1])
            if mins < 0 or secs < 0:
                return None
            return mins * 60 + secs
        elif len(parts) == 3:
            hrs, mins, secs = float(parts[0]), float(parts[1]), float(parts[2])
            if hrs < 0 or mins < 0 or secs < 0:
                return None
            return hrs * 3600 + mins * 60 + secs
    except ValueError:
        pass
    return None

