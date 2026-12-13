import bisect
import glob
import os
import random
import re
import subprocess

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont, features
from moviepy.editor import (
    AudioFileClip,
    CompositeAudioClip,
    CompositeVideoClip,
    VideoClip,
    VideoFileClip,
    afx,
    concatenate_audioclips,
    concatenate_videoclips,
    vfx,
)

import config

GROUP_SIZE = 8  # scenes rendered together before joining

DEVANAGARI_FONT_PATTERNS = [
    "/usr/share/fonts/**/NotoSansDevanagari-Bold.ttf",
    "/usr/share/fonts/**/NotoSansDevanagari*Bold*.ttf",
    "/usr/share/fonts/**/NotoSansDevanagari*.ttf",
    "/usr/share/fonts/**/*Devanagari*.ttf",
    "/usr/share/fonts/**/Lohit-Devanagari.ttf",
]
LATIN_FONT_PATTERNS = [
    "/usr/share/fonts/**/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/**/LiberationSans-Bold.ttf",
    "/usr/share/fonts/**/NotoSans-Bold.ttf",
    "/usr/share/fonts/**/*Bold*.ttf",
]

_open_clips = []


def _find_font(patterns, what):
    for pattern in patterns:
        found = sorted(glob.glob(pattern, recursive=True))
        if found:
            return found[0]
    raise RuntimeError(
        f"No {what} font found. In the GitHub workflow install fonts: "
        "sudo apt-get install -y fonts-noto-core fonts-dejavu-core libraqm0"
    )


# ---------------------------------------------------------------- subtitles
class Subtitles:
    def __init__(self, voice_data, size, kind):
        self.W = size[0]
        self.is_short = kind == "short"
        self.H = int(size[1] * (0.16 if self.is_short else 0.2))
        self.y = int(size[1] * 0.68) if self.is_short else size[1] - self.H - 30
        self.font_size = 64 if self.is_short else 54
        self.font_path = _find_font(DEVANAGARI_FONT_PATTERNS, "Devanagari")
        self._fonts = {}
        if not features.check("raqm"):
            print("WARNING: Raqm not available, Hindi conjuncts may look broken. "
                  "Install libraqm0 in the workflow.")
        chunk_size = 3 if self.is_short else 4
        self.states = self._build_states(voice_data, chunk_size)
        self.starts = [s[0] for s in self.states]
        self._cache_idx = None
        self._cache_val = None

    @staticmethod
    def _build_states(voice_data, chunk_size):
        states = []
        for vd in voice_data:
            words = vd["text"].split()
            if not words:
                continue
            weights = [len(w) + 1 for w in words]
            total = sum(weights)
            t = vd["start"]
            times = []
            for w in weights:
                d = vd["duration"] * w / total
                times.append((t, t + d))
                t += d
            for c in range(0, len(words), chunk_size):
                chunk = words[c:c + chunk_size]
                for j in range(len(chunk)):
                    s, e = times[c + j]
                    states.append((s, e, chunk, j))
        return states

    def _font(self, size):
        if size not in self._fonts:
            self._fonts[size] = ImageFont.truetype(self.font_path, size)
        return self._fonts[size]

    def _render(self, chunk, hi):
        img = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        size = self.font_size
        while True:
            font = self._font(size)
            space = font.getlength(" ")
            widths = [font.getlength(w) for w in chunk]
            total = sum(widths) + space * (len(chunk) - 1)
            if total <= self.W * 0.92 or size <= 28:
                break
            size -= 4
        x = (self.W - total) / 2
        for i, word in enumerate(chunk):
            color = (255, 214, 0, 255) if i == hi else (255, 255, 255, 255)
            draw.text(
                (x, self.H / 2),
                word,
                font=font,
                fill=color,
                anchor="lm",
                stroke_width=4,
                stroke_fill=(0, 0, 0, 255),
            )
            x += widths[i] + space
        return np.array(img)

    def _get(self, t):
        idx = bisect.bisect_right(self.starts, t) - 1
        if idx < 0 or t >= self.states[idx][1]:
            idx = -1
        if idx != self._cache_idx:
            if idx == -1:
                arr = np.zeros((self.H, self.W, 4), dtype=np.uint8)
            else:
                _, _, chunk, hi = self.states[idx]
                arr = self._render(chunk, hi)
            self._cache_idx = idx
            self._cache_val = (arr[:, :, :3], arr[:, :, 3] / 255.0)
        return self._cache_val

    def clip(self, offset, duration):
        rgb = VideoClip(lambda t: self._get(t + offset)[0], duration=duration)
        mask = VideoClip(
            lambda t: self._get(t + offset)[1], ismask=True, duration=duration
        )
        return rgb.set_mask(mask).set_position(("center", self.y))


