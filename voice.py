import asyncio
import time
import subprocess
import edge_tts
from moviepy.editor import AudioFileClip
import config

# ---- Voice tuning (yahan se aawaz badal sakte ho) ----
# rate: kam = slow aur heavy, zyada = fast
# pitch: zyada minus = zyada gehri aawaz
# volume: zyada plus = zyada tez aawaz
TUNING = {
    "male": {
        "rate": "-5%",
        "pitch": "-20Hz",
        "volume": "+15%",
        "filter": (
            "bass=g=5:f=110,"
            "acompressor=threshold=-20dB:ratio=3:attack=5:release=60,"
            "volume=1.4,"
            "alimiter=limit=0.95"
        ),
    },
    "female": {
        "rate": "-3%",
        "pitch": "-8Hz",
        "volume": "+15%",
        "filter": (
            "bass=g=2:f=150,"
            "equalizer=f=3000:t=q:w=1:g=2,"
            "acompressor=threshold=-20dB:ratio=3:attack=5:release=60,"
            "volume=1.4,"
            "alimiter=limit=0.95"
        ),
    },
}


async def _save_one(text, path, voice, rate, pitch, volume):
    communicate = edge_tts.Communicate(
        text, voice, rate=rate, pitch=pitch, volume=volume
    )
    await communicate.save(str(path))


def _boost(path, audio_filter):
    tmp = path.with_name(path.stem + "_boost.mp3")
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
        print(f"Boost skipped: {e}")


def _speak(text, path, voice, choice):
    t = TUNING.get(choice)
    if t:
        rate, pitch, volume, audio_filter = (
            t["rate"], t["pitch"], t["volume"], t["filter"]
        )
    else:
        rate, pitch, volume, audio_filter = config.VOICE_RATE, "+0Hz", "+0%", None

    for attempt in range(3):
        try:
            asyncio.run(_save_one(text, path, voice, rate, pitch, volume))
            if audio_filter:
                _boost(path, audio_filter)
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


if __name__ == "__main__":
    voice_test()
