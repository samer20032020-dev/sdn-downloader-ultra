# -*- coding: utf-8 -*-
"""
SDN Downloader Ultra — Studio & Connectivity Engines (v1.0.153+)
=================================================================
Zero-bloat, production-grade engines powering:
  1. Pure-Python ISO/IEC 18004 QR Code SVG Generator (100% offline, Versions 1–9, ECC-M)
  2. SDN AirBeam — Ephemeral local Wi-Fi LAN HTTP file transfer server (AirDrop-style PC -> Mobile)
  3. Studio Audio Remix Exporter — FFmpeg MP3 export for Slowed+Reverb, 8D, Bass, Vocal Clarity, and Karaoke
  4. Auto-DJ Continuous Mixtape Builder — FFmpeg acrossfade chain into one seamless high-bitrate MP3
  5. Lyric-to-Track Search — Multi-source LRCLIB + iTunes 30s audio preview & artwork enrichment
"""

from __future__ import annotations

import concurrent.futures
import html as _html
import http.server
import json
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple


# ============================================================================
# 1. PURE-PYTHON ISO/IEC 18004 QR CODE ENGINE (Versions 1–9, Byte Mode, ECC-M)
# ============================================================================

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, factor)
        poly = nxt
    return poly


def _rs_encode(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data):]


# Version -> (total_data_cw, ec_per_block, [(count, data_cw), ...], align_centers, version_bits)
_QR_VER_M = {
    1: (16, 10, [(1, 16)], [], 0),
    2: (28, 16, [(1, 28)], [6, 18], 0),
    3: (44, 26, [(1, 44)], [6, 22], 0),
    4: (64, 18, [(2, 32)], [6, 26], 0),
    5: (86, 24, [(2, 43)], [6, 30], 0),
    6: (108, 16, [(4, 27)], [6, 34], 0),
    7: (124, 18, [(4, 31)], [6, 22, 38], 0x07C94),
    8: (154, 22, [(2, 38), (2, 39)], [6, 24, 42], 0x085BC),
    9: (182, 22, [(3, 36), (2, 37)], [6, 26, 46], 0x09A99),
}


def _qr_format_bits(mask: int, ec_bits: int = 0b00) -> int:
    data = (ec_bits << 3) | (mask & 0b111)
    rem = data << 10
    for shift in range(14, 9, -1):
        if rem & (1 << shift):
            rem ^= 0x537 << (shift - 10)
    return ((data << 10) | rem) ^ 0x5412