# ------------------------------------------------------------------ scenes
def _fit_video(path, size, duration):
    W, H = size
    clip = VideoFileClip(path, audio=False)
    _open_clips.append(clip)
    scale = max(W / clip.w, H / clip.h) * 1.01
    clip = clip.resize(scale)
    clip = clip.fx(
        vfx.crop, x_center=clip.w / 2, y_center=clip.h / 2, width=W, height=H
    )
    if clip.duration >= duration:
        start = random.uniform(0, clip.duration - duration)
        clip = clip.subclip(start, start + duration)
    else:
        clip = clip.fx(vfx.loop, duration=duration)
    return clip.set_duration(duration)


def _image_clip(path, size, duration):
    W, H = size
    zoom = 1.15
    big_w, big_h = int(W * zoom), int(H * zoom)
    img = Image.open(path).convert("RGB")
    scale = max(big_w / img.width, big_h / img.height)
    img = img.resize(
        (int(img.width * scale) + 1, int(img.height * scale) + 1), Image.LANCZOS
    )
    left = (img.width - big_w) // 2
    top = (img.height - big_h) // 2
    arr = np.array(img.crop((left, top, left + big_w, top + big_h)))
    dx, dy = big_w - W, big_h - H
    x0, y0, x1, y1 = random.choice([(0, 0, 1, 1), (1, 1, 0, 0), (0, 1, 1, 0), (1, 0, 0, 1)])

    def make_frame(t):
        p = min(max(t / duration, 0.0), 1.0)
        x = int(dx * (x0 + (x1 - x0) * p))
        y = int(dy * (y0 + (y1 - y0) * p))
        return arr[y:y + H, x:x + W]

    return VideoClip(make_frame, duration=duration)


def _scene_clip_raw(scene, size, frames):
    duration = frames / config.FPS
    if scene["type"] == "video":
        try:
            return _fit_video(scene["path"], size, duration)
        except Exception as e:
            print(f"Video scene failed, using dark frame: {e}")
            from visuals import make_placeholder
            fallback = make_placeholder(size, config.ASSETS_DIR / "fallback.jpg")
            return _image_clip(str(fallback), size, duration)
    return _image_clip(scene["path"], size, duration)


_grade_cache = {}


def _grade_fn(size):
    """Same cinematic look on every scene: cool tint, contrast, vignette, film grain."""
    if size in _grade_cache:
        return _grade_cache[size]
    W, H = size
    xs = np.linspace(-1, 1, W, dtype=np.float32)[None, :]
    ys = np.linspace(-1, 1, H, dtype=np.float32)[:, None]
    vig = (1 - 0.38 * np.clip(xs ** 2 + ys ** 2, 0, 1.6) / 1.6)[..., None]
    rng = np.random.default_rng(7)

    def grade(frame):
        f = frame.astype(np.float32)
        lum = f.mean(axis=2, keepdims=True)
        f = lum + (f - lum) * 0.88
        f = (f - 128.0) * 1.08 + 128.0
        f[..., 0] *= 0.97
        f[..., 2] *= 1.04
        f *= vig
        f += rng.standard_normal((H, W, 1), dtype=np.float32) * 3.0
        return np.clip(f, 0, 255).astype(np.uint8)

    _grade_cache[size] = grade
    return grade


def _scene_clip(scene, size, frames):
    return _scene_clip_raw(scene, size, frames).fl_image(_grade_fn(size))


def _close_open_clips():
    for c in _open_clips:
        try:
            c.close()
        except Exception:
            pass
    _open_clips.clear()


# ------------------------------------------------------------------- audio
def _pick_music(mood=""):
    files = []
    for ext in ("*.mp3", "*.wav", "*.m4a"):
        files += glob.glob(str(config.MUSIC_DIR / ext))
    if not files:
        return None
    mood = (mood or "").strip().lower()
    matched = [f for f in files if mood and mood in os.path.basename(f).lower()]
    if matched:
        print(f"Music matched to mood '{mood}'")
    return random.choice(matched or files)


