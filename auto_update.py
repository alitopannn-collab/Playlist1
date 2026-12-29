import json
import os
import re
import ssl
import urllib.error
import urllib.request

WHITELIST_FILE = "channels_whitelist.json"
OUTPUT_FILE = "playlist_merged.json"

# Urutan prioritas sumber:
# 1. iptv-org Indonesia (paling bersih & bebas link dummy)
# 2. 3 sumber komunitas Indonesia (untuk channel lokal/olahraga/DRM)
SOURCES = [
    "https://raw.githubusercontent.com/warningfm/project/refs/heads/main/vs1.m3u", 
   # "https://raw.githubusercontent.com/bang-joe/update/main/Playlist",
   # "https://raw.githubusercontent.com/apistech/project/refs/heads/main/IndihomeTV.m3u",
   # "https://raw.githubusercontent.com/dhasap/dhanytv/main/dhanytv.m3u",
   # "https://iptv-org.github.io/iptv/countries/id.m3u",
]

# Link dummy/placeholder yang wajib dibuang
BLACKLIST_KEYWORDS = [
    "files.catbox.moe",
    "scx9sh.mp4",
    ".mp4",
]

# Domain Indonesia yang rawan geo-block di server GitHub (jangan dianggap mati)
PROTECTED_DOMAINS = [
    "live.cnbcindonesia.com",
    "video.detik.com",
    "cloudfront.net",
    "rctiplus.id",
    "dens.tv",
    "transvision.co.id",
    "visionplus.id",
]

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE


def is_blacklisted(url: str) -> bool:
    ul = url.lower()
    return any(bad in ul for bad in BLACKLIST_KEYWORDS)