def _qr_mask_cond(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _qr_penalty(mat: List[List[int]]) -> int:
    n = len(mat)
    score = 0
    # Rule 1: adjacent runs >= 5
    for line in mat:
        run = 1
        for i in range(1, n):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    for c in range(n):
        run = 1
        for r in range(1, n):
            if mat[r][c] == mat[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    # Rule 2: 2x2 blocks
    for r in range(n - 1):
        for c in range(n - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                score += 3
    # Rule 4: dark balance
    dark = sum(sum(row) for row in mat)
    pct = (dark * 100) / (n * n)
    score += int(abs(pct - 50) // 5) * 10
    return score


def encode_qr_matrix(text: str) -> List[List[int]]:
    """Encode UTF-8 text into a standard ISO/IEC 18004 QR boolean matrix (ECC Level M)."""
    payload = str(text or "").encode("utf-8")
    n_bytes = len(payload)
    ver = None
    for v, (cap, _, _, _, _) in _QR_VER_M.items():
        # Byte mode overhead: 4 bits mode + 8 bits length = 12 bits + 4 terminator bits = 2 bytes
        if n_bytes + 2 <= cap:
            ver = v
            break
    if ver is None:
        raise ValueError(f"QR payload too long ({n_bytes} bytes; max 180 bytes)")

    data_cap, ec_len, block_spec, align_centers, ver_bits = _QR_VER_M[ver]
    bits: List[int] = []

    def _push_bits(val: int, count: int):
        for shift in range(count - 1, -1, -1):
            bits.append((val >> shift) & 1)

    _push_bits(0b0100, 4)  # Byte mode
    _push_bits(n_bytes, 8)
    for b in payload:
        _push_bits(b, 8)
    # Terminator (up to 4 zero bits)
    term = min(4, data_cap * 8 - len(bits))
    _push_bits(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw: List[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for b in bits[i:i + 8]:
            byte_val = (byte_val << 1) | b
        data_cw.append(byte_val)
    pad_bytes = (0xEC, 0x11)
    p_idx = 0
    while len(data_cw) < data_cap:
        data_cw.append(pad_bytes[p_idx & 1])
        p_idx += 1

    # Split into RS blocks & interleave
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    pos = 0
    for count, b_size in block_spec:
        for _ in range(count):
            blk = data_cw[pos:pos + b_size]
            pos += b_size
            data_blocks.append(blk)
            ec_blocks.append(_rs_encode(blk, ec_len))

    final_cw: List[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for blk in data_blocks:
            if i < len(blk):
                final_cw.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            final_cw.append(blk[i])

    stream_bits: List[int] = []
    for cw in final_cw:
        for shift in range(7, -1, -1):
            stream_bits.append((cw >> shift) & 1)

    size = 17 + 4 * ver
    base = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: int):
        if 0 <= r < size and 0 <= c < size:
            base[r][c] = 1 if val else 0
            reserved[r][c] = True

    # Finder patterns + separators
    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_core = 2 <= dr <= 4 and 2 <= dc <= 4
                    _set_func(r, c, 1 if (in_outer and (on_border or in_core)) else 0)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if (i % 2 == 0) else 0
        _set_func(6, i, val)
        _set_func(i, 6, val)

    # Alignment patterns
    for ar in align_centers:
        for ac in align_centers:
            if reserved[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dist = max(abs(dr), abs(dc))
                    _set_func(ar + dr, ac + dc, 1 if dist in (0, 2) else 0)

    # Reserve format info areas + dark module
    for i in range(9):
        if i != 6:
            _set_func(8, i, 0)
            _set_func(i, 8, 0)
    for i in range(8):
        _set_func(8, size - 1 - i, 0)
        _set_func(size - 1 - i, 8, 0)
    _set_func(size - 8, 8, 1)  # Fixed dark module

    # Version info for V7+
    if ver >= 7 and ver_bits:
        for i in range(18):
            bit = (ver_bits >> i) & 1
            r = i // 3
            c = size - 11 + (i % 3)
            _set_func(r, c, bit)
            _set_func(c, r, bit)

    # Place data bits in classic upward/downward zigzag
    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not reserved[row][c]:
                    b = stream_bits[bit_idx] if bit_idx < len(stream_bits) else 0
                    base[row][c] = b
                    bit_idx += 1
        upward = not upward
        col -= 2

    # Choose optimal mask (0..7)
    best_mat = None
    best_score = 10**9
    for mask in range(8):
        cand = [row[:] for row in base]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and _qr_mask_cond(mask, r, c):
                    cand[r][c] ^= 1
        # Write format bits
        fmt = _qr_format_bits(mask, 0b00)
        fmt_coords_a = [
            (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
        ]
        fmt_coords_b = [
            (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
            (size - 5, 8), (size - 6, 8), (size - 7, 8),
            (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
            (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
        ]
        for i in range(15):
            bit = (fmt >> (14 - i)) & 1
            ra, ca = fmt_coords_a[i]
            rb, cb = fmt_coords_b[i]
            cand[ra][ca] = bit
            cand[rb][cb] = bit
        sc = _qr_penalty(cand)
        if sc < best_score:
            best_score = sc
            best_mat = cand

    return best_mat


def generate_qr_svg(text: str, fg: str = "#0B1120", bg: str = "#FFFFFF", quiet: int = 3) -> str:
    """Render an offline crisp SVG QR Code for the given text/URL."""
    mat = encode_qr_matrix(text)
    n = len(mat)
    total = n + quiet * 2
    rects: List[str] = []
    for r in range(n):
        c = 0
        while c < n:
            if mat[r][c]:
                start = c
                while c < n and mat[r][c]:
                    c += 1
                rects.append(f'<rect x="{start + quiet}" y="{r + quiet}" width="{c - start}" height="1"/>')
            else:
                c += 1
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges" role="img" aria-label="AuraMedia AirBeam QR Code">'
        f'<rect width="{total}" height="{total}" fill="{bg}"/>'
        f'<g fill="{fg}">{"".join(rects)}</g>'
        f'</svg>'
    )


# ============================================================================
# 2. SDN AIRBEAM — EPHEMERAL LOCAL WI-FI LAN TRANSFER SERVER (PC -> MOBILE)
# ============================================================================

def detect_lan_ip() -> str:
    """Return this machine's best non-loopback local LAN IPv4 address."""
    for target in (("10.255.255.255", 1), ("8.8.8.8", 80), ("192.168.1.1", 80)):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.4)
            sock.connect(target)
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
        except OSError:
            pass
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def _fmt_bytes(size: int) -> str:
    val = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} GB"


class AirBeamManager:
    """Manages an ephemeral, token-secured local Wi-Fi HTTP server for PC -> Mobile sharing."""

    def __init__(self):
        self._lock = threading.Lock()
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._port: int = 0
        self._token: str = ""
        self._filepath: Optional[Path] = None
        self._filename: str = ""
        self._size_bytes: int = 0
        self._mime: str = "application/octet-stream"
        self._downloads: int = 0
        self._active_transfers: int = 0
        self._bytes_sent: int = 0
        self._started_at: float = 0.0

    def _ensure_server(self) -> int:
        if self._server is not None and self._port > 0:
            return self._port

        mgr = self

        class _AirBeamHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def _send_cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-store")

            def _send_bytes(self, code: int, body: bytes, ctype: str):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self._send_cors()
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                self.send_response(204)
                self._send_cors()
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path.rstrip("/")
                with mgr._lock:
                    token = mgr._token
                    fp = mgr._filepath
                    fname = mgr._filename
                    fsize = mgr._size_bytes
                    fmime = mgr._mime

                if not token or not fp or not fp.is_file():
                    self._send_bytes(404, b"AuraMedia AirBeam session expired.", "text/plain; charset=utf-8")
                    return

                # 1. Mobile-friendly Arabic landing page: /s/<token>
                if path == f"/s/{token}":
                    safe_name = _html.escape(fname)
                    size_str = _html.escape(_fmt_bytes(fsize))
                    dl_url = f"/dl/{token}"
                    is_audio = fmime.startswith("audio/")
                    is_video = fmime.startswith("video/")
                    icon_svg = (
                        '<svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="#60A5FA" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
                        '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>'
                        if is_audio else
                        '<svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="#60A5FA" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
                        '<rect x="2" y="4" width="20" height="16" rx="3"/><polygon points="10,9 16,12 10,15" fill="#60A5FA"/></svg>'
                        if is_video else
                        '<svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="#60A5FA" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
                        '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>'
                    )
                    preview_html = (
                        f'<audio controls preload="none" src="{dl_url}?inline=1" style="width:100%;margin-top:16px;border-radius:12px;"></audio>'
                        if is_audio else ""
                    )
                    page = f"""<!DOCTYPE html>
<html lang="ar" dir="rtl"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AuraMedia AirBeam — {safe_name}</title>
<style>
  *{{box-sizing:border-box;margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Tahoma,sans-serif;}}
  body{{min-height:100vh;background:#080D18;color:#F1F5F9;display:flex;align-items:center;justify-content:center;padding:20px;}}
  .card{{width:100%;max-width:410px;background:#11192B;border:1px solid rgba(148,163,184,.16);border-radius:26px;padding:28px 22px;text-align:center;box-shadow:0 24px 60px rgba(0,0,0,.55);}}
  .badge{{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;border-radius:999px;background:rgba(59,130,246,.14);color:#93C5FD;font-size:12px;font-weight:700;margin-bottom:18px;}}
  .ico{{width:68px;height:68px;margin:0 auto 14px;border-radius:20px;background:rgba(59,130,246,.12);border:1px solid rgba(96,165,250,.22);display:flex;align-items:center;justify-content:center;}}
  .name{{font-size:16px;font-weight:800;line-height:1.5;word-break:break-word;margin-bottom:8px;}}
  .meta{{font-size:13px;color:#94A3B8;font-weight:600;margin-bottom:22px;}}
  .btn{{display:block;width:100%;padding:15px 20px;border-radius:16px;background:linear-gradient(135deg,#3B82F6,#2563EB);color:#FFF;text-decoration:none;font-size:15px;font-weight:800;box-shadow:0 12px 28px -8px rgba(37,99,235,.65);}}
  .btn:active{{transform:scale(.98);}}
  .foot{{margin-top:16px;font-size:12px;color:#64748B;}}
</style></head><body>
<div class="card">
  <div class="badge">● AuraMedia AirBeam • نقل محلي فوري</div>
  <div class="ico">{icon_svg}</div>
  <div class="name">{safe_name}</div>
  <div class="meta">الحجم: {size_str} • جودة أصلية 100%</div>
  <a class="btn" href="{dl_url}" download="{safe_name}">حفظ الملف على الهاتف الآن</a>
  {preview_html}
  <div class="foot">نقل مباشر عبر الواي فاي المحلي بدون استهلاك إنترنت</div>
</div></body></html>"""
                    self._send_bytes(200, page.encode("utf-8"), "text/html; charset=utf-8")
                    return

                # 2. JSON metadata endpoint for SDN Android app: /meta/<token>
                if path == f"/meta/{token}":
                    meta_obj = {
                        "ok": True,
                        "filename": fname,
                        "size_bytes": fsize,
                        "size_label": _fmt_bytes(fsize),
                        "mime": fmime,
                        "download_path": f"/dl/{token}",
                    }
                    self._send_bytes(200, json.dumps(meta_obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                    return

                # 3. High-speed streamed download endpoint with Range support: /dl/<token>
                if path == f"/dl/{token}":
                    query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    inline = query.get("inline", ["0"])[0] == "1"
                    total_len = fp.stat().st_size
                    start, end = 0, total_len - 1
                    status = 200
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        try:
                            spec = rng[6:].split(",")[0].strip()
                            s_part, e_part = spec.split("-", 1)
                            if s_part:
                                start = max(0, int(s_part))
                            if e_part:
                                end = min(total_len - 1, int(e_part))
                            if start <= end < total_len:
                                status = 206
                            else:
                                start, end = 0, total_len - 1
                        except Exception:
                            start, end = 0, total_len - 1

                    chunk_len = (end - start) + 1
                    self.send_response(status)
                    self.send_header("Content-Type", fmime)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(chunk_len))
                    if status == 206:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total_len}")
                    if not inline:
                        ascii_fb = re.sub(r'[^A-Za-z0-9._ -]+', '_', fname) or 'sdn_file'
                        utf8_name = urllib.parse.quote(fname, safe="")
                        self.send_header(
                            "Content-Disposition",
                            f'attachment; filename="{ascii_fb}"; filename*=UTF-8\'\'{utf8_name}',
                        )
                    self._send_cors()
                    self.end_headers()

                    counted_dl = (not inline) and (start == 0)
                    with mgr._lock:
                        mgr._active_transfers += 1
                    try:
                        with open(fp, "rb") as fh:
                            fh.seek(start)
                            remaining = chunk_len
                            while remaining > 0:
                                buf = fh.read(min(262144, remaining))
                                if not buf:
                                    break
                                self.wfile.write(buf)
                                remaining -= len(buf)
                                with mgr._lock:
                                    mgr._bytes_sent += len(buf)
                        if counted_dl:
                            with mgr._lock:
                                mgr._downloads += 1
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        with mgr._lock:
                            mgr._active_transfers = max(0, mgr._active_transfers - 1)
                    return

                self._send_bytes(404, b"Not Found", "text/plain; charset=utf-8")

        class _QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        srv = _QuietThreadingHTTPServer(("0.0.0.0", 0), _AirBeamHandler)
        self._port = int(srv.server_address[1])
        self._server = srv
        self._thread = threading.Thread(target=srv.serve_forever, daemon=True, name="SDN-AirBeam")
        self._thread.start()
        return self._port

    def start_share(self, filepath: str) -> dict:
        fp = Path(str(filepath or "")).resolve()
        if not fp.is_file():
            return {"ok": False, "error": "الملف غير موجود على الجهاز"}

        mime, _ = mimetypes.guess_type(str(fp))
        mime = mime or "application/octet-stream"
        size_bytes = fp.stat().st_size
        token = secrets.token_urlsafe(8)

        with self._lock:
            port = self._ensure_server()
            self._token = token
            self._filepath = fp
            self._filename = fp.name
            self._size_bytes = size_bytes
            self._mime = mime
            self._downloads = 0
            self._active_transfers = 0
            self._bytes_sent = 0
            self._started_at = time.time()

        lan_ip = detect_lan_ip()
        share_url = f"http://{lan_ip}:{port}/s/{token}"
        dl_url = f"http://{lan_ip}:{port}/dl/{token}"
        meta_url = f"http://{lan_ip}:{port}/meta/{token}"
        qr_svg = generate_qr_svg(share_url)
        return {
            "ok": True,
            "filename": fp.name,
            "size_bytes": size_bytes,
            "size_label": _fmt_bytes(size_bytes),
            "mime": mime,
            "lan_ip": lan_ip,
            "port": port,
            "token": token,
            "share_url": share_url,
            "download_url": dl_url,
            "meta_url": meta_url,
            "qr_svg": qr_svg,
        }

    def get_status(self) -> dict:
        with self._lock:
            return {
                "active": bool(self._server is not None and self._token),
                "filename": self._filename,
                "size_bytes": self._size_bytes,
                "downloads": self._downloads,
                "active_transfers": self._active_transfers,
                "bytes_sent": self._bytes_sent,
            }

    def stop_share(self) -> dict:
        with self._lock:
            self._token = ""
            self._filepath = None
            srv = self._server
            self._server = None
            self._port = 0
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        return {"ok": True}


# ============================================================================
# 3. STUDIO AUDIO REMIX EXPORTER (Slowed+Reverb / 8D / Bass / Vocal / Karaoke)
# ============================================================================

REMIX_PRESETS = {
    "slowed": {
        "suffix": " [Slowed]",
        "label": "Slowed + Reverb",
        "filter": "asetrate=44100*0.86,aresample=44100,bass=g=2.5:f=95,treble=g=-2:f=8500,aecho=0.82:0.88:55|88:0.32|0.22,alimiter=limit=0.95",
    },
    "8d": {
        "suffix": " [8D]",
        "label": "8D محيطي",
        "filter": "apulsator=hz=0.14:width=1:offset_l=0:offset_r=0.5,bass=g=3:f=95,aecho=0.85:0.88:32:0.18,alimiter=limit=0.95",
    },
    "bass": {
        "suffix": " [Bass]",
        "label": "تضخيم Bass",
        "filter": "bass=g=9.5:f=95:w=0.6,treble=g=1.5:f=8500,alimiter=limit=0.95",
    },
    "vocal": {
        "suffix": " [نقاء]",
        "label": "نقاء الصوت",
        "filter": "equalizer=f=2800:t=q:w=1.1:g=5.5,treble=g=4:f=8500,bass=g=-2:f=95,alimiter=limit=0.95",
    },
    "karaoke": {
        "suffix": " [كاريوكي]",
        "label": "كاريوكي بدون مغنّي",
        "filter": (
            "aformat=channel_layouts=stereo,asplit=2[m][b];"
            "[m]pan=stereo|c0=c0-c1|c1=c1-c0,highpass=f=150[side];"
            "[b]lowpass=f=150,volume=0.65[low];"
            "[side][low]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95"
        ),
    },
}


def export_audio_remix_file(filepath: str, mood: str, ffmpeg_path: str) -> dict:
    """Bake the chosen studio DSP mood into a brand-new 320k MP3 file next to the source."""
    source = Path(str(filepath or "")).resolve()
    if not source.is_file():
        return {"ok": False, "error": "الملف الصوتي غير موجود على الجهاز"}

    mood_key = str(mood or "").strip().lower()
    if mood_key not in REMIX_PRESETS:
        return {"ok": False, "error": "اختر فلتر صوتي أولاً (Slowed أو 8D أو Bass أو نقاء أو كاريوكي)"}

    preset = REMIX_PRESETS[mood_key]
    stem = source.stem
    for p in REMIX_PRESETS.values():
        if stem.endswith(p["suffix"]):
            stem = stem[:-len(p["suffix"])].strip() or "SDN_Remix"

    out_path = source.parent / f"{stem}{preset['suffix']}.mp3"
    idx = 1
    while out_path.exists():
        out_path = source.parent / f"{stem}{preset['suffix']}_{idx}.mp3"
        idx += 1

    af = preset["filter"]
    cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

    def _run(keep_cover: bool):
        cmd = [ffmpeg_path, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source)]
        if keep_cover:
            cmd += ["-map", "0:a:0", "-map", "0:v:0?", "-c:v", "copy", "-filter:a", af]
        else:
            cmd += ["-vn", "-filter:a", af]
        cmd += ["-c:a", "libmp3lame", "-b:a", "320k", "-id3v2_version", "3", str(out_path)]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            creationflags=cflags,
        )

    proc = _run(keep_cover=True)
    if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass
        proc = _run(keep_cover=False)

    if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass
        detail = (proc.stderr or proc.stdout or "FFmpeg failed").strip()
        return {"ok": False, "error": f"تعذر حفظ الريمكس: {detail[:180]}"}

    return {
        "ok": True,
        "mood": mood_key,
        "label": preset["label"],
        "output_path": str(out_path),
        "filename": out_path.name,
        "size_bytes": out_path.stat().st_size,
        "size_label": _fmt_bytes(out_path.stat().st_size),
    }


# ============================================================================
# 4. AUTO-DJ CONTINUOUS MIXTAPE BUILDER (FFmpeg acrossfade chain)
# ============================================================================

def _sanitize_filename(name: str, fallback: str = "SDN_Mixtape") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(name or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)[:85].strip(" .")
    return cleaned or fallback


def build_continuous_mixtape(
    filepaths: List[str],
    output_dir: str,
    mixtape_name: str,
    crossfade_sec: float,
    ffmpeg_path: str,
) -> dict:
    """Merge 2..30 local audio tracks into one seamless DJ crossfade MP3 file."""
    valid_paths: List[Path] = []
    for fp in (filepaths or [])[:30]:
        try:
            p = Path(str(fp)).resolve()
            if p.is_file():
                valid_paths.append(p)
        except Exception:
            continue

    if len(valid_paths) < 2:
        return {"ok": False, "error": "يرجى اختيار أغنيتين على الأقل لإنشاء الميكس"}

    try:
        fade_d = max(1.0, min(10.0, float(crossfade_sec or 5.0)))
    except (TypeError, ValueError):
        fade_d = 5.0

    dest_dir = Path(str(output_dir or valid_paths[0].parent)).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _sanitize_filename(mixtape_name, "ميكس AuraMedia DJ")
    out_path = dest_dir / f"{safe_name}.mp3"
    idx = 1
    while out_path.exists():
        out_path = dest_dir / f"{safe_name} ({idx}).mp3"
        idx += 1

    cmd = [ffmpeg_path, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    for p in valid_paths:
        cmd += ["-i", str(p)]

    # Normalize every input to 44.1kHz stereo float, then chain acrossfade smoothly
    filter_parts: List[str] = []
    for i in range(len(valid_paths)):
        filter_parts.append(
            f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]"
        )

    prev = "a0"
    for i in range(1, len(valid_paths)):
        nxt = f"m{i}"
        filter_parts.append(f"[{prev}][a{i}]acrossfade=d={fade_d:.1f}:c1=tri:c2=tri[{nxt}]")
        prev = nxt

    filter_complex = ";".join(filter_parts)
    cmd += [
        "-filter_complex", filter_complex,
        "-map", f"[{prev}]",
        "-c:a", "libmp3lame",
        "-b:a", "320k",
        "-id3v2_version", "3",
        str(out_path),
    ]

    cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
            creationflags=cflags,
        )
    except subprocess.TimeoutExpired:
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass
        return {"ok": False, "error": "انتهت مهلة دمج الميكس — جرّب عدداً أقل من الأغاني"}

    if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass
        detail = (proc.stderr or proc.stdout or "FFmpeg mixtape failed").strip()
        return {"ok": False, "error": f"تعذر دمج الميكس: {detail[:180]}"}

    return {
        "ok": True,
        "output_path": str(out_path),
        "filename": out_path.name,
        "track_count": len(valid_paths),
        "crossfade_sec": fade_d,
        "size_bytes": out_path.stat().st_size,
        "size_label": _fmt_bytes(out_path.stat().st_size),
    }


# ============================================================================
# 5. LYRIC-TO-TRACK SEARCH (LRCLIB + iTunes 30s Preview & Cover Enrichment)
# ============================================================================

def _http_json(url: str, user_agent: str, timeout: float = 6.0):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": user_agent, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if getattr(resp, "status", 200) != 200:
            return None
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _extract_lyric_snippet(lyrics_text: str, query: str) -> str:
    """Find the most relevant lyric line matching the user's searched phrase."""
    if not lyrics_text:
        return ""
    clean_lines = [
        re.sub(r"^\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]\s*", "", ln).strip()
        for ln in lyrics_text.splitlines()
    ]
    clean_lines = [ln for ln in clean_lines if len(ln) >= 3]
    if not clean_lines:
        return ""
    q_words = [w for w in re.split(r"\s+", query.strip().lower()) if len(w) >= 2]
    best_line = clean_lines[0]
    best_hits = -1
    for ln in clean_lines:
        low = ln.lower()
        hits = sum(1 for w in q_words if w in low)
        if hits > best_hits:
            best_hits = hits
            best_line = ln
            if hits == len(q_words) and hits > 0:
                break
    return best_line[:110]


def _lookup_itunes_preview(term: str, user_agent: str) -> Optional[dict]:
    try:
        url = "https://itunes.apple.com/search?" + urllib.parse.urlencode({
            "term": term,
            "media": "music",
            "entity": "song",
            "limit": 3,
        })
        data = _http_json(url, user_agent, timeout=4.5)
        results = (data or {}).get("results") or []
        for item in results:
            if item.get("previewUrl"):
                art = str(item.get("artworkUrl100") or "").replace("100x100bb", "300x300bb")
                return {
                    "preview_url": item.get("previewUrl", ""),
                    "artwork": art,
                    "track_name": item.get("trackName", ""),
                    "artist_name": item.get("artistName", ""),
                    "duration": round(float(item.get("trackTimeMillis") or 0) / 1000.0, 1),
                }
    except Exception:
        return None
    return None


def _norm_arabic_latin(text: str) -> str:
    s = str(text or "").strip().lower()
    s = re.sub(r"[\u064b-\u065f\u0670\u0640]+", "", s)
    s = re.sub(r"[أإآ]", "ا", s)
    s = s.replace("ة", "ه").replace("ى", "ي")
    s = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", s)
    s = re.sub(
        r"\b(?:official|audio|video|clip|single|lyric|lyrics|remix|hd|hq|4k|mp3|feat|ft|music|full|"
        r"اغنيه|اغنية|مهرجان|فيديو|كليب|كلمات|حصريا|الاصليه|الأصلية|بدون|موسيقى|موال)\b",
        " ",
        s,
    )
    s = re.sub(r"[^\w\u0600-\u06ff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _core_title_key(title: str) -> str:
    """Normalize a song title down to its primary part before '|' or ' - ' for accurate cross-source dedup."""
    raw = str(title or "").split("|")[0]
    norm = _norm_arabic_latin(raw)
    return norm


def _artist_tokens(artist: str) -> set:
    s = _norm_arabic_latin(artist)
    s = re.sub(r"\b(?:feat|ft|and|with|vs|x|و|topic|vevo|official|channel)\b", " ", s)
    s = re.sub(r"([a-z])و\b", r"\1 ", s)
    return {w for w in s.split() if len(w) >= 2}


def _is_same_song(a: dict, b: dict) -> bool:
    if a.get("video_id") and b.get("video_id") and a["video_id"] == b["video_id"]:
        return True
    if a.get("preview_url") and b.get("preview_url") and a["preview_url"] == b["preview_url"]:
        return True

    ta = _core_title_key(a.get("title", ""))
    tb = _core_title_key(b.get("title", ""))
    if not ta or not tb:
        return False

    da = int(a.get("duration") or 0)
    db = int(b.get("duration") or 0)
    close_dur = (da > 0 and db > 0 and abs(da - db) <= 7)

    exact_title = (ta == tb)
    # Catch prefix/subset titles like "عدت الايام خدتني" vs "عدت الايام خدتني موال حزين"
    shorter, longer = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    subset_title = (len(shorter) >= 7 and shorter in longer)

    if not exact_title and not subset_title:
        return False

    tok_a = _artist_tokens(a.get("artist", ""))
    tok_b = _artist_tokens(b.get("artist", ""))
    shared_artist = bool(tok_a and tok_b and (tok_a & tok_b))

    if exact_title:
        # Exact normalized title + either overlapping artist OR close duration (handles Arabic vs English artist spelling!)
        if shared_artist or close_dur:
            return True
        sa = _norm_arabic_latin(a.get("snippet", ""))
        sb = _norm_arabic_latin(b.get("snippet", ""))
        if sa and sb and len(sa) >= 6 and (sa == sb or sa in sb or sb in sa):
            return True
        # Same exact title when one source has generic/empty artist
        if not tok_a or not tok_b:
            return True
    elif subset_title and (close_dur or shared_artist):
        return True

    return False


def _merge_best_track(existing: dict, incoming: dict) -> dict:
    def _rank(it: dict) -> int:
        return (
            (5 if it.get("has_synced") else 0)
            + (4 if it.get("preview_url") else 0)
            + (3 if it.get("youtube_url") else 0)
            + (2 if it.get("artwork") else 0)
            + (1 if it.get("snippet") else 0)
        )
    winner, donor = (incoming, existing) if _rank(incoming) > _rank(existing) else (existing, incoming)
    merged = dict(winner)
    for k in ("synced_lyrics", "plain_lyrics", "preview_url", "youtube_url", "video_id", "artwork", "snippet", "album", "views_label"):
        if not merged.get(k) and donor.get(k):
            merged[k] = donor[k]
    merged["has_synced"] = bool(merged.get("synced_lyrics"))
    if not merged.get("duration") and donor.get("duration"):
        merged["duration"] = donor["duration"]
    # Prefer cleaner Arabic/non-glued artist name when donor has cleaner punctuation
    if "و" in str(merged.get("artist", "")) and re.search(r"[A-Za-z]و", str(merged.get("artist", ""))) and donor.get("artist"):
        merged["artist"] = donor["artist"]
    return merged


def _dedupe_tracks(items: List[dict]) -> List[dict]:
    unique: List[dict] = []
    for cand in items:
        matched_idx = -1
        for i, prev in enumerate(unique):
            if _is_same_song(prev, cand):
                matched_idx = i
                break
        if matched_idx >= 0:
            unique[matched_idx] = _merge_best_track(unique[matched_idx], cand)
        else:
            unique.append(cand)
    return unique


def _fmt_views(count) -> str:
    try:
        n = int(count or 0)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M مشاهدة"
    if n >= 1_000:
        return f"{n // 1_000}K مشاهدة"
    return f"{n} مشاهدة"


def _search_youtube_fast(query: str, max_results: int = 16) -> List[dict]:
    """Fast flat YouTube search via yt-dlp (~1.2s) so rare Arabic classics & full artist catalogs always appear."""
    results: List[dict] = []
    try:
        import yt_dlp
        opts = {
            "extract_flat": "in_playlist",
            "skip_download": True,
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": 8,
            "ignoreerrors": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
        entries = (info or {}).get("entries") or []
        for ent in entries:
            if not isinstance(ent, dict):
                continue
            vid = str(ent.get("id") or "").strip()
            title = str(ent.get("title") or "").strip()
            if not vid or not title:
                continue
            dur = int(round(float(ent.get("duration") or 0)))
            # Skip ultra-long podcasts/livestreams (>20 min) or empty shorts (<25s)
            if dur > 1200 or (0 < dur < 25):
                continue
            artist = str(ent.get("channel") or ent.get("uploader") or "YouTube").strip()
            artist = re.sub(r"\s*-\s*Topic$", "", artist, flags=re.IGNORECASE).strip()
            thumb = ""
            thumbs = ent.get("thumbnails")
            if isinstance(thumbs, list) and thumbs:
                thumb = str(thumbs[-1].get("url") or "")
            if not thumb:
                thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            views_lbl = _fmt_views(ent.get("view_count"))
            yt_url = f"https://www.youtube.com/watch?v={vid}"
            results.append({
                "id": f"yt_{vid}",
                "video_id": vid,
                "youtube_url": yt_url,
                "title": title,
                "artist": artist or "YouTube",
                "album": "",
                "duration": dur,
                "snippet": views_lbl,
                "views_label": views_lbl,
                "synced_lyrics": "",
                "plain_lyrics": "",
                "has_synced": False,
                "preview_url": "",
                "artwork": thumb,
                "search_query": title,
                "source": "YouTube",
            })
    except Exception:
        pass
    return results


def _search_itunes_catalog(query: str, mode: str, user_agent: str, limit: int = 35) -> List[dict]:
    """Fetch iTunes songs (and full artist discography via official Artist ID lookup in artist mode)."""
    out: List[dict] = []

    def _parse_song(item: dict) -> Optional[dict]:
        if item.get("wrapperType") not in (None, "track") or item.get("kind") not in (None, "song"):
            return None
        t_name = str(item.get("trackName") or "").strip()
        a_name = str(item.get("artistName") or "").strip()
        if not t_name:
            return None
        art = str(item.get("artworkUrl100") or "").replace("100x100bb", "300x300bb")
        return {
            "id": f"it_{item.get('trackId', len(out))}",
            "video_id": "",
            "youtube_url": "",
            "title": t_name,
            "artist": a_name or "فنان غير معروف",
            "album": str(item.get("collectionName") or "").strip(),
            "duration": int(round(float(item.get("trackTimeMillis") or 0) / 1000.0)),
            "snippet": str(item.get("collectionName") or ""),
            "views_label": "",
            "synced_lyrics": "",
            "plain_lyrics": "",
            "has_synced": False,
            "preview_url": str(item.get("previewUrl") or ""),
            "artwork": art,
            "search_query": f"{a_name} - {t_name}" if a_name else t_name,
            "source": "iTunes",
        }

    # In artist mode (or when query looks like an artist name), look up official Artist ID for complete discography!
    if mode == "artist":
        try:
            a_url = "https://itunes.apple.com/search?" + urllib.parse.urlencode({
                "term": query,
                "media": "music",
                "entity": "musicArtist",
                "limit": 3,
            })
            a_data = _http_json(a_url, user_agent, timeout=5.5)
            q_norm = _norm_arabic_latin(query)
            best_artist_id = None
            for a_item in (a_data or {}).get("results") or []:
                aid = a_item.get("artistId")
                aname = _norm_arabic_latin(a_item.get("artistName", ""))
                if aid and (q_norm in aname or aname in q_norm or best_artist_id is None):
                    best_artist_id = aid
                    if q_norm in aname or aname in q_norm:
                        break
            if best_artist_id:
                lk_url = "https://itunes.apple.com/lookup?" + urllib.parse.urlencode({
                    "id": best_artist_id,
                    "entity": "song",
                    "limit": min(80, max(40, limit)),
                })
                lk_data = _http_json(lk_url, user_agent, timeout=6.5)
                for item in (lk_data or {}).get("results") or []:
                    parsed = _parse_song(item)
                    if parsed:
                        out.append(parsed)
        except Exception:
            pass

    # Standard iTunes song search (fills in Arabic transliterations, singles, or general mode)
    try:
        it_url = "https://itunes.apple.com/search?" + urllib.parse.urlencode({
            "term": query,
            "media": "music",
            "entity": "song",
            "limit": min(50, max(20, limit)),
        })
        data = _http_json(it_url, user_agent, timeout=5.5)
        for item in (data or {}).get("results") or []:
            parsed = _parse_song(item)
            if parsed:
                out.append(parsed)
    except Exception:
        pass
    return out


def _search_lrclib_tracks(query: str, user_agent: str, limit: int = 16) -> List[dict]:
    out: List[dict] = []
    try:
        lrc_url = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"q": query})
        items = _http_json(lrc_url, user_agent, timeout=6.0)
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                t_name = str(item.get("trackName") or "").strip()
                a_name = str(item.get("artistName") or "").strip()
                if not t_name:
                    continue
                synced = str(item.get("syncedLyrics") or "").strip()
                plain = str(item.get("plainLyrics") or "").strip()
                snippet = _extract_lyric_snippet(synced or plain, query)
                out.append({
                    "id": f"lrc_{item.get('id', len(out))}",
                    "video_id": "",
                    "youtube_url": "",
                    "title": t_name,
                    "artist": a_name or "فنان غير معروف",
                    "album": str(item.get("albumName") or "").strip(),
                    "duration": int(round(float(item.get("duration") or 0))),
                    "snippet": snippet,
                    "views_label": "",
                    "synced_lyrics": synced,
                    "plain_lyrics": plain,
                    "has_synced": bool(synced),
                    "preview_url": "",
                    "artwork": "",
                    "search_query": f"{a_name} - {t_name}" if a_name else t_name,
                    "source": "LRCLIB",
                })
                if len(out) >= limit:
                    break
    except Exception:
        pass
    return out


def resolve_youtube_preview_url(youtube_url: str) -> dict:
    """Resolve a direct playable audio stream URL for a YouTube track on demand for live preview."""
    url = str(youtube_url or "").strip()
    if not url or not re.match(r"^https?://", url, flags=re.IGNORECASE):
        return {"ok": False, "error": "رابط غير صالح"}
    try:
        import yt_dlp
        opts = {
            "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "socket_timeout": 10,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        stream_url = str((info or {}).get("url") or "").strip()
        if not stream_url:
            return {"ok": False, "error": "تعذر جلب رابط المعاينة الصوتية"}
        return {"ok": True, "preview_url": stream_url}
    except Exception as e:
        return {"ok": False, "error": f"تعذر تجهيز المعاينة: {e}"}


def search_tracks_by_lyrics(query: str, app_version: str = "1.0.156", mode: str = "all", limit: int = 35) -> dict:
    """Triple-source parallel search (LRCLIB + iTunes Catalog + YouTube Fast Search) with strict deduplication."""
    q = str(query or "").strip()
    if len(q) < 2:
        return {"ok": True, "results": [], "message": "اكتب اسم أغنية أو جملة منها أو اسم الفنان للبحث"}

    search_mode = "artist" if str(mode or "").strip().lower() == "artist" else "all"
    max_cap = max(10, min(60, int(limit or (55 if search_mode == "artist" else 30))))
    ua = f"SDN-Downloader-Ultra/{app_version}"

    yt_query = f"{q} اغاني" if search_mode == "artist" else q
    yt_count = 28 if search_mode == "artist" else 16
    it_count = 55 if search_mode == "artist" else 22
    lrc_count = 20 if search_mode == "artist" else 14

    lrc_hits: List[dict] = []
    it_hits: List[dict] = []
    yt_hits: List[dict] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        f_lrc = pool.submit(_search_lrclib_tracks, q, ua, lrc_count)
        f_it = pool.submit(_search_itunes_catalog, q, search_mode, ua, it_count)
        f_yt = pool.submit(_search_youtube_fast, yt_query, yt_count)
        try:
            lrc_hits = f_lrc.result(timeout=8)
        except Exception:
            lrc_hits = []
        try:
            it_hits = f_it.result(timeout=8)
        except Exception:
            it_hits = []
        try:
            yt_hits = f_yt.result(timeout=12)
        except Exception:
            yt_hits = []

    # Merge order:
    # - In "artist" mode: full official iTunes discography first, enriched with LRCLIB lyrics & YouTube catalog
    # - In "all" mode: LRCLIB lyric matches + YouTube rare/popular hits + iTunes studio releases
    if search_mode == "artist":
        combined = _dedupe_tracks(it_hits + lrc_hits + yt_hits)
    else:
        # Interleave LRCLIB & YouTube so both lyric-line matches AND YouTube-only classics (e.g. موالي تيم مادو) surface at the top!
        interleaved: List[dict] = []
        max_len = max(len(lrc_hits), len(yt_hits), len(it_hits))
        for i in range(max_len):
            if i < len(lrc_hits):
                interleaved.append(lrc_hits[i])
            if i < len(yt_hits):
                interleaved.append(yt_hits[i])
            if i < len(it_hits):
                interleaved.append(it_hits[i])
        combined = _dedupe_tracks(interleaved)

    # Enrich top few LRCLIB-only hits missing a preview/artwork via iTunes in parallel
    need_enrich = [c for c in combined[:8] if not c.get("preview_url") and not c.get("youtube_url")]
    if need_enrich:
        def _enrich(entry: dict):
            hit = _lookup_itunes_preview(entry["search_query"], ua)
            if hit:
                entry["preview_url"] = hit.get("preview_url", "")
                if not entry.get("artwork"):
                    entry["artwork"] = hit.get("artwork", "")
                if not entry["duration"] and hit.get("duration"):
                    entry["duration"] = int(round(hit["duration"]))

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(_enrich, need_enrich))
        combined = _dedupe_tracks(combined)

    # Light relevance boost: exact query match in title/artist/snippet floats cleanly upward
    q_norm = _norm_arabic_latin(q)
    q_words = [w for w in q_norm.split() if len(w) >= 2]

    def _score_relevance(item: dict) -> float:
        t_n = _norm_arabic_latin(item.get("title", ""))
        a_n = _norm_arabic_latin(item.get("artist", ""))
        s_n = _norm_arabic_latin(item.get("snippet", ""))
        sc = 0.0
        if search_mode == "artist":
            if q_norm and q_norm in a_n:
                sc += 30.0
            elif q_words and all(w in a_n for w in q_words):
                sc += 24.0
            if item.get("preview_url"):
                sc += 4.0
            if item.get("has_synced"):
                sc += 3.0
        else:
            if q_norm and (q_norm == t_n or q_norm in t_n):
                sc += 28.0
            elif q_words and all(w in (t_n + " " + a_n) for w in q_words):
                sc += 20.0
            elif q_words and any(w in s_n for w in q_words):
                sc += 14.0
            if item.get("has_synced"):
                sc += 5.0
            if item.get("preview_url"):
                sc += 3.0
            if item.get("youtube_url"):
                sc += 2.0
        return sc

    combined.sort(key=_score_relevance, reverse=True)
    final_results = combined[:max_cap]

    return {
        "ok": True,
        "query": q,
        "mode": search_mode,
        "total": len(final_results),
        "results": final_results,
        "message": "" if final_results else "لم نعثر على أغنية مطابقة — جرّب كلمة أخرى أو اسم الفنان.",
    }
