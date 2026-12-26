import os
import re
import time
import json
import hashlib
import subprocess
from typing import List, Dict
from flask import Flask, request, jsonify, send_file
import requests

app = Flask(__name__)

CACHE_DIR = os.getenv("MUSIC_CACHE_DIR", "/tmp/music_cache")
API_KEY = os.getenv("MUSIC_API_KEY", "").strip()
COOKIES_FILE = os.getenv("YTDLP_COOKIES", "cookies.txt")
os.makedirs(CACHE_DIR, exist_ok=True)


def _authorized() -> bool:
    if not API_KEY:
        return True
    auth = request.headers.get("Authorization", "")
    x_key = request.headers.get("X-API-Key", "")
    return auth == f"Bearer {API_KEY}" or x_key == API_KEY


def _safe_id(vid: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", vid or "")[:32]


def _run_yt_search(query: str, limit: int = 5) -> List[Dict]:
    cmd = [
        "yt-dlp",
        f"ytsearch{max(1, min(limit, 8))}:{query}",
        "--dump-json",
        "--flat-playlist",
        "--no-playlist",
        "--no-check-certificates",
    ]
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 32:
        cmd.extend(["--cookies", COOKIES_FILE])

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    results: List[Dict] = []
    base_url = request.host_url.rstrip("/")

    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:
            continue
        vid = _safe_id(str(item.get("id") or ""))
        if not vid:
            continue
        dur_sec = item.get("duration")
        if isinstance(dur_sec, (int, float)) and dur_sec > 0:
            dur_str = f"{int(dur_sec)//60}:{int(dur_sec)%60:02d}"
        else:
            dur_str = str(item.get("duration_string") or "?")
        results.append({
            "id": vid,
            "title": item.get("title") or "Unknown",
            "artist": item.get("channel") or item.get("uploader") or "",
            "duration": dur_str,
            "stream_url": f"{base_url}/stream/{vid}",
        })
    return results


def _ensure_cached_audio(vid: str) -> str:
    cached_path = os.path.join(CACHE_DIR, f"{vid}.m4a")
    if os.path.exists(cached_path) and os.path.getsize(cached_path) > 1024:
        return cached_path

    tmp_path = os.path.join(CACHE_DIR, f"{vid}.part.m4a")
    url = f"https://www.youtube.com/watch?v={vid}"
    cmd = [
        "yt-dlp",
        "-f", "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
        "-o", tmp_path,
        "--no-playlist",
        "--no-check-certificates",
    ]
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 32:
        cmd.extend(["--cookies", COOKIES_FILE])

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode == 0 and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 1024:
        os.replace(tmp_path, cached_path)
        return cached_path

    if os.path.exists(tmp_path):
        os.remove(tmp_path)
    return ""


@app.get("/health")
def health():
    return jsonify({"ok": True, "ts": int(time.time())})


@app.get("/search")
def search():
    if not _authorized():
        return jsonify({"error": "unauthorized"}), 401
    q = (request.args.get("q") or "").strip()
    limit = int(request.args.get("limit") or 5)
    if not q:
        return jsonify({"results": []})

    try:
        results = _run_yt_search(q, limit=limit)
        if results:
            return jsonify({"results": results})
    except Exception as e:
        print(f"[SEARCH YT ERR] {e}")

    try:
        r = requests.get("https://api.deezer.com/search", params={"q": q, "limit": limit}, timeout=10)
        if r.status_code == 200:
            items = []
            for track in r.json().get("data", [])[:limit]:
                preview = track.get("preview")
                if not preview:
                    continue
                tid = hashlib.md5(preview.encode()).hexdigest()[:12]
                items.append({
                    "id": tid,
                    "title": track.get("title") or "Unknown",
                    "artist": (track.get("artist") or {}).get("name") or "",
                    "duration": "0:30",
                    "stream_url": preview,
                })
            return jsonify({"results": items})
    except Exception as e:
        print(f"[SEARCH DZ ERR] {e}")

    return jsonify({"results": []})


@app.get("/stream/<vid>")
def stream(vid: str):
    if not _authorized():
        return jsonify({"error": "unauthorized"}), 401
    safe = _safe_id(vid)
    if not safe:
        return jsonify({"error": "invalid id"}), 400

    path = _ensure_cached_audio(safe)
    if not path:
        return jsonify({"error": "stream unavailable"}), 502

    return send_file(path, mimetype="audio/mp4", as_attachment=False)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port, threaded=True)
