import hashlib
import os
import random
import time
import urllib.parse

import requests
from PIL import Image, ImageDraw, ImageStat

import config
import gemini_image

STYLE = (
    ", colorful 2D cartoon storybook illustration for children, bright warm colors, "
    "soft light, friendly expressive faces, no text, no watermark"
)

# used when the script's own words find no cartoon clip
FALLBACK_QUERIES = ["cartoon forest", "cartoon nature", "cartoon animals", "cartoon sky"]

_used_video_ids = set()
_used_photo_ids = set()
_video_search_cache = {}


def _download(url, path):
    with requests.get(url, stream=True, timeout=180) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1024 * 256):
                f.write(chunk)


def _pick_url(videos):
    for quality in ("medium", "small", "tiny"):
        url = videos.get(quality, {}).get("url")
        if url:
            return url
    return None


def _seed_for(name):
    return int(hashlib.md5(name.encode("utf-8")).hexdigest()[:6], 16) % 1_000_000 + 1


# ------------------------------------------------------------ stock sources
def _search_animation(query):
    """Cartoon/animation clips only. Results are cached to stay inside API limits."""
    if query not in _video_search_cache:
        r = requests.get(
            "https://pixabay.com/api/videos/",
            params={
                "key": config.PIXABAY_API_KEY,
                "q": query[:100],
                "video_type": "animation",
                "per_page": 30,
                "safesearch": "true",
            },
            timeout=60,
        )
        r.raise_for_status()
        _video_search_cache[query] = r.json().get("hits", [])
    return _video_search_cache[query]


def get_pixabay_clip(query, need_seconds, out_path):
    if not config.PIXABAY_API_KEY:
        return None
    try:
        hits = _search_animation(query)[:15]
        random.shuffle(hits)
        for hit in hits:
            if hit["id"] in _used_video_ids:
                continue
            if hit.get("duration", 0) < need_seconds:
                continue
            url = _pick_url(hit["videos"])
            if not url:
                continue
            _download(url, out_path)
            _used_video_ids.add(hit["id"])
            return out_path
    except Exception as e:
        print(f"Cartoon clip failed for '{query}': {e}")
    return None


def get_stock_photo(query, size, out_path):
    """Backup when the AI image server fails: a drawing from Pixabay."""
    if not config.PIXABAY_API_KEY:
        return None
    try:
        r = requests.get(
            "https://pixabay.com/api/",
            params={
                "key": config.PIXABAY_API_KEY,
                "q": query[:100],
                "image_type": "illustration",
                "orientation": "vertical" if size[1] > size[0] else "horizontal",
                "per_page": 20,
                "safesearch": "true",
            },
            timeout=60,
        )
        r.raise_for_status()
        hits = r.json().get("hits", [])[:12]
        random.shuffle(hits)
        for hit in hits:
            if hit["id"] in _used_photo_ids:
                continue
            url = hit.get("largeImageURL") or hit.get("webformatURL")
            if not url:
                continue
            _download(url, out_path)
            Image.open(out_path).convert("RGB").save(out_path, quality=92)
            _used_photo_ids.add(hit["id"])
            return out_path
    except Exception as e:
        print(f"Stock drawing failed for '{query}': {e}")
    return None


# ---------------------------------------------------------------- AI images
AI_MIN_GAP = 15
_ai_state = {"last_call": 0.0, "fails": 0, "disabled": False, "made": 0}


def _ai_request(prompt, size, seed):
    full = urllib.parse.quote(prompt + STYLE)
    key = os.getenv("POLLINATIONS_API_KEY", "")
    if key:
        url = (
            f"https://gen.pollinations.ai/image/{full}"
            f"?model=flux&width={size[0]}&height={size[1]}&seed={seed}&nologo=true"
        )
        return url, {"Authorization": f"Bearer {key}"}, True
    url = (
        f"https://image.pollinations.ai/prompt/{full}"
        f"?width={size[0]}&height={size[1]}&nologo=true&seed={seed}"
    )
    return url, {}, False


def get_ai_image(prompt, size, out_path, seed=None, tries=2):
    if _ai_state["disabled"]:
        return None
    if _ai_state["made"] >= getattr(config, "MAX_AI_IMAGES", 70):
        return None
    seed = seed or random.randint(1, 1_000_000)

    for attempt in range(tries):
        url, headers, has_key = _ai_request(prompt, size, seed)
        if not has_key:
            wait = AI_MIN_GAP - (time.time() - _ai_state["last_call"])
            if wait > 0:
                time.sleep(wait)
        _ai_state["last_call"] = time.time()
        try:
            r = requests.get(url, headers=headers, timeout=120)
            ctype = r.headers.get("content-type", "")
            if r.status_code == 200 and ctype.startswith("image"):
                out_path.write_bytes(r.content)
                Image.open(out_path).verify()
                _ai_state["made"] += 1
                _ai_state["fails"] = 0
                return out_path
            print(f"AI image attempt {attempt + 1}: status {r.status_code}")
            if r.status_code in (402, 429, 503):
                try:
                    delay = float(r.headers.get("Retry-After", 20))
                except ValueError:
                    delay = 20
                if delay > 45:
                    break
                time.sleep(delay + 1)
        except Exception as e:
            print(f"AI image attempt {attempt + 1} failed: {e}")
        seed = random.randint(1, 1_000_000)

    _ai_state["fails"] += 1
    if _ai_state["fails"] >= 4:
        _ai_state["disabled"] = True
        print("AI image server keeps refusing: using stock drawings for the rest of this run")
    return None


def make_placeholder(size, out_path):
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(size[1]):
        mix = y / size[1]
        draw.line(
            [(0, y), (size[0], y)],
            fill=(int(120 + 120 * mix), int(190 + 20 * mix), int(240 - 90 * mix)),
        )
    img.save(out_path)
    return out_path


