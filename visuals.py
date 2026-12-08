import math
import random
import time
import urllib.parse
import requests
from PIL import Image, ImageDraw
import config

STYLE = ", cinematic, dark moody noir lighting, highly detailed, no text, no watermark"
_used_video_ids = set()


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


def get_stock_clip(query, need_seconds, out_path):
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
        hits = r.json().get("hits", [])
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


def get_ai_image(prompt, size, out_path, seed=None):
    seed = seed or random.randint(1, 1_000_000)
    full = urllib.parse.quote(prompt + STYLE)
    url = (
        f"https://image.pollinations.ai/prompt/{full}"
        f"?width={size[0]}&height={size[1]}&nologo=true&seed={seed}"
    )
    for attempt in range(4):
        try:
            r = requests.get(url, timeout=120)
            ctype = r.headers.get("content-type", "")
            if r.status_code == 200 and ctype.startswith("image"):
                out_path.write_bytes(r.content)
                Image.open(out_path).verify()
                return out_path
            print(f"Image attempt {attempt + 1}: status {r.status_code}")
        except Exception as e:
            print(f"Image attempt {attempt + 1} failed: {e}")
        time.sleep(6 * (attempt + 1))
    return None


def make_placeholder(size, out_path):
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(size[1]):
        shade = int(8 + 30 * y / size[1])
        draw.line([(0, y), (size[0], y)], fill=(shade, shade, shade + 10))
    img.save(out_path)
    return out_path


def make_thumbnail_background(script, out_path=None):
    out_path = out_path or (config.ASSETS_DIR / "thumbnail_bg.jpg")
    prompt = script.get("thumbnail_prompt", "dark cinematic detective mystery scene")
    result = get_ai_image(prompt, (1280, 720), out_path)
    if result is None:
        result = make_placeholder((1280, 720), out_path)
    return result


def build_visuals(script, voice_data, kind="long"):
    size = config.SIZE_SHORT if kind == "short" else config.SIZE_LONG
    folder = config.ASSETS_DIR / f"visuals_{kind}"
    folder.mkdir(parents=True, exist_ok=True)

    scenes = []
    counter = 0

    for seg, vd in zip(script["segments"], voice_data):
        count = max(1, round(vd["duration"] / config.SCENE_SECONDS))
        each = vd["duration"] / count
        stock_queries = seg["stock_queries"]
        image_prompts = seg["image_prompts"]

        for k in range(count):
            start = vd["start"] + k * each
            ratio = config.STOCK_CLIP_RATIO
            use_stock = math.floor((counter + 1) * ratio) > math.floor(counter * ratio)

            path = None
            media_type = None

            if use_stock:
                clip_path = folder / f"scene_{counter:03d}.mp4"
                for q in (
                    stock_queries[k % len(stock_queries)],
                    stock_queries[(k + 1) % len(stock_queries)],
                ):
                    if get_stock_clip(q, each, clip_path):
                        path, media_type = clip_path, "video"
                        break

            if path is None:
                img_path = folder / f"scene_{counter:03d}.jpg"
                prompt = image_prompts[k % len(image_prompts)]
                if get_ai_image(prompt, size, img_path):
                    path = img_path
                else:
                    path = make_placeholder(size, img_path)
                media_type = "image"
                time.sleep(1.5)  # be gentle with the free image server

            scenes.append(
                {
                    "type": media_type,
                    "path": str(path),
                    "start": start,
                    "duration": each,
                }
            )
            counter += 1
            print(f"Scene {counter}: {media_type}")

    return scenes
