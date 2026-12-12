#!/usr/bin/env python3
"""Cek kesehatan channel di JSON hasil merge m3u_to_json_gui.py.

Memeriksa setiap URL (utama + backup_streams) dengan fetch sebagian kecil
respons: HLS diuji sampai ke segmen pertama, DASH diuji sampai manifest,
dan header User-Agent/Referer dari JSON ikut dipakai karena banyak server
IPTV menolak koneksi tanpa header tersebut.

Contoh pemakaian:
  python cek_channel.py playlist_merged.json
  python cek_channel.py playlist_merged.json --timeout 15 --workers 16
  python cek_channel.py playlist_merged.json --prune            # buat JSON bersih
  python cek_channel.py playlist_merged.json --prune --drop-dead
  python cek_channel.py playlist_merged.json --laporan laporan.md --strict

Catatan:
  - Status "MATI" berarti semua URL (utama + cadangan) gagal dijangkau atau
    bukan konten stream. Lisensi DRM tidak diuji (manifest diuji dulu).
  - URL bukan HTTP (rtmp://, rtsp://) dilaporkan "LEWAT" (tidak diuji).
"""

import argparse
import json
import socket
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, urljoin
from urllib.request import Request, urlopen

MAX_BYTES = 131072  # batas unduhan per probe (128 KB)
DEFAULT_UA = "VLC/3.0.20 LibVLC/3.0.20"  # banyak server IPTV hanya izinkan UA pemutar umum


class StreamError(Exception):
    """URL gagal dianggap stream hidup, dengan alasan singkat."""


def parse_headers(headers_field) -> dict:
    if isinstance(headers_field, dict):
        return dict(headers_field)
    if isinstance(headers_field, str) and headers_field.strip():
        try:
            data = json.loads(headers_field)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except (ValueError, TypeError):
            pass
    return {}


def build_headers(meta: dict) -> dict:
    """Susun header HTTP dari entri channel/backup (ua & referer menang)."""
    headers = {"Accept": "*/*", "Connection": "close"}
    headers.update(parse_headers(meta.get("headers")))
    headers["User-Agent"] = (meta.get("user_agent") or "").strip() or DEFAULT_UA
    if (meta.get("referer") or "").strip():
        headers["Referer"] = meta["referer"].strip()
    return headers


def _do_fetch(url: str, headers: dict, timeout: float, ctx: ssl.SSLContext | None = None):
    req = Request(url, headers=headers)
    resp = urlopen(req, timeout=timeout, context=ctx) if ctx else urlopen(req, timeout=timeout)
    code = resp.getcode()
    ctype = resp.headers.get("Content-Type", "") if resp.headers else ""
    data = resp.read(MAX_BYTES)
    resp.close()
    return code, data, ctype


def fetch(url: str, headers: dict, timeout: float):
    """GET sebagian kecil respons. Gagal sertifikat SSL diulang tanpa verifikasi."""
    try:
        return _do_fetch(url, headers, timeout)
    except HTTPError as e:
        raise StreamError(f"HTTP {e.code} {e.reason}") from None
    except URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(reason):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            try:
                return _do_fetch(url, headers, timeout, ctx)
            except (HTTPError, URLError, TimeoutError, ConnectionError, OSError) as e2:
                raise StreamError(f"ssl tidak valid: {e2}") from None
        raise StreamError(f"tidak terjangkau: {reason}") from None
    except (TimeoutError, ConnectionError, OSError) as e:
        raise StreamError(f"tidak terjangkau: {e}") from None


def first_uri(text: str):
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return None


def probe(url: str, headers: dict, timeout: float, depth: int = 0) -> str:
    """Probe satu URL; balikkan detail bila hidup, raise StreamError bila mati."""
    code, data, _ctype = fetch(url, headers, timeout)
    if not data:
        raise StreamError(f"HTTP {code} tapi respons kosong")

    head = data[:256].lstrip().lower()
    if b"<html" in head or b"<!doctype html" in head:
        raise StreamError(f"HTTP {code} tapi isinya halaman HTML (biasanya diblokir/di-redirect portal)")

    text = data.decode("utf-8", errors="replace")
    stripped = text.lstrip()
    if url.lower().endswith(".mpd") or stripped.startswith("<MPD"):
        return f"DASH OK (HTTP {code}, manifest tersedia)"

    is_hls_url = url.lower().endswith((".m3u", ".m3u8"))
    if b"#extm3u" not in data[:256].lower():
        if is_hls_url:
            raise StreamError(f"HTTP {code} tapi URL .m3u8 tidak berisi playlist HLS")
        return f"OK (HTTP {code}, {len(data)} byte respons)"  # direct TS/dll.

    uri = first_uri(text)
    if not uri:
        raise StreamError("playlist HLS ada tapi tidak berisi URI segmen/varian")
    child = urljoin(url, uri)

    if child.lower().endswith((".m3u", ".m3u8")) and depth < 3:
        return probe(child, headers, timeout, depth + 1)  # master -> media -> segmen
    if depth >= 3:
        return f"HLS OK (HTTP {code}, rantai playlist tersedia)"

    code2, data2, _ct2 = fetch(child, headers, timeout)
    if not data2:
        raise StreamError("segmen pertama respons kosong")
    return f"HLS OK (HTTP {code2}, segmen pertama {len(data2)} byte)"


