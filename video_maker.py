import bisect
import glob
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


def _scene_clip(scene, size, frames):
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


def _close_open_clips():
    for c in _open_clips:
        try:
            c.close()
        except Exception:
            pass
    _open_clips.clear()


# ------------------------------------------------------------------- audio
def _pick_music():
    files = []
    for ext in ("*.mp3", "*.wav", "*.m4a"):
        files += glob.glob(str(config.MUSIC_DIR / ext))
    return random.choice(files) if files else None


def _build_audio(voice_data, total, mix_path):
    voice = concatenate_audioclips([AudioFileClip(v["audio"]) for v in voice_data])
    audio = voice
    music_file = _pick_music()
    if music_file:
        print(f"Background music: {music_file}")
        music = AudioFileClip(music_file)
        music = music.fx(afx.audio_loop, duration=total).volumex(config.MUSIC_VOLUME)
        audio = CompositeAudioClip([voice, music])
    else:
        print("No music found in music/ folder, continuing without music")
    audio = audio.set_duration(total).fx(afx.audio_fadeout, 1.5)
    audio.write_audiofile(
        str(mix_path), fps=44100, codec="aac", bitrate="192k", logger=None
    )


# ------------------------------------------------------------------- video
def make_video(scenes, voice_data, kind="long"):
    size = config.SIZE_SHORT if kind == "short" else config.SIZE_LONG
    fps = config.FPS
    temp = (config.OUTPUT_DIR / f"temp_{kind}").resolve()
    temp.mkdir(parents=True, exist_ok=True)

    total = voice_data[-1]["start"] + voice_data[-1]["duration"]
    mix_path = temp / "mix.m4a"
    print("Mixing audio...")
    _build_audio(voice_data, total, mix_path)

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
def _wrap_title(draw, text, font_path, max_w):
    for size in (130, 110, 95, 80, 66):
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
        if len(lines) <= 2 and all(draw.textlength(l, font=font) <= max_w for l in lines):
            return lines, font, size
    return lines[:2], font, size


def make_thumbnail(script, out_path=None):
    from visuals import make_thumbnail_background

    out_path = out_path or (config.OUTPUT_DIR / "thumbnail.jpg")
    bg_path = make_thumbnail_background(script)
    img = Image.open(bg_path).convert("RGB").resize((1280, 720))

    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for y in range(720):
        alpha = int(210 * max(0.0, (y - 220) / 500))
        od.line([(0, y), (1280, y)], fill=(0, 0, 0, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    draw = ImageDraw.Draw(img)
    font_path = _find_font(LATIN_FONT_PATTERNS, "Latin bold")
    movie = re.sub(r"\s*\(.*?\)\s*", " ", script.get("movie", "")).strip().upper()
    lines, font, size = _wrap_title(draw, movie, font_path, 1160)

    tag_font = ImageFont.truetype(font_path, 52)
    draw.text(
        (640, 692), "STORY & ENDING EXPLAINED", font=tag_font,
        fill=(255, 255, 255), anchor="ms", stroke_width=4, stroke_fill=(0, 0, 0),
    )
    y = 625
    for line in reversed(lines):
        draw.text(
            (640, y), line, font=font, fill=(255, 214, 0),
            anchor="ms", stroke_width=6, stroke_fill=(0, 0, 0),
        )
        y -= int(size * 1.1)

    img.save(out_path, quality=90)
    print(f"Thumbnail ready: {out_path}")
    return str(out_path)
