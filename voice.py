import asyncio
import os
import re
import subprocess
import time
import wave

import edge_tts
from moviepy.editor import AudioFileClip

import config

# ---------------- Gemini voice settings (yahan se badal sakte ho) ----------------
USE_GEMINI = True
GEMINI_MODEL = "gemini-3.8-flash-tts"
GEMINI_VOICE = "Rami"          # voice_test sunke final naam yahan daalna
GEMINI_STYLE = "Deep, intense crime documentary narrator in Hindi. Suspenseful and powerful."
GEMINI_TEST_VOICES = ["Rami", "Riko"]
LONG_CHUNKS = 5                # lamba video: itne requests (free limit bachane ke liye)
SHORT_CHUNKS = 1               # short: ek hi request
WAIT_BETWEEN_REQUESTS = 25     # seconds (free limit: 3 requests per minute)

LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"

# ---------------- Backup (edge-tts) settings ----------------
EDGE_TUNING = {
    "male": {"rate": "-8%", "pitch": "-4Hz", "volume": "+0%"},
    "female": {"rate": "-5%", "pitch": "+0Hz", "volume": "+0%"},
}


# ======================= Gemini TTS =======================
def _write_wav(data, mime, out_path):
    if data[:4] == b"RIFF":
        with open(out_path, "wb") as f:
            f.write(data)
        return
    rate = 24000
    m = re.search(r"rate=(\d+)", mime or "")
    if m:
        rate = int(m.group(1))
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)


def _to_mp3(src, dst):
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
            "-af", LOUDNORM,
            "-c:a", "libmp3lame", "-b:a", "192k", str(dst),
        ],
        check=True,
    )


def _gemini_to_mp3(text, voice_name, out_mp3):
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=os.environ.get("GEMINI_API_KEY"),
        http_options=types.HttpOptions(api_version="v1beta"),
    )
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part(
                    text=text,
                    speech_metadata=types.SpeechMetadata(style=GEMINI_STYLE),
                )
            ],
        )
    ]
    cfg = types.GenerateContentConfig(
        temperature=1,
        response_modalities=["audio"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=voice_name
                )
            )
        ),
    )
    response = client.models.generate_content(
        model=GEMINI_MODEL, contents=contents, config=cfg
    )

    data = b""
    mime = ""
    for part in response.parts or []:
        if part.inline_data and part.inline_data.data:
            data += part.inline_data.data
            mime = part.inline_data.mime_type
    if not data:
        raise RuntimeError("Gemini returned no audio")

    wav_path = out_mp3.with_suffix(".wav")
    _write_wav(data, mime, wav_path)
    _to_mp3(wav_path, out_mp3)
    wav_path.unlink(missing_ok=True)


def _gemini_retry(text, voice_name, out_mp3, tries=3):
    last = None
    for attempt in range(tries):
        try:
            _gemini_to_mp3(text, voice_name, out_mp3)
            return
        except Exception as e:
            last = e
            print(f"Gemini voice attempt {attempt + 1} failed: {e}")
            time.sleep(30)
    raise RuntimeError(f"Gemini voice failed: {last}")


# ======================= Splitting one big audio into segments =======================
def _duration(path):
    clip = AudioFileClip(str(path))
    d = clip.duration
    clip.close()
    return d


def _silence_midpoints(path):
    r = subprocess.run(
        [
            "ffmpeg", "-i", str(path),
            "-af", "silencedetect=noise=-32dB:d=0.25",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
    )
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", r.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    return [(s + e) / 2 for s, e in zip(starts, ends)]


def _cut_points(texts, total, silences):
    weights = [max(len(t), 1) for t in texts]
    whole = float(sum(weights))
    cuts = [0.0]
    acc = 0.0
    for w in weights[:-1]:
        acc += w
        target = total * acc / whole
        near = [s for s in silences if abs(s - target) <= 3.0 and s > cuts[-1] + 0.4]
        chosen = min(near, key=lambda s: abs(s - target)) if near else target
        if chosen <= cuts[-1] + 0.3:
            chosen = min(cuts[-1] + 0.3, total)
        cuts.append(chosen)
    cuts.append(total)
    return cuts


def _split_audio(src, texts, out_paths):
    total = _duration(src)
    if len(texts) == 1:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
             "-c:a", "libmp3lame", "-b:a", "192k", str(out_paths[0])],
            check=True,
        )
        return
    cuts = _cut_points(texts, total, _silence_midpoints(src))
    for i, path in enumerate(out_paths):
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                "-ss", f"{cuts[i]:.3f}", "-to", f"{cuts[i + 1]:.3f}",
                "-c:a", "libmp3lame", "-b:a", "192k", str(path),
            ],
            check=True,
        )