def is_protected(url: str) -> bool:
    ul = url.lower()
    return any(dom in ul for dom in PROTECTED_DOMAINS)


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def fetch_text(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0 Safari/537.36"
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        return resp.read().decode("utf-8-sig", errors="ignore")


def is_url_alive(url: str, ua: str = "", referer: str = "", timeout: int = 6) -> bool:
    if not url or not url.startswith(("http://", "https://")) or is_blacklisted(url):
        return False
    if is_protected(url):
        return True

    headers = {
        "User-Agent": ua or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0 Safari/537.36"
    }
    if referer:
        headers["Referer"] = referer

    for method in ("HEAD", "GET"):
        try:
            req_headers = dict(headers)
            if method == "GET":
                req_headers["Range"] = "bytes=0-1024"
            req = urllib.request.Request(url, headers=req_headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
                if 200 <= resp.status < 400:
                    return True
        except urllib.error.HTTPError as e:
            if e.code in (200, 206, 301, 302, 416):
                return True
            if method == "HEAD" and e.code in (400, 403, 404, 405, 501):
                continue
            return False
        except Exception:
            if method == "HEAD":
                continue
            return False
    return False


def parse_m3u_content(content: str) -> dict:
    candidates = {}
    lines = [line.strip() for line in content.splitlines()]

    cur_name = ""
    cur_logo = ""
    cur_ua = ""
    cur_referer = ""
    cur_headers = {}
    cur_drm_type = ""
    cur_drm_key = ""

    for line in lines:
        if not line or line.upper() == "#EXTM3U":
            continue

        if line.upper().startswith("#EXTINF"):
            cur_ua = ""
            cur_referer = ""
            cur_headers = {}
            cur_drm_type = ""
            cur_drm_key = ""

            logo_match = re.search(
                r'tvg-logo\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s,]+))',
                line,
                re.IGNORECASE,
            )
            cur_logo = (
                (logo_match.group(1) or logo_match.group(2) or logo_match.group(3) or "").strip()
                if logo_match
                else ""
            )

            comma_idx = line.rfind(",")
            if comma_idx != -1:
                cur_name = line[comma_idx + 1:].strip()
            else:
                name_match = re.search(
                    r'tvg-name\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', line, re.IGNORECASE
                )
                cur_name = (
                    (name_match.group(1) or name_match.group(2) or "").strip()
                    if name_match
                    else ""
                )

        elif line.upper().startswith("#EXTVLCOPT:"):
            opt = line[len("#EXTVLCOPT:"):].strip()
            ol = opt.lower()
            if ol.startswith("http-user-agent="):
                cur_ua = opt.split("=", 1)[1].strip()
            elif ol.startswith("http-referrer=") or ol.startswith("http-referer="):
                cur_referer = opt.split("=", 1)[1].strip()
            elif ol.startswith("http-origin="):
                cur_headers["Origin"] = opt.split("=", 1)[1].strip()

        elif line.upper().startswith("#KODIPROP:"):
            prop = line[len("#KODIPROP:"):].strip()
            pl = prop.lower()
            if pl.startswith("inputstream.adaptive.license_type="):
                cur_drm_type = prop.split("=", 1)[1].strip()
            elif pl.startswith("inputstream.adaptive.license_key="):
                cur_drm_key = prop.split("=", 1)[1].strip()
            elif pl.startswith("inputstream.adaptive.stream_headers="):
                hdrs = prop.split("=", 1)[1].strip()
                for param in hdrs.split("&"):
                    if "=" in param:
                        k, v = param.split("=", 1)
                        kl = k.strip().lower()
                        if kl == "user-agent":
                            cur_ua = v.strip()
                        elif kl == "referer":
                            cur_referer = v.strip()
                        else:
                            cur_headers[k.strip()] = v.strip()

        elif not line.startswith("#"):
            raw_url = line
            if "|" in raw_url:
                base_url, pipe_params = raw_url.split("|", 1)
                raw_url = base_url.strip()
                for param in pipe_params.split("&"):
                    if "=" in param:
                        k, v = param.split("=", 1)
                        kl = k.strip().lower()
                        if kl == "user-agent":
                            cur_ua = v.strip()
                        elif kl == "referer":
                            cur_referer = v.strip()
                        else:
                            cur_headers[k.strip()] = v.strip()

            if not raw_url.startswith(("http://", "https://")) or not cur_name:
                continue
            if is_blacklisted(raw_url):
                continue

            key = normalize_name(cur_name)
            candidates.setdefault(key, []).append({
                "name": cur_name,
                "logo_url": cur_logo,
                "stream_url": raw_url,
                "user_agent": cur_ua,
                "referer": cur_referer,
                "headers": json.dumps(cur_headers) if cur_headers else "",
                "drm_type": cur_drm_type,
                "drm_key": cur_drm_key,
            })

            cur_drm_type = ""
            cur_drm_key = ""

    return candidates


def get_or_create_drm_id(drm_list: list, drm_lookup: dict, drm_type: str, drm_key: str) -> str:
    if not drm_type or not drm_key:
        return ""
    pair = (drm_type, drm_key)
    if pair in drm_lookup:
        return drm_lookup[pair]
    drm_id = f"drm_{len(drm_list) + 1}"
    drm_lookup[pair] = drm_id
    drm_list.append({
        "drm_id": drm_id,
        "drm_type": drm_type,
        "drm_key": drm_key,
    })
    return drm_id


def load_existing_playlist(path: str) -> tuple[list, dict]:
    """Muat playlist_merged.json lama jika ada dan valid, agar URL yang masih hidup tidak diganti."""
    if not os.path.exists(path):
        return [], {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return [], {}
        drm_list = data.get("drm", [])
        if not isinstance(drm_list, list):
            drm_list = []
        channels = data.get("channels", [])
        if not isinstance(channels, list):
            channels = []
        existing_map = {
            normalize_name(ch.get("name", "")): ch
            for ch in channels
            if isinstance(ch, dict)
        }
        return drm_list, existing_map
    except Exception:
        return [], {}


def main():
    if not os.path.exists(WHITELIST_FILE):
        print(f"[ERROR] File {WHITELIST_FILE} tidak ditemukan.")
        return

    try:
        with open(WHITELIST_FILE, "r", encoding="utf-8") as f:
            whitelist = json.load(f)
        if not isinstance(whitelist, list):
            raise ValueError("root JSON harus berupa array")
    except (json.JSONDecodeError, OSError, ValueError) as e:
        print(f"[ERROR] Gagal membaca {WHITELIST_FILE}: {e}")
        return

    # Muat data lama sebagai pengaman (Opsi C)
    drm_list, existing_map = load_existing_playlist(OUTPUT_FILE)
    drm_lookup = {
        (d.get("drm_type", ""), d.get("drm_key", "")): d.get("drm_id", "")
        for d in drm_list
    }

    # Unduh sumber sesuai urutan prioritas
    source_pool = {}
    for src_url in SOURCES:
        print(f"[SUMBER] Mengunduh {src_url}...")
        try:
            text = fetch_text(src_url)
            parsed = parse_m3u_content(text)
            for k, items in parsed.items():
                source_pool.setdefault(k, []).extend(items)
        except Exception as e:
            print(f"[WARN] Gagal mengunduh {src_url}: {e}")

    output_channels = []

    for item in whitelist:
        if not isinstance(item, dict):
            print("[WARN] Item whitelist tidak valid, dilewati.")
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            print("[WARN] Channel tanpa nama dilewati.")
            continue
        category = str(item.get("category") or "Lainnya").strip()
        logo = str(item.get("logo_url") or "").strip()
        locked = item.get("locked", False)
        norm = normalize_name(name)

        # 1. Jika channel DIKUNCI -> pakai langsung tanpa dicek/diubah bot
        if locked and item.get("stream_url"):
            output_channels.append({
                "name": name,
                "category": category,
                "logo_url": logo,
                "stream_url": item["stream_url"],
                "user_agent": item.get("user_agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"),
                "referer": item.get("referer", ""),
                "headers": item.get("headers", ""),
                "drm_id": item.get("drm_id", ""),
                "backup_streams": item.get("backup_streams", []),
            })
            print(f"[LOCKED] {name} (dikunci, dilewati bot)")
            continue

        # 2. Jika channel sudah ada di playlist lama dan URL-nya masih hidup / protected -> pertahankan!
        old_ch = existing_map.get(norm)
        if old_ch:
            old_url = old_ch.get("stream_url", "")
            old_ua = old_ch.get("user_agent", "")
            old_ref = old_ch.get("referer", "")
            if old_url and not is_blacklisted(old_url) and is_url_alive(old_url, old_ua, old_ref):
                old_ch["name"] = name
                old_ch["category"] = category
                if logo:
                    old_ch["logo_url"] = logo
                output_channels.append(old_ch)
                print(f"[AMAN] {name} (masih aktif, tidak disentuh)")
                continue

        # 3. Channel baru atau URL lama mati -> cari pengganti dari sumber prioritas
        cands = source_pool.get(norm, [])
        seen_urls = set()
        valid_streams = []

        for c in cands:
            url = c["stream_url"]
            if url in seen_urls or is_blacklisted(url):
                continue
            seen_urls.add(url)

            if is_url_alive(url, c["user_agent"], c["referer"]):
                drm_id = get_or_create_drm_id(drm_list, drm_lookup, c["drm_type"], c["drm_key"])
                valid_streams.append({
                    "stream_url": url,
                    "user_agent": c["user_agent"],
                    "referer": c["referer"],
                    "headers": c["headers"],
                    "drm_id": drm_id,
                    "logo_url": c["logo_url"],
                })
                if len(valid_streams) >= 4:
                    break

        if valid_streams:
            primary = valid_streams[0]
            backups = [
                {
                    "stream_url": b["stream_url"],
                    "user_agent": b["user_agent"],
                    "referer": b["referer"],
                    "headers": b["headers"],
                    "drm_id": b["drm_id"],
                }
                for b in valid_streams[1:]
            ]
            output_channels.append({
                "name": name,
                "category": category,
                "logo_url": logo or primary["logo_url"],
                "stream_url": primary["stream_url"],
                "user_agent": primary["user_agent"],
                "referer": primary["referer"],
                "headers": primary["headers"],
                "drm_id": primary["drm_id"],
                "backup_streams": backups,
            })
            print(f"[UPDATE] {name} -> {primary['stream_url']} (+{len(backups)} backup)")
        else:
            # Jangan hapus channel walaupun belum ketemu pengganti
            if old_ch:
                old_ch["name"] = name
                old_ch["category"] = category
                if logo:
                    old_ch["logo_url"] = logo
                output_channels.append(old_ch)
            elif item.get("stream_url"):
                # Fallback terakhir untuk channel baru: gunakan stream yang tercatat
                # di whitelist agar tidak hilang hanya karena pemeriksaan sumber gagal.
                output_channels.append({
                    "name": name,
                    "category": category,
                    "logo_url": logo,
                    "stream_url": item["stream_url"],
                    "user_agent": item.get("user_agent", ""),
                    "referer": item.get("referer", ""),
                    "headers": item.get("headers", ""),
                    "drm_id": item.get("drm_id", ""),
                    "backup_streams": item.get("backup_streams", []),
                })
            print(f"[GAGAL] Tidak ketemu pengganti aktif untuk: {name} (dipertahankan)")

    result = {
        "drm": drm_list,
        "channels": output_channels,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print(f"[SELESAI] {OUTPUT_FILE} siap dengan {len(output_channels)} channel dan {len(drm_list)} DRM key.")


if __name__ == "__main__":
    main()