def _decode_mono(path, fps):
    cmd = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(path),
        "-f", "s16le", "-ac", "1", "-ar", str(fps), "-",
    ]
    out = subprocess.run(cmd, capture_output=True).stdout
    return np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0


def _music_for(mood):
    """Mood-matched Coverr track first; own tracks only if their file name fits the mood."""
    try:
        import coverr
        path = coverr.fetch_music(mood or "suspense", config.ASSETS_DIR)
        if path:
            return str(path)
    except Exception as e:
        print(f"Coverr music failed: {e}")
    files = []
    for ext in ("*.mp3", "*.wav", "*.m4a"):
        files += glob.glob(str(config.MUSIC_DIR / ext))
    m = (mood or "").lower()
    matched = [f for f in files if m and m in os.path.basename(f).lower()]
    if matched:
        return random.choice(matched)
    print("No fitting music found: video will have no music (better than wrong music)")
    return None


def _gain_curve(voice_data, total):
    """Music gain over time: low while the voice speaks, higher in pauses."""
    low = getattr(config, "MUSIC_VOLUME_LOW", 0.07)
    high = getattr(config, "MUSIC_VOLUME_HIGH", 0.22)
    fps = 22050
    parts = [_decode_mono(vd["audio"], fps) for vd in voice_data]
    arr = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
    win = int(fps * 0.05)
    n = len(arr) // win
    if n < 2:
        return np.array([0.0, max(total, 1.0)]), np.array([low, low])
    rms = np.sqrt((arr[: n * win].reshape(n, win) ** 2).mean(axis=1))
    thr = max(0.005, 0.12 * np.percentile(rms, 90))
    speaking = (rms > thr).astype(float)
    smooth = np.convolve(speaking, np.ones(12) / 12, mode="same")
    smooth = np.clip(smooth * 1.6, 0.0, 1.0)
    gain = high + (low - high) * smooth
    times = (np.arange(n) + 0.5) * 0.05
    return times, gain


def _build_audio(voice_data, total, mix_path, mood=""):
    voice = concatenate_audioclips([AudioFileClip(v["audio"]) for v in voice_data])
    audio = voice
    music_file = _music_for(mood)
    if music_file:
        print(f"Background music: {music_file}")
        music = AudioFileClip(music_file)
        if music.duration > total * 1.3:
            start = random.uniform(0, music.duration - total - 1)
            music = music.subclip(start, start + total)
        else:
            music = music.fx(afx.audio_loop, duration=total)
        times, gain = _gain_curve(voice_data, total)

        def duck(get_frame, t):
            g = np.interp(t, times, gain) * np.clip(np.asarray(t) / 2.0, 0.0, 1.0)
            frame = get_frame(t)
            if np.ndim(t) == 0:
                return frame * g
            return frame * g[:, None]

        music = music.fl(duck, keep_duration=True)
        audio = CompositeAudioClip([voice, music])
    else:
        print("No music found in music/ folder, continuing without music")
    audio = audio.set_duration(total).fx(afx.audio_fadeout, 1.5)
    audio.write_audiofile(
        str(mix_path), fps=44100, codec="aac", bitrate="192k", logger=None
    )