# ---------------------------------------------------------------- thumbnail
def _score_image(path):
    """Prefer bright images with good contrast."""
    img = Image.open(path).convert("L").resize((160, 90))
    stat = ImageStat.Stat(img)
    return stat.stddev[0] - abs(stat.mean[0] - 145) * 0.6


def make_thumbnail_background(script, out_path=None):
    out_path = out_path or (config.ASSETS_DIR / "thumbnail_bg.jpg")
    base = script.get("thumbnail_prompt", "happy animals in a magical forest")
    prompt = (
        base
        + ", one big cute character on the right third, open space on the left, "
        "very bright and cheerful, high contrast"
    )
    best, best_score = None, -1e9
    for i in range(3):
        cand = config.ASSETS_DIR / f"thumbnail_cand_{i}.jpg"
        if get_ai_image(prompt, (1280, 720), cand, tries=3):
            score = _score_image(cand)
            print(f"Thumbnail candidate {i + 1} score: {score:.1f}")
            if score > best_score:
                best, best_score = cand, score
    if best is None:
        cand = config.ASSETS_DIR / "thumbnail_photo.jpg"
        for q in ("cartoon forest animals", "fairy tale", "cartoon nature"):
            if get_stock_photo(q, (1280, 720), cand):
                best = cand
                break
    if best is None:
        return make_placeholder((1280, 720), out_path)
    Image.open(best).convert("RGB").save(out_path, quality=92)
    return out_path


# ------------------------------------------------------------- main builder
def _beats_of(seg):
    if seg.get("beats"):
        return seg["beats"]
    return [
        {
            "text": seg["narration"],
            "stock_queries": seg.get("stock_queries") or ["cartoon forest"],
            "image_prompts": seg.get("image_prompts") or ["a village in a storybook"],
            "characters_in_scene": [],
        }
    ]


def _face_scene(prompt, names, looks, size, img_path):
    """Scene with a character: Gemini image with the character's reference face."""
    if not gemini_image.available():
        return None
    refs = []
    for n in names[:2]:
        p = gemini_image.portrait(n, looks[n], img_path.parent)
        if p:
            refs.append(p)
    if len(refs) < len(names[:2]) or not refs:
        return None
    text = (
        "Keep the exact same fictional character(s) as in the reference image(s): "
        "same face, colors and clothes. Create this children's storybook cartoon "
        f"illustration: {prompt}. Bright warm colors, no text, no watermark."
    )
    return gemini_image.generate(text, img_path, size, refs)


def build_visuals(script, voice_data, kind="long"):
    size = config.SIZE_SHORT if kind == "short" else config.SIZE_LONG
    folder = config.ASSETS_DIR / f"visuals_{kind}"
    folder.mkdir(parents=True, exist_ok=True)

    looks = {
        c["name"]: c["look"]
        for c in script.get("characters", [])
        if c.get("name") and c.get("look")
    }

    scenes = []
    counter = 0
    last_good = None

    for seg, vd in zip(script["segments"], voice_data):
        beats = _beats_of(seg)
        weights = [max(1, len(b["text"])) for b in beats]
        total_w = sum(weights)
        t = vd["start"]

        for beat, w in zip(beats, weights):
            beat_dur = vd["duration"] * w / total_w
            count = max(1, round(beat_dur / config.SCENE_SECONDS))
            each = beat_dur / count
            stock_queries = beat.get("stock_queries") or ["cartoon forest"]
            image_prompts = beat.get("image_prompts") or [beat["text"]]
            names = [n for n in beat.get("characters_in_scene", []) if n in looks]

            for k in range(count):
                path, media_type, source = None, None, ""

                # 1) always try a cartoon video clip first
                clip_path = folder / f"scene_{counter:03d}.mp4"
                queries = [
                    stock_queries[k % len(stock_queries)],
                    stock_queries[(k + 1) % len(stock_queries)],
                    FALLBACK_QUERIES[counter % len(FALLBACK_QUERIES)],
                ]
                for q in dict.fromkeys(queries):
                    if get_pixabay_clip(q, each, clip_path):
                        path, media_type, source = clip_path, "video", "cartoon clip"
                        break

                # 2) only if no clip was found: a picture
                if path is None:
                    img_path = folder / f"scene_{counter:03d}.jpg"
                    prompt = image_prompts[k % len(image_prompts)]
                    seed = None

                    if names:
                        if _face_scene(prompt, names, looks, size, img_path):
                            path, media_type, source = img_path, "image", "gemini face"
                        else:
                            prompt += ", " + "; ".join(looks[n] for n in names)
                            seed = _seed_for(names[0])

                    if path is None and get_ai_image(prompt, size, img_path, seed=seed):
                        path, media_type, source = img_path, "image", "ai image"
                    if path is None:
                        q = stock_queries[k % len(stock_queries)]
                        if get_stock_photo(q, size, img_path):
                            path, media_type, source = img_path, "image", "drawing"

                if path is None and last_good:
                    media_type, path = last_good
                    source = "reused"
                if path is None:
                    img_path = folder / f"scene_{counter:03d}.jpg"
                    path = make_placeholder(size, img_path)
                    media_type, source = "image", "placeholder"
                else:
                    last_good = (media_type, path)

                scenes.append(
                    {"type": media_type, "path": str(path), "start": t, "duration": each}
                )
                t += each
                counter += 1
                print(f"Scene {counter}: {media_type} ({source})")

    clips = sum(1 for sc in scenes if sc["type"] == "video")
    print(f"Visuals done: {clips} video clips out of {len(scenes)} scenes")
    return scenes