def check_url(url: str, headers: dict, timeout: float):
    scheme = urlparse(url).scheme.lower()
    if scheme not in ("http", "https"):
        return "skip", f"protokol {scheme or '?'} tidak diuji"
    try:
        return "ok", probe(url, headers, timeout)
    except StreamError as e:
        return "dead", str(e)
    except Exception as e:  # jaga-jaga agar satu URL aneh tidak menghentikan semua
        return "dead", f"error tak terduga: {e}"


def channel_entries(ch: dict):
    """Daftar (url, meta) = URL utama + backup, deduplikat berurutan."""
    entries = [(
        (ch.get("stream_url") or "").strip(),
        {"user_agent": ch.get("user_agent"), "referer": ch.get("referer"),
         "headers": ch.get("headers"), "drm_id": ch.get("drm_id")},
    )]
    for b in ch.get("backup_streams") or []:
        url = (b.get("stream_url") or "").strip()
        if url and all(url != e[0] for e in entries):
            entries.append((url, b))
    return entries


def check_channel(ch: dict, timeout: float, full: bool = False) -> dict:
    """full=True mengecek SEMUA URL (dipakai saat --prune agar URL cadangan
    mati ikut diketahui). Default berhenti di URL hidup pertama (cepat)."""
    res = {
        "name": ch.get("name", "?"),
        "category": ch.get("category", ""),
        "status": "dead",
        "first_url": "",
        "alive_url": "",
        "detail": "",
        "drm": ch.get("drm_id", ""),
        "dead_urls": [],
        "alive_meta": None,
    }
    entries = channel_entries(ch)
    res["first_url"] = entries[0][0] if entries else ""
    skip_detail = ""
    for idx, (url, meta) in enumerate(entries):
        if not url:
            continue
        status, detail = check_url(url, build_headers(meta), timeout)
        if status == "ok":
            if not res["alive_url"]:
                res["status"] = "ok" if idx == 0 else "fallback"
                res["alive_url"], res["detail"] = url, detail
                res["alive_meta"] = meta
            if not full:
                return res
            continue
        if status == "dead":
            res["dead_urls"].append((url, detail))
        elif not skip_detail:
            skip_detail = detail  # URL non-HTTP: tidak diuji, lanjut ke cadangan
    if not res["alive_url"]:
        if res["dead_urls"]:
            res["status"], res["detail"] = "dead", res["dead_urls"][0][1]
        elif skip_detail:
            res["status"], res["detail"] = "skip", skip_detail
    return res


def prune_channel(ch: dict, res: dict):
    """Bersihkan URL mati; bila utama mati, promosikan cadangan hidup pertama
    (beserta user_agent/referer/headers/drm-nya sendiri)."""
    if res["status"] not in ("ok", "fallback"):
        return ch  # mati/lewat: biarkan, hanya dilaporkan

    dead = {u for u, _ in res["dead_urls"]}
    backups = [b for b in (ch.get("backup_streams") or []) if b.get("stream_url") not in dead]
    ch = dict(ch)  # jangan mutasi dict asli saat membangun file bersih

    if res["status"] == "fallback" and res["alive_meta"]:
        meta = res["alive_meta"]
        ch = dict(ch)
        ch["stream_url"] = res["alive_url"]
        ch["user_agent"] = meta.get("user_agent", "")
        ch["referer"] = meta.get("referer", "")
        hdrs = parse_headers(meta.get("headers"))
        ch["headers"] = json.dumps(hdrs, ensure_ascii=False) if hdrs else ""
        ch["drm_id"] = meta.get("drm_id", "")
        backups = [b for b in backups if b.get("stream_url") != res["alive_url"]]

    ch["backup_streams"] = backups
    return ch


LABEL = {"ok": "OK      ", "fallback": "CADANGAN", "dead": "MATI    ", "skip": "LEWAT   "}


