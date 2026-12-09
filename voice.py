import asyncio
import time
import subprocess
import edge_tts
from moviepy.editor import AudioFileClip
import config

# ---- Natural voice tuning (halka, nakli nahi) ----
POLISH = (
    "acompressor=threshold=-18dB:ratio=2:attack=10:release=100,"
    "loudnorm=I=-16:TP=-1.5:LRA=11"
)

TUNING = {
    "male": {"rate": "-8%", "pitch": "-4Hz", "volume": "+0%", "filter": POLISH},
    "female": {"rate": "-5%", "pitch": "+0Hz", "volume": "+0%", "filter": POLISH},
    "natural": {"rate": "-5%", "pitch": "+0Hz", "volume": "+0%", "filter": POLISH},
}

# Sirf test ke liye extra voices (sunke compare karne ke liye)
EXTRA_TEST_VOICES = {
    "andrew": "en-US-AndrewMultilingualNeural",
    "brian": "en-US-BrianMultilingualNeural",
    "ava": "en-US-AvaMultilingualNeural",
}


async def _save_one(text, path, voice, rate, pitch, volume):
    communicate = edge_tts.Communicate(
        text, voice, rate=rate, pitch=pitch, volume=volume
    )
    await communicate.save(str(path))


def _polish(path, audio_filter):
    tmp = path.with_name(path.stem + "_polish.mp3")
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(path),
                "-af", audio_filter,
                "-c:a", "libmp3lame", "-b:a", "192k",
                str(tmp),
            ],
            check=True,
        )
        tmp.replace(path)
    except Exception as e:
        print(f"Polish skipped: {e}")


def _speak(text, path, voice, choice):
    t = TUNING.get(choice, TUNING["natural"])

    for attempt in range(3):
        try:
            asyncio.run(
                _save_one(text, path, voice, t["rate"], t["pitch"], t["volume"])
            )
            _polish(path, t["filter"])
            return
        except Exception as e:
            print(f"Voice attempt {attempt + 1} failed: {e}")
            time.sleep(5)
    raise RuntimeError(f"Could not create voice for: {text[:40]}")


def make_voice(script, kind="long", voice_choice=None):
    choice = voice_choice or config.VOICE_CHOICE
    voice = config.VOICES[choice]
    audio_dir = config.ASSETS_DIR / f"audio_{kind}"
    audio_dir.mkdir(parents=True, exist_ok=True)

    results = []
    start = 0.0
    for i, seg in enumerate(script["segments"]):
        path = audio_dir / f"seg_{i:03d}.mp3"
        text = seg["narration"].strip()
        _speak(text, path, voice, choice)

        clip = AudioFileClip(str(path))
        duration = clip.duration
        clip.close()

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
    for choice, voice in config.VOICES.items():
        path = config.OUTPUT_DIR / f"voice_test_{choice}.mp3"
        _speak(sample, path, voice, choice)
        print(f"Saved {path}")

    for name, voice in EXTRA_TEST_VOICES.items():
        path = config.OUTPUT_DIR / f"voice_test_{name}.mp3"
        try:
            _speak(sample, path, voice, "natural")
            print(f"Saved {path}")
        except Exception as e:
            print(f"Extra voice {name} failed: {e}")


if __name__ == "__main__":
    voice_test()