# ------------------------------------------------------------------- video
def make_video(scenes, voice_data, kind="long", mood=""):
    size = config.SIZE_SHORT if kind == "short" else config.SIZE_LONG
    fps = config.FPS
    temp = (config.OUTPUT_DIR / f"temp_{kind}").resolve()
    temp.mkdir(parents=True, exist_ok=True)

    total = voice_data[-1]["start"] + voice_data[-1]["duration"]
    mix_path = temp / "mix.m4a"
    print("Mixing audio...")
    _build_audio(voice_data, total, mix_path, mood)

    # frame-exact scene lengths so video and voice stay in sync
    bounds = []
    prev = 0
    for sc in scenes:
        end = round((sc["start"] + sc["duration"]) * fps)
        n = max(1, end - prev)
        bounds.append((prev, n))
        prev += n

    subs = Subtitles(voice_data, size, kind)
    group_files = []

    for g, i in enumerate(range(0, len(scenes), GROUP_SIZE)):
        group = scenes[i:i + GROUP_SIZE]
        gb = bounds[i:i + GROUP_SIZE]
        clips = [_scene_clip(sc, size, n) for sc, (_, n) in zip(group, gb)]
        base = concatenate_videoclips(clips, method="chain")
        group_frames = sum(n for _, n in gb)
        offset = gb[0][0] / fps
        comp = CompositeVideoClip(
            [base, subs.clip(offset, base.duration)], size=size
        ).set_duration((group_frames - 0.5) / fps)

        path = temp / f"group_{g:03d}.mp4"
        comp.write_videofile(
            str(path),
            fps=fps,
            codec="libx264",
            audio=False,
            preset="veryfast",
            threads=4,
            ffmpeg_params=["-pix_fmt", "yuv420p", "-crf", "23"],
            logger=None,
        )
        group_files.append(path)
        _close_open_clips()
        print(f"Rendered part {g + 1} of {(len(scenes) + GROUP_SIZE - 1) // GROUP_SIZE}")

    list_file = temp / "concat.txt"
    list_file.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in group_files), encoding="utf-8"
    )
    final = (config.OUTPUT_DIR / f"video_{kind}.mp4").resolve()
    cmd = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-y",
        "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-i", str(mix_path),
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        str(final),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError("ffmpeg join failed:\n" + result.stderr[-1500:])
    print(f"Video ready: {final}")
    return str(final)


# --------------------------------------------------------------- thumbnail
def _fit_lines(draw, text, font_path, max_w, max_lines, sizes):
    lines, font, size = [], None, sizes[-1]
    for size in sizes:
        font = ImageFont.truetype(font_path, size)
        lines, line = [], ""
        for word in text.split():
            test = (line + " " + word).strip()
            if draw.textlength(test, font=font) <= max_w:
                line = test
            else:
                if line:
                    lines.append(line)
                line = word
        if line:
            lines.append(line)
        if len(lines) <= max_lines and all(
            draw.textlength(l, font=font) <= max_w for l in lines
        ):
            return lines, font, size
    return lines[:max_lines], font, size