def write_report(path: Path, src: Path, results: list, checked_at: str) -> None:
    ok = [r for r in results if r["status"] == "ok"]
    fb = [r for r in results if r["status"] == "fallback"]
    dead = [r for r in results if r["status"] == "dead"]
    skip = [r for r in results if r["status"] == "skip"]

    lines = [
        f"# Laporan Cek Channel",
        "",
        f"- Sumber: `{src.name}`",
        f"- Waktu cek: {checked_at}",
        f"- Total channel: {len(results)}  |  Hidup: {len(ok)}  |  "
        f"Cadangan: {len(fb)}  |  Mati: {len(dead)}  |  Tidak diuji: {len(skip)}",
        "",
    ]
    if dead:
        lines += ["## Channel Mati (semua URL gagal)", "",
                  "| Channel | Kategori | URL | Alasan |", "|---|---|---|---|"]
        for r in dead:
            for url, reason in r["dead_urls"]:
                lines.append(f"| {r['name']} | {r['category']} | `{url}` | {reason} |")
        lines.append("")
    if fb:
        lines += ["## URL Utama Mati (masih ada cadangan hidup)", "",
                  "| Channel | Cadangan Hidup | Detail |", "|---|---|---|"]
        for r in fb:
            lines.append(f"| {r['name']} | `{r['alive_url']}` | {r['detail']} |")
        lines.append("")
    if skip:
        lines += ["## Tidak Dapat Diuji", "", "| Channel | URL | Alasan |", "|---|---|---|"]
        for r in skip:
            lines.append(f"| {r['name']} | `{r['first_url']}` | {r['detail']} |")
        lines.append("")
    if not (dead or fb or skip):
        lines += ["Semua channel terjangkau dan kontennya valid. ", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Cek kesehatan channel pada JSON hasil merge M3U.")
    ap.add_argument("json_file", help="file JSON hasil merge (playlist_merged.json)")
    ap.add_argument("--timeout", type=float, default=12.0, help="detik per URL (default 12)")
    ap.add_argument("--workers", type=int, default=12, help="koneksi paralel (default 12)")
    ap.add_argument("--prune", action="store_true", help="tulis JSON bersih tanpa URL mati")
    ap.add_argument("--drop-dead", action="store_true", help="saat --prune: buang channel yang semua URL-nya mati")
    ap.add_argument("--laporan", help="path laporan markdown (default: <file>_laporan.md)")
    ap.add_argument("--strict", action="store_true", help="exit code 1 bila ada channel mati")
    args = ap.parse_args()

    src = Path(args.json_file)
    if not src.exists():
        print(f"[ERROR] File tidak ditemukan: {src}")
        return 2
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except ValueError as e:
        print(f"[ERROR] JSON tidak valid: {e}")
        return 2

    channels = data.get("channels", [])
    drm_types = {d.get("drm_id"): d.get("drm_type", "") for d in data.get("drm", [])}
    print(f"Mengecek {len(channels)} channel ({args.workers} koneksi paralel, timeout {args.timeout:.0f}s)...\n")

    results = [None] * len(channels)
    full = args.prune  # saat prune, semua URL (termasuk cadangan) harus dicek
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(check_channel, ch, args.timeout, full): i for i, ch in enumerate(channels)}
        for fut in as_completed(futures):
            i = futures[fut]
            r = fut.result()
            if r["status"] in ("ok", "fallback") and r.get("drm"):
                r["detail"] += f"  [DRM {drm_types.get(r['drm'], r['drm'])}: lisensi tidak diuji]"
            print(f"[{LABEL[r['status']]}] {r['name']:35} {r['detail'][:90]}")
            results[i] = r

    ok_n = sum(1 for r in results if r["status"] == "ok")
    fb_n = sum(1 for r in results if r["status"] == "fallback")
    dead_n = sum(1 for r in results if r["status"] == "dead")
    skip_n = sum(1 for r in results if r["status"] == "skip")

    checked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_path = Path(args.laporan) if args.laporan else src.with_name(src.stem + "_laporan.md")
    write_report(report_path, src, results, checked_at)

    print(f"\nRingkasan: {ok_n} hidup, {fb_n} pakai cadangan, {dead_n} mati, {skip_n} tidak diuji")
    print(f"Laporan   : {report_path}")

    if args.prune:
        dst = src.with_name(src.stem + "_bersih.json")
        clean_channels = []
        dropped = 0
        for ch, res in zip(channels, results):
            if args.drop_dead and res["status"] == "dead":
                dropped += 1
                continue
            clean_channels.append(prune_channel(ch, res))
        data["channels"] = clean_channels
        dst.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"JSON bersih: {dst}" + (f" ({dropped} channel mati dibuang)" if dropped else ""))

    return 1 if (args.strict and dead_n) else 0


if __name__ == "__main__":
    sys.exit(main())