def _group_indices(count, n_chunks):
    n = max(1, min(n_chunks, count))
    size = -(-count // n)
    return [list(range(i, min(i + size, count))) for i in range(0, count, size)]


def _make_voice_gemini(script, audio_dir, kind):
    segs = script["segments"]
    texts = [s["narration"].strip() for s in segs]
    n_chunks = LONG_CHUNKS if kind == "long" else SHORT_CHUNKS
    groups = _group_indices(len(texts), n_chunks)

    paths = [audio_dir / f"seg_{i:03d}.mp3" for i in range(len(texts))]
    for g, idx in enumerate(groups):
        if g > 0:
            time.sleep(WAIT_BETWEEN_REQUESTS)
        big = audio_dir / f"chunk_{g:02d}.mp3"
        _gemini_retry("\n".join(texts[i] for i in idx), GEMINI_VOICE, big)
        _split_audio(big, [texts[i] for i in idx], [paths[i] for i in idx])
        print(f"Gemini chunk {g + 1}/{len(groups)} ready ({len(idx)} segments)")
    return texts, paths


# ======================= Backup: edge-tts =======================
async def _edge_save(text, path, voice, rate, pitch, volume):
    c = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, volume=volume)
    await c.save(str(path))


def _edge_speak(text, path, voice, choice):
    t = EDGE_TUNING.get(choice, EDGE_TUNING["female"])
    for attempt in range(3):
        try:
            asyncio.run(_edge_save(text, path, voice, t["rate"], t["pitch"], t["volume"]))
            return
        except Exception as e:
            print(f"Edge voice attempt {attempt + 1} failed: {e}")
            time.sleep(5)
    raise RuntimeError(f"Could not create voice for: {text[:40]}")


def _make_voice_edge(script, audio_dir, choice):
    voice = config.VOICES[choice]
    texts, paths = [], []
    for i, seg in enumerate(script["segments"]):
        path = audio_dir / f"seg_{i:03d}.mp3"
        text = seg["narration"].strip()
        _edge_speak(text, path, voice, choice)
        texts.append(text)
        paths.append(path)
    return texts, paths


# ======================= Public functions =======================
def make_voice(script, kind="long", voice_choice=None):
    choice = voice_choice or config.VOICE_CHOICE
    audio_dir = config.ASSETS_DIR / f"audio_{kind}"
    audio_dir.mkdir(parents=True, exist_ok=True)

    texts = paths = None
    if USE_GEMINI and choice == "male" and os.environ.get("GEMINI_API_KEY"):
        try:
            texts, paths = _make_voice_gemini(script, audio_dir, kind)
        except Exception as e:
            print(f"Gemini voice failed, using backup voice: {e}")
    if texts is None:
        texts, paths = _make_voice_edge(script, audio_dir, choice)

    results = []
    start = 0.0
    for i, (text, path) in enumerate(zip(texts, paths)):
        duration = _duration(path)
        results.append(
            {
                "index": i,
                "text": text,
                "audio": str(path),
                "start": start,
                "duration": duration,
            }
        )
        start += duration

    print(f"Voice ready: {start:.0f} seconds total")
    return results


def voice_test():
    sample = (
        "क्या आपने कभी सोचा है कि एक छोटा सा झूठ, पूरी कहानी बदल सकता है? "
        "आज की फिल्म में हर किरदार कुछ न कुछ छुपा रहा है।"
    )
    for n, name in enumerate(GEMINI_TEST_VOICES):
        if n > 0:
            time.sleep(WAIT_BETWEEN_REQUESTS)
        path = config.OUTPUT_DIR / f"voice_test_gemini_{name.lower()}.mp3"
        try:
            _gemini_retry(sample, name, path, tries=2)
            print(f"Saved {path}")
        except Exception as e:
            print(f"Gemini voice {name} failed: {e}")


if __name__ == "__main__":
    voice_test()
