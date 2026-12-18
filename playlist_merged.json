import json
import os
import re
import urllib.request
import urllib.error
import ssl

PLAYLIST_FILE = "playlist_merged.json"

SOURCES = [
    "https://raw.githubusercontent.com/apistech/project/refs/heads/main/IndihomeTV.m3u",
    "https://raw.githubusercontent.com/dhasap/dhanytv/main/dhanytv.m3u",
    "https://raw.githubusercontent.com/bang-joe/update/main/Playlist",
]

# Daftar URL/domain sampah atau video dummy yang WAJIB diabaikan
BLACKLIST_KEYWORDS = [
    "files.catbox.moe",
    "scx9sh.mp4",
    ".mp4",  # Hindari video statis mp4 menggantikan live TV (m3u8/mpd)
]

# Domain yang sering geo-block di server GitHub (jangan dianggap mati / jangan ditimpa)
PROTECTED_DOMAINS = [
    "live.cnbcindonesia.com",
    "video.detik.com",
    "cloudfront.net",
    "rctiplus.id",
    "dens.tv",
    "transvision.co.id",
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
            if method == "HEAD" and e.code in (400, 403, 405):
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

            # Abaikan link dummy/blacklist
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


def main():
    if not os.path.exists(PLAYLIST_FILE):
        print(f"[ERROR] File {PLAYLIST_FILE} tidak ditemukan.")
        return

    with open(PLAYLIST_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    drm_list = data.get("drm", [])
    drm_lookup = {
        (d.get("drm_type", ""), d.get("drm_key", "")): d.get("drm_id", "")
        for d in drm_list
    }
    channels = data.get("channels", [])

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

    updated_count = 0

    for ch in channels:
        name = ch.get("name", "")
        norm = normalize_name(name)
        current_url = ch.get("stream_url", "")
        current_ua = ch.get("user_agent", "")
        current_ref = ch.get("referer", "")

        # Jangan sentuh URL dari domain yang dilindungi (kecuali link tersebut blacklist)
        if not is_blacklisted(current_url) and is_protected(current_url):
            continue

        # Jika stream_url saat ini bukan blacklist dan masih aktif, lewati
        if not is_blacklisted(current_url) and is_url_alive(current_url, current_ua, current_ref):
            continue

        print(f"[CEK] {name} -> {current_url}")

        candidates = source_pool.get(norm, [])
        found_replacement = None

        for cand in candidates:
            if cand["stream_url"] == current_url or is_blacklisted(cand["stream_url"]):
                continue
            if is_url_alive(cand["stream_url"], cand["user_agent"], cand["referer"]):
                found_replacement = cand
                break

        if found_replacement:
            new_drm_id = get_or_create_drm_id(
                drm_list,
                drm_lookup,
                found_replacement["drm_type"],
                found_replacement["drm_key"],
            )

            ch["stream_url"] = found_replacement["stream_url"]
            if found_replacement["user_agent"]:
                ch["user_agent"] = found_replacement["user_agent"]
            ch["referer"] = found_replacement["referer"]
            ch["headers"] = found_replacement["headers"]
            ch["drm_id"] = new_drm_id
            if not ch.get("logo_url") and found_replacement["logo_url"]:
                ch["logo_url"] = found_replacement["logo_url"]

            updated_count += 1
            print(f"  [UPDATE] Diganti dengan -> {found_replacement['stream_url']}")
        else:
            # Jika tidak ada pengganti baru, coba promosi dari backup_streams jika ada yang bukan blacklist
            backups = ch.get("backup_streams", [])
            valid_backup = next(
                (b for b in backups if not is_blacklisted(b.get("stream_url", ""))),
                None,
            )
            if is_blacklisted(current_url) and valid_backup:
                ch["stream_url"] = valid_backup["stream_url"]
                ch["user_agent"] = valid_backup.get("user_agent", current_ua)
                ch["referer"] = valid_backup.get("referer", "")
                ch["headers"] = valid_backup.get("headers", "")
                ch["drm_id"] = valid_backup.get("drm_id", "")
                updated_count += 1
                print(f"  [FALLBACK] Dipindah dari backup -> {ch['stream_url']}")
            else:
                print(f"  [GAGAL] Tidak menemukan pengganti yang hidup untuk {name}")

    data["drm"] = drm_list
    data["channels"] = channels

    if updated_count > 0:
        with open(PLAYLIST_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        print(f"[SELESAI] {updated_count} channel berhasil diperbarui.")
    else:
        print("[SELESAI] Tidak ada perubahan URL yang perlu disimpan.")


if __name__ == "__main__":
    main()
