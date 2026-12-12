"""Coverr: free stock videos and royalty-free music (one API key for both).

Free plan = 50 calls per hour, so every call is counted and capped:
videos get 40 calls, music gets 8. Search results are cached, so one search
gives several different clips for the same query.
"""
import os
import random

import requests

BASE = "https://api.coverr.co"
BUDGET = {"video": 40, "music": 8}
_calls = {"video": 0, "music": 0}
_state = {"disabled": False}
_used = set()
_cache = {}

GOOD = {
    "suspense": {"dark", "mysterious", "tense", "suspenseful", "suspense", "eerie",
                 "ominous", "moody", "thriller", "dramatic", "intense", "cinematic"},
    "horror": {"dark", "scary", "horror", "eerie", "ominous", "spooky", "tense"},
    "mystery": {"mysterious", "mystery", "dark", "tense", "eerie", "moody", "suspenseful"},
    "action": {"intense", "epic", "powerful", "dramatic", "energetic", "action", "tense"},
    "emotional": {"emotional", "sad", "melancholic", "touching", "dramatic", "sentimental"},
}
BAD = {"happy", "funny", "playful", "upbeat", "quirky", "fun", "cheerful", "romantic",
       "bright", "uplifting", "relaxing", "laid back", "smooth", "peaceful", "dreamy"}
QUERIES = {
    "suspense": ["suspense", "dark", "mystery"],
    "horror": ["horror", "dark", "scary"],
    "mystery": ["mystery", "dark", "suspense"],
    "action": ["action", "intense", "epic"],
    "emotional": ["emotional", "sad", "piano"],
}


def _key():
    return os.getenv("COVERR_API_KEY", "").strip()


def enabled():
    return bool(_key()) and not _state["disabled"]


def _get(path, params, bucket):
    if not enabled() or _calls[bucket] >= BUDGET[bucket]:
        return None
    _calls[bucket] += 1
    try:
        r = requests.get(
            BASE + path,
            params={**params, "api_key": _key()},
            headers={"x-api-key": _key()},
            timeout=60,
        )
    except Exception as e:
        print(f"Coverr request failed: {e}")
        return None
    if r.status_code in (401, 403):
        _state["disabled"] = True
        print("Coverr key rejected (401/403): Coverr switched off for this run")
        return None
    if r.status_code == 429:
        _state["disabled"] = True
        print("Coverr hourly limit reached: Coverr switched off for this run")
        return None
    if r.status_code != 200:
        print(f"Coverr status {r.status_code} for {path}")
        return None
    try:
        return r.json()
    except ValueError:
        return None


def _download(url, path):
    with requests.get(url, stream=True, timeout=240) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1024 * 256):
                f.write(chunk)


# ------------------------------------------------------------------- videos
def search_video(query, need_seconds, out_path, vertical=False):
    if not enabled():
        return None
    if query not in _cache:
        data = _get("/videos", {"query": query, "page_size": 20, "urls": "true"}, "video")
        _cache[query] = (data or {}).get("hits", [])
    hits = [
        h for h in _cache[query]
        if h.get("id") not in _used
        and float(h.get("duration") or 0) >= need_seconds
        and bool(h.get("is_vertical")) == vertical
        and (h.get("max_width") or 0) <= 2600
        and (h.get("urls") or {}).get("mp4")
    ]
    top = hits[:8]
    random.shuffle(top)
    for h in top:
        try:
            _download(h["urls"]["mp4"], out_path)
            _used.add(h["id"])
            return out_path
        except Exception as e:
            print(f"Coverr download failed: {e}")
    return None


# -------------------------------------------------------------------- music
def fetch_music(mood, out_dir):
    """Download one royalty-free track whose Coverr mood tags fit the story."""
    if not enabled():
        return None
    mood = (mood or "suspense").lower()
    if mood not in GOOD:
        mood = "suspense"
    best = None
    for q in QUERIES[mood]:
        data = _get("/audios", {"query": q, "page_size": 30}, "music")
        for h in (data or {}).get("hits", []):
            if h.get("isPremium"):
                continue
            tags = {t.lower() for t in (h.get("moods") or []) + (h.get("genres") or [])}
            score = len(tags & GOOD[mood]) - 3 * len(tags & BAD)
            if score <= 0:
                continue
            rank = (score, min(float(h.get("duration") or 0), 240))
            if best is None or rank > best[0]:
                best = (rank, h)
        if best:
            break
    if not best:
        print("Coverr: no music with a fitting mood found")
        return None

    h = best[1]
    detail = _get(f"/audios/{h['id']}", {}, "music") or h
    urls = detail.get("urls") or {}
    url = urls.get("previewDownload") or urls.get("masterDownload") or urls.get("preview")
    if not url:
        print("Coverr: track has no download url")
        return None
    path = out_dir / f"coverr_music_{mood}.mp3"
    try:
        _download(url, path)
    except Exception as e:
        print(f"Coverr music download failed: {e}")
        return None
    print(f"Coverr music: {h.get('title')} | moods: {h.get('moods')}")
    return path
