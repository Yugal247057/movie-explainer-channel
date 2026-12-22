import hashlib
import math
import os
import random
import time
import urllib.parse

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageStat

import config
import coverr
import gemini_image

STYLE = (
    ", cinematic still, dark moody noir lighting, shallow depth of field, "
    "35mm film look, highly detailed, no text, no watermark"
)
FACE_HIDE = ", face hidden in shadow or turned away from the camera, no face close-up"

_used_video_ids = set()
_used_photo_ids = set()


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
def get_pixabay_clip(query, need_seconds, out_path):
    if not config.PIXABAY_API_KEY:
        return None
    try:
        r = requests.get(
            "https://pixabay.com/api/videos/",
            params={
                "key": config.PIXABAY_API_KEY,
                "q": query,
                "per_page": 20,
                "safesearch": "true",
            },
            timeout=60,
        )
        r.raise_for_status()
        # top results are the most relevant ones: shuffle only among them
        hits = r.json().get("hits", [])[:12]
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
        print(f"Stock clip failed for '{query}': {e}")
    return None


def get_stock_photo(query, size, out_path):
    """Backup when the AI image server fails: a real photo, darkened to match."""
    if not config.PIXABAY_API_KEY:
        return None
    try:
        r = requests.get(
            "https://pixabay.com/api/",
            params={
                "key": config.PIXABAY_API_KEY,
                "q": query,
                "image_type": "photo",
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
            img = Image.open(out_path).convert("RGB")
            img = ImageEnhance.Brightness(img).enhance(0.72)
            img = ImageEnhance.Contrast(img).enhance(1.2)
            img.save(out_path, quality=92)
            _used_photo_ids.add(hit["id"])
            return out_path
    except Exception as e:
        print(f"Stock photo failed for '{query}': {e}")
    return None


def get_stock_clip(query, need_seconds, out_path, prefer_coverr=False, vertical=False):
    """Coverr and Pixabay take turns (Coverr has a small hourly limit)."""
    order = [
        lambda: coverr.search_video(query, need_seconds, out_path, vertical),
        lambda: get_pixabay_clip(query, need_seconds, out_path),
    ]
    if not prefer_coverr:
        order.reverse()
    for source in order:
        if source():
            return out_path
    return None


# ---------------------------------------------------------------- AI images
# The free Pollinations server allows only about 1 image per 15 seconds per IP and
# answers 402 beyond that. So: keep the gap, obey Retry-After, and if the server
# keeps refusing, switch to stock photos for the rest of the run (no hour-long waits).
AI_MIN_GAP = 15
_ai_state = {"last_call": 0.0, "fails": 0, "disabled": False, "made": 0}


def _ai_request(prompt, size, seed):
    full = urllib.parse.quote(prompt + STYLE)
    key = os.getenv("POLLINATIONS_API_KEY", "")
    if key:  # optional: own key from enter.pollinations.ai (no waiting gap)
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
                    break  # long wait asked: do not block the whole run
                time.sleep(delay + 1)
        except Exception as e:
            print(f"AI image attempt {attempt + 1} failed: {e}")
        seed = random.randint(1, 1_000_000)

    _ai_state["fails"] += 1
    if _ai_state["fails"] >= 4:
        _ai_state["disabled"] = True
        print("AI image server keeps refusing: using stock photos for the rest of this run")
    return None


def make_placeholder(size, out_path):
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(size[1]):
        shade = int(8 + 30 * y / size[1])
        draw.line([(0, y), (size[0], y)], fill=(shade, shade, shade + 10))
    img.save(out_path)
    return out_path


# ---------------------------------------------------------------- thumbnail
def _score_image(path):
    """Prefer images with strong contrast and a dark-but-not-black mood."""
    img = Image.open(path).convert("L").resize((160, 90))
    stat = ImageStat.Stat(img)
    return stat.stddev[0] - abs(stat.mean[0] - 85) * 0.6


def make_thumbnail_background(script, out_path=None):
    out_path = out_path or (config.ASSETS_DIR / "thumbnail_bg.jpg")
    base = script.get("thumbnail_prompt", "dark cinematic detective mystery scene")
    prompt = (
        base
        + ", cinematic movie poster style, vibrant teal and orange colour grading, "
        "glowing neon rim light, volumetric fog, one strong subject on the right "
        "third, empty dark space on the left, ultra detailed, high contrast"
    )
    best, best_score = None, -1e9
    for i in range(3):
        cand = config.ASSETS_DIR / f"thumbnail_cand_{i}.jpg"
        if get_ai_image(prompt + FACE_HIDE, (1280, 720), cand, tries=3):
            score = _score_image(cand)
            print(f"Thumbnail candidate {i + 1} score: {score:.1f}")
            if score > best_score:
                best, best_score = cand, score
    if best is None:
        cand = config.ASSETS_DIR / "thumbnail_photo.jpg"
        for q in ("dark mystery night", "dark city night", "foggy forest night"):
            if get_stock_photo(q, (1280, 720), cand):
                best = cand
                break
    if best is None:
        return make_placeholder((1280, 720), out_path)
    Image.open(best).convert("RGB").save(out_path, quality=92)
    return out_path


# ------------------------------------------------------------- main builder
def _beats_of(seg):
    """New scripts have beats; old scripts get one beat for the whole segment."""
    if seg.get("beats"):
        return seg["beats"]
    return [
        {
            "text": seg["narration"],
            "stock_queries": seg.get("stock_queries") or ["dark corridor"],
            "image_prompts": seg.get("image_prompts") or ["dark noir city alley"],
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
        "same face, hair, age and clothes. Create this cinematic film still: "
        f"{prompt}. Medium shot, dark moody noir lighting, photorealistic, "
        "no text, no watermark."
    )
    return gemini_image.generate(text, img_path, size, refs)


def build_visuals(script, voice_data, kind="long"):
    size = config.SIZE_SHORT if kind == "short" else config.SIZE_LONG
    folder = config.ASSETS_DIR / f"visuals_{kind}"
    folder.mkdir(parents=True, exist_ok=True)
    vertical = size[1] > size[0]
    ratio = getattr(config, "CLIP_RATIO", 0.8)

    looks = {
        c["name"]: c["look"]
        for c in script.get("characters", [])
        if c.get("name") and c.get("look")
    }

    scenes = []
    counter = 0
    stock_n = 0
    last_good = None  # (media_type, path) of the last real visual

    for seg, vd in zip(script["segments"], voice_data):
        beats = _beats_of(seg)
        weights = [max(1, len(b["text"])) for b in beats]
        total_w = sum(weights)
        t = vd["start"]

        for beat, w in zip(beats, weights):
            beat_dur = vd["duration"] * w / total_w
            count = max(1, round(beat_dur / config.SCENE_SECONDS))
            each = beat_dur / count
            stock_queries = beat["stock_queries"]
            image_prompts = beat["image_prompts"]
            names = [n for n in beat.get("characters_in_scene", []) if n in looks]

            for k in range(count):
                use_stock = (
                    math.floor((counter + 1) * ratio) > math.floor(counter * ratio)
                )
                if names:
                    use_stock = False  # stock footage cannot show our character

                path = None
                media_type = None
                source = ""

                if use_stock:
                    clip_path = folder / f"scene_{counter:03d}.mp4"
                    queries = [
                        stock_queries[k % len(stock_queries)],
                        stock_queries[(k + 1) % len(stock_queries)],
                    ]
                    for q in dict.fromkeys(queries):
                        if get_stock_clip(
                            q, each, clip_path,
                            prefer_coverr=(stock_n % 2 == 0), vertical=vertical,
                        ):
                            path, media_type, source = clip_path, "video", "stock clip"
                            break
                    stock_n += 1

                if path is None:
                    img_path = folder / f"scene_{counter:03d}.jpg"
                    prompt = image_prompts[k % len(image_prompts)]
                    seed = None

                    if names:
                        if _face_scene(prompt, names, looks, size, img_path):
                            path, media_type, source = img_path, "image", "gemini face"
                        else:
                            prompt += ", " + "; ".join(looks[n] for n in names) + FACE_HIDE
                            seed = _seed_for(names[0])

                    if path is None and get_ai_image(prompt, size, img_path, seed=seed):
                        path, media_type, source = img_path, "image", "ai image"
                    if path is None:
                        # AI servers busy: use a real photo about the same thing
                        q = stock_queries[k % len(stock_queries)]
                        if get_stock_photo(q, size, img_path):
                            path, media_type, source = img_path, "image", "photo"

                if path is None and last_good:
                    # never show a blank screen: reuse the last good visual
                    media_type, path = last_good
                    source = "reused"
                if path is None:
                    img_path = folder / f"scene_{counter:03d}.jpg"
                    path = make_placeholder(size, img_path)
                    media_type, source = "image", "placeholder"
                else:
                    last_good = (media_type, path)

                scenes.append(
                    {
                        "type": media_type,
                        "path": str(path),
                        "start": t,
                        "duration": each,
                    }
                )
                t += each
                counter += 1
                print(f"Scene {counter}: {media_type} ({source})")

    clips = sum(1 for sc in scenes if sc["type"] == "video")
    print(f"Visuals done: {clips} video clips out of {len(scenes)} scenes")
    return scenes