def _glow_text(img, xy, text, font, fill, glow, stroke=8, blur=14):
    """Text with a coloured glow, a thick black outline and a soft shadow."""
    from PIL import ImageFilter
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(
        xy, text, font=font, fill=glow + (255,),
        stroke_width=stroke + 8, stroke_fill=glow + (255,),
    )
    layer = layer.filter(ImageFilter.GaussianBlur(blur))
    img = Image.alpha_composite(img.convert("RGBA"), layer)
    d = ImageDraw.Draw(img)
    d.text((xy[0] + 5, xy[1] + 7), text, font=font, fill=(0, 0, 0, 255),
           stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
    d.text(xy, text, font=font, fill=fill + (255,),
           stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
    return img


def make_thumbnail(script, out_path=None):
    """Colourful cinematic thumbnail with a big Hindi hook."""
    from PIL import ImageEnhance, ImageFilter
    from visuals import make_thumbnail_background

    out_path = out_path or (config.OUTPUT_DIR / "thumbnail.jpg")
    bg_path = make_thumbnail_background(script)
    img = Image.open(bg_path).convert("RGB").resize((1280, 720), Image.LANCZOS)

    # --- colour grade: teal shadows, orange highlights, strong contrast and colour
    arr = np.array(img).astype(np.float32)
    lum = arr.mean(axis=2, keepdims=True) / 255.0
    arr += (1 - lum) * np.array([-14, 10, 30], dtype=np.float32)
    arr += lum * np.array([34, 10, -22], dtype=np.float32)
    img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8"))
    img = ImageEnhance.Color(img).enhance(1.45)
    img = ImageEnhance.Contrast(img).enhance(1.28)
    img = ImageEnhance.Brightness(img).enhance(1.08)

    # --- bloom: bright parts glow
    glow = img.filter(ImageFilter.GaussianBlur(22))
    img = Image.blend(img, Image.fromarray(
        np.clip(np.array(img).astype(np.float32) + np.array(glow).astype(np.float32) * 0.35, 0, 255).astype("uint8")
    ), 0.6)

    # --- coloured light: red/orange from the bottom right, cool blue from the top
    xs = np.linspace(0, 1, 1280, dtype=np.float32)[None, :]
    ys = np.linspace(0, 1, 720, dtype=np.float32)[:, None]
    warm = np.clip(1 - np.sqrt((xs - 0.95) ** 2 * 1.3 + (ys - 1.0) ** 2), 0, 1) ** 1.6
    cool = np.clip(1 - np.sqrt((xs - 0.55) ** 2 + (ys - 0.0) ** 2 * 1.5), 0, 1) ** 1.8
    arr = np.array(img).astype(np.float32)
    arr += warm[..., None] * np.array([170, 60, 10], dtype=np.float32)
    arr += cool[..., None] * np.array([10, 50, 110], dtype=np.float32)

    # --- soft dark gradient on the left (for text) and vignette
    left = np.clip(1 - xs / 0.62, 0, 1) ** 1.4
    vig = np.clip(((xs - 0.5) ** 2 * 1.5 + (ys - 0.5) ** 2 * 2.0) * 1.1, 0, 1)
    alpha = np.clip(left * 0.62 + vig * 0.5, 0, 0.8)
    arr = arr * (1 - alpha[..., None])
    img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).convert("RGBA")

    draw = ImageDraw.Draw(img)
    latin = _find_font(LATIN_FONT_PATTERNS, "Latin bold")
    try:
        deva = _find_font(DEVANAGARI_FONT_PATTERNS, "Devanagari")
    except RuntimeError:
        deva = None

    # --- movie name (top left, red box with yellow edge)
    movie = re.sub(r"\s*\(.*?\)\s*", " ", script.get("movie", "")).strip().upper()
    name_font = ImageFont.truetype(latin, 44)
    while draw.textlength(movie, font=name_font) > 640 and name_font.size > 26:
        name_font = ImageFont.truetype(latin, name_font.size - 4)
    tw = draw.textlength(movie, font=name_font)
    draw.rectangle([46, 46, 54 + tw + 44, 54 + name_font.size + 26],
                   fill=(210, 20, 20), outline=(255, 214, 0), width=4)
    draw.text((72, 62), movie, font=name_font, fill=(255, 255, 255))

    # --- big hook: Hindi if we have it, English otherwise
    hook_hi = (script.get("thumbnail_hook_hi") or "").strip()
    if hook_hi and deva and re.search(r"[\u0900-\u097F]", hook_hi):
        hook, hook_font_path, sizes = hook_hi, deva, (170, 150, 132, 116, 100, 88)
    else:
        hook = (script.get("thumbnail_hook") or "STORY EXPLAINED").upper()
        hook_font_path, sizes = latin, (130, 112, 96, 84, 72)
    lines, font, size = _fit_lines(draw, hook, hook_font_path, 740, 3, sizes)
    step = int(size * 1.18)
    y = 360 - (step * len(lines)) // 2 + 20
    for i, line in enumerate(lines):
        last = i == len(lines) - 1
        fill = (255, 226, 20) if last else (255, 255, 255)
        glow = (255, 60, 0) if last else (255, 30, 30)
        img = _glow_text(img, (60, y), line, font, fill, glow)
        y += step
    draw = ImageDraw.Draw(img)

    # --- bottom red ribbon: "full story + ending"
    draw.polygon([(0, 632), (760, 632), (810, 720), (0, 720)], fill=(205, 16, 16))
    draw.polygon([(0, 624), (770, 624), (778, 634), (0, 634)], fill=(255, 214, 0))
    if deva:
        rib = ImageFont.truetype(deva, 50)
        draw.text((56, 646), "पूरी कहानी + एंडिंग", font=rib, fill=(255, 255, 255),
                  stroke_width=2, stroke_fill=(90, 0, 0))
    else:
        rib = ImageFont.truetype(latin, 40)
        draw.text((56, 656), "FULL STORY + ENDING", font=rib, fill=(255, 255, 255))

    # --- channel tag (top right) and a bright frame
    tag = ImageFont.truetype(latin, 28)
    label = "DETECTIVE CINEMA"
    lw = draw.textlength(label, font=tag)
    draw.rectangle([1280 - lw - 74, 46, 1234, 92], fill=(0, 0, 0, 170))
    draw.text((1280 - lw - 54, 54), label, font=tag, fill=(255, 214, 0))
    draw.rectangle([4, 4, 1275, 715], outline=(255, 214, 0), width=6)

    img.convert("RGB").save(out_path, quality=93)
    print(f"Thumbnail ready: {out_path}")
    return str(out_path)
