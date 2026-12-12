"""Gemini image generation with a reference face (same fictional character in every scene).

Safe by design: it stops by itself when the key has no image quota (free keys often
show 'limit: 0'), and it never makes more than MAX_GEMINI_IMAGES images per run,
because on a billing-enabled key each image costs a few cents.
"""
import base64
import io

import requests
from PIL import Image

import config

_state = {"disabled": False, "made": 0}
_portraits = {}


def _model():
    return getattr(config, "GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")


def available():
    return (
        bool(config.GEMINI_API_KEY)
        and getattr(config, "USE_GEMINI_IMAGES", True)
        and not _state["disabled"]
        and _state["made"] < getattr(config, "MAX_GEMINI_IMAGES", 20)
    )


def _ratio(size):
    if size[0] == size[1]:
        return "1:1"
    return "9:16" if size[1] > size[0] else "16:9"


def _b64(path):
    img = Image.open(path).convert("RGB")
    img.thumbnail((768, 768))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


def generate(prompt, out_path, size, refs=()):
    """Return out_path on success, None on any failure."""
    if not available():
        return None
    parts = [{"text": prompt}]
    for ref in refs:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": _b64(ref)}})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{_model()}:generateContent"
    headers = {"x-goog-api-key": config.GEMINI_API_KEY, "Content-Type": "application/json"}
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseModalities": ["TEXT", "IMAGE"],
            "imageConfig": {"aspectRatio": _ratio(size)},
        },
    }
    try:
        r = requests.post(url, headers=headers, json=body, timeout=120)
        if r.status_code == 400:  # maybe imageConfig not accepted: retry without it
            body["generationConfig"].pop("imageConfig", None)
            r = requests.post(url, headers=headers, json=body, timeout=120)
    except Exception as e:
        print(f"Gemini image request failed: {e}")
        return None

    if r.status_code != 200:
        text = r.text[:300].replace("\n", " ")
        print(f"Gemini image status {r.status_code}: {text}")
        if r.status_code in (403, 404) or (r.status_code == 429 and "limit: 0" in r.text):
            _state["disabled"] = True
            print("Gemini images not available on this key: using other image sources")
        elif r.status_code == 429:
            _state["disabled"] = True  # daily quota used up
            print("Gemini image quota used up for now")
        return None

    try:
        for cand in r.json().get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                data = (part.get("inlineData") or part.get("inline_data") or {}).get("data")
                if data:
                    img = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
                    img.save(out_path, quality=92)
                    _state["made"] += 1
                    return out_path
    except Exception as e:
        print(f"Gemini image could not be read: {e}")
    print("Gemini returned no image")
    return None


def portrait(name, look, folder):
    """One fixed face per character, made once and reused as the reference."""
    if name in _portraits:
        return _portraits[name]
    path = folder / f"portrait_{abs(hash(name)) % 100000}.jpg"
    prompt = (
        f"Photorealistic cinematic portrait of a fictional person: {look}. "
        "Face clearly visible, neutral serious expression, plain dark background, "
        "soft dramatic lighting, shoulders up, no text, no watermark."
    )
    result = generate(prompt, path, (1024, 1024))
    _portraits[name] = result
    return result
