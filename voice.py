import asyncio
import time
import edge_tts
from moviepy.editor import AudioFileClip
import config


async def _save_one(text, path, voice):
    communicate = edge_tts.Communicate(text, voice, rate=config.VOICE_RATE)
    await communicate.save(str(path))


def _speak(text, path, voice):
    for attempt in range(3):
        try:
            asyncio.run(_save_one(text, path, voice))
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
        _speak(text, path, voice)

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
        _speak(sample, path, voice)
        print(f"Saved {path}")


if __name__ == "__main__":
    voice_test()
