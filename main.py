import json
import os
import shutil
import sys

import config
from pick_movie import mark_used, pick_movie
from script_writer import write_script
from uploader import upload_video
from video_maker import make_thumbnail, make_video
from visuals import build_visuals
from voice import make_voice

PENDING_DIR = config.BASE_DIR / "pending"


def _kinds():
    kinds = []
    if config.MAKE_LONG:
        kinds.append("long")
    if config.MAKE_SHORT:
        kinds.append("short")
    if not kinds:
        raise SystemExit("MAKE_LONG and MAKE_SHORT are both False in config.py")
    return kinds


def stage_script():
    PENDING_DIR.mkdir(exist_ok=True)
    for old in PENDING_DIR.glob("script_*"):
        old.unlink()

    movie = pick_movie()
    for kind in _kinds():
        write_script(movie, kind)
        for ext in ("json", "txt"):
            shutil.copy(
                config.OUTPUT_DIR / f"script_{kind}.{ext}",
                PENDING_DIR / f"script_{kind}.{ext}",
            )
    mark_used(movie["title"])
    print(f"Script ready for: {movie['title']}")
    print("Read it in the 'pending' folder, then run the workflow with approve_and_upload.")


def stage_video():
    for kind in _kinds():
        path = PENDING_DIR / f"script_{kind}.json"
        if not path.exists():
            raise SystemExit(
                f"No pending {kind} script found. Run the workflow with make_new_script first."
            )
        script = json.loads(path.read_text(encoding="utf-8"))
        print(f"=== Making {kind} video: {script['title']} ===")

        voice_data = make_voice(script, kind)
        scenes = build_visuals(script, voice_data, kind)
        video_path = make_video(scenes, voice_data, kind, mood=script.get("music_mood", ""))
        thumb = make_thumbnail(script) if kind == "long" else None
        if os.getenv("COVERR_API_KEY"):
            # Coverr free plan requires a credit line for its clips and music
            credit = "Stock clips and music: Coverr (https://coverr.co)"
            if credit not in script["description"]:
                script["description"] = script["description"].rstrip() + "\n\n" + credit
        upload_video(video_path, script, kind, thumb)

        path.unlink()
        (PENDING_DIR / f"script_{kind}.txt").unlink(missing_ok=True)
        print(f"Done: {kind} video uploaded")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "auto"
    if mode == "script":
        stage_script()
    elif mode == "video":
        stage_video()
    elif mode == "auto":
        stage_script()
        if not config.REQUIRE_OK:
            stage_video()
        else:
            print("REQUIRE_OK is True, waiting for your approval.")
    else:
        raise SystemExit("Use: python main.py script | video | auto")


if __name__ == "__main__":
    main()
