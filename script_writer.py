import json
import re
import config
from gemini_client import ask_gemini

SCHEMA = """{
  "title": "video title",
  "description": "video description",
  "tags": ["tag1", "tag2"],
  "thumbnail_prompt": "thumbnail image prompt",
  "thumbnail_hook": "WHO IS THE REAL GHOST?",
  "thumbnail_hook_hi": "असली भूत कौन था?",
  "music_mood": "suspense",
  "characters": [
    {"name": "Dr Crowe", "look": "man in his 40s, short beard, grey wool coat, tired posture"}
  ],
  "segments": [
    {
      "beats": [
        {
          "text": "One Hindi sentence of narration.",
          "stock_queries": ["hospital corridor", "empty hospital bed"],
          "image_prompts": [
            "long dark hospital corridor at night, one flickering light, wet floor",
            "empty hospital bed with crumpled white sheet, cold blue light"
          ],
          "characters_in_scene": []
        }
      ]
    }
  ]
}"""


def _build_prompt(movie, kind):
    if kind == "short":
        words = config.SHORT_TARGET_WORDS
        form = (
            "a YouTube Short that is under 50 seconds. The very first sentence must be "
            "a shocking hook. Cover the core mystery and the twist quickly in 2 to 3 "
            "segments, each with 3 to 4 beats, and end by saying the full story is on "
            "the channel."
        )
    else:
        words = config.LONG_TARGET_WORDS
        form = (
            "a full movie explainer video of about 5 to 6 minutes. The first two "
            "sentences must be a strong hook that makes people curious without "
            "revealing the ending. Then explain the whole story in order, including "
            "the twist and the ending. Use 12 to 16 segments, each with 4 to 6 beats. "
            "The last line should ask viewers to comment their theory and "
            "subscribe to Detective Cinema."
        )

    return (
        "You are the scriptwriter of a Hindi YouTube channel called 'Detective Cinema' "
        "that explains thriller, suspense and crime movies.\n\n"
        f"Movie: {movie['title']}\n\n"
        "Real plot from Wikipedia (use ONLY this for facts; do not invent any scene, "
        "character or twist):\n"
        f"{movie['plot']}\n\n"
        f"Write {form}\n\n"
        f"Narration length: about {words} words in total.\n\n"
        "Structure: every segment is a list of BEATS. A beat is ONE spoken sentence "
        "(sometimes two very short ones), about 8 to 16 Hindi words. The visuals of a "
        "beat must show exactly what that sentence says, so the picture always "
        "matches the voice.\n\n"
        "Narration rules:\n"
        "- Write beat text in Hindi using Devanagari script (simple, spoken, energetic "
        "storyteller tone; common English words like police, murder, plan are fine, "
        "written in Devanagari).\n"
        "- Tell the story in your own words. Do not copy Wikipedia sentences.\n"
        "- Mention the movie name in the first beat.\n"
        "- Plain text only: no emojis, no markdown, no stage directions, no brackets. "
        "Use normal punctuation so a text-to-speech voice sounds natural.\n"
        "- Keep every fact true to the plot above.\n\n"
        "Visual rules (for every beat):\n"
        "- stock_queries: exactly 2 short English search terms (2 to 3 words) for "
        "stock footage that literally matches this sentence. Use concrete, common "
        "stock subjects (hospital corridor, boy sitting alone, old house night, "
        "car driving rain, phone ringing, police tape). Never abstract words.\n"
        "- image_prompts: exactly 2 English prompts (12 to 25 words each) for "
        "cinematic AI images in a dark, moody noir style. Each prompt must describe "
        "the exact place, object and action of this sentence. When a listed "
        "character is in the scene, describe that character in a medium shot "
        "(the face may be visible); all other people only from behind, in "
        "silhouette, or as hands. Never an extreme close-up of a face.\n"
        "- characters: list the main characters (maximum 4). 'name' is only an "
        "internal label. 'look' is a fixed visual description: age, build, hair, "
        "clothes, and simple face details (beard, glasses, scar). No actor names.\n"
        "- characters_in_scene: names (from the characters list) of the people "
        "visible in that beat, or an empty list. Use it only when a person is "
        "really part of the sentence.\n"
        "- Never use real actor names, character names or the movie name in "
        "stock_queries or image_prompts.\n\n"
        "Other fields:\n"
        "- title: English or Hinglish, under 70 characters, curiosity-driven but "
        "honest, includes the movie name.\n"
        "- description: English, 3 to 4 lines plus 5 hashtags.\n"
        "- tags: 10 to 15 tags.\n"
        "- thumbnail_prompt: one English prompt for a dark cinematic thumbnail "
        "image: one strong subject (object, silhouette or place) on the right side, "
        "empty dark space on the left, vibrant cinematic colours, glowing rim light.\n"
        "- thumbnail_hook: 3 to 5 English words in capitals, a curiosity line that "
        "is true to the story (example: WHO IS THE REAL GHOST?).\n"
        "- thumbnail_hook_hi: 2 to 5 Hindi words in Devanagari, a curiosity line "
        "for the thumbnail that is true to the story (example: असली भूत कौन था?).\n"
        "- music_mood: exactly one of suspense, horror, action, emotional, mystery.\n\n"
        "Return ONLY valid JSON in exactly this shape:\n" + SCHEMA
    )


def _clean(raw):
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return raw


def _word_count(script):
    return sum(len(seg["narration"].split()) for seg in script["segments"])


def _normalize(script):
    """Fill small gaps and build seg['narration'] from the beats."""
    chars = script.get("characters") or []
    chars = [c for c in chars if isinstance(c, dict) and c.get("name") and c.get("look")]
    script["characters"] = chars[:4]
    known = {c["name"] for c in script["characters"]}

    for seg in script["segments"]:
        for beat in seg["beats"]:
            for key in ("stock_queries", "image_prompts"):
                items = [str(x).strip() for x in beat.get(key, []) if str(x).strip()]
                if len(items) == 1:
                    items = items * 2
                beat[key] = items[:3]
            beat["characters_in_scene"] = [
                n for n in beat.get("characters_in_scene", []) if n in known
            ]
        seg["narration"] = " ".join(b["text"].strip() for b in seg["beats"])

    script["thumbnail_hook"] = str(script.get("thumbnail_hook", "")).strip().upper()
    script["thumbnail_hook_hi"] = str(script.get("thumbnail_hook_hi", "")).strip()
    script["music_mood"] = str(script.get("music_mood", "")).strip().lower()
    return script


def _check(script, target_words):
    if not isinstance(script, dict):
        return "output is not a JSON object"
    for key in ("title", "description", "tags", "segments"):
        if not script.get(key):
            return f"missing '{key}'"
    for i, seg in enumerate(script["segments"]):
        beats = seg.get("beats") if isinstance(seg, dict) else None
        if not beats:
            return f"segment {i} has no beats"
        for j, beat in enumerate(beats):
            if not isinstance(beat, dict) or not beat.get("text"):
                return f"segment {i} beat {j} has no text"
            if not re.search(r"[\u0900-\u097F]", beat["text"]):
                return f"segment {i} beat {j} is not in Devanagari Hindi"
            if not beat.get("stock_queries"):
                return f"segment {i} beat {j} needs stock_queries"
            if not beat.get("image_prompts"):
                return f"segment {i} beat {j} needs image_prompts"
    words = sum(len(b["text"].split()) for s in script["segments"] for b in s["beats"])
    if words < target_words * 0.7:
        return f"too short ({words} words, need about {target_words})"
    if words > target_words * 1.4:
        return f"too long ({words} words, need about {target_words})"
    return ""


def _save(script, kind):
    json_path = config.OUTPUT_DIR / f"script_{kind}.json"
    json_path.write_text(
        json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        f"TITLE: {script['title']}",
        "",
        "DESCRIPTION:",
        script["description"],
        "",
        f"TAGS: {', '.join(script['tags'])}",
        f"MUSIC MOOD: {script.get('music_mood', '')}",
        f"THUMBNAIL HOOK: {script.get('thumbnail_hook', '')}",
        "",
        "NARRATION:",
        "",
    ]
    for i, seg in enumerate(script["segments"], 1):
        lines.append(f"[{i}] {seg['narration']}")
        lines.append("")
    (config.OUTPUT_DIR / f"script_{kind}.txt").write_text(
        "\n".join(lines), encoding="utf-8"
    )


def write_script(movie, kind="long"):
    target = config.SHORT_TARGET_WORDS if kind == "short" else config.LONG_TARGET_WORDS
    base_prompt = _build_prompt(movie, kind)
    extra = ""

    for attempt in range(3):
        raw = ask_gemini(base_prompt + extra, json_mode=True)
        try:
            script = json.loads(_clean(raw))
        except json.JSONDecodeError as e:
            problem = f"invalid JSON ({e})"
        else:
            problem = _check(script, target)

        if not problem:
            script = _normalize(script)
            script["movie"] = movie["title"]
            script["kind"] = kind
            _save(script, kind)
            beats = sum(len(s["beats"]) for s in script["segments"])
            print(
                f"Script ready: {script['title']} "
                f"({_word_count(script)} words, {beats} beats)"
            )
            return script

        print(f"Script attempt {attempt + 1} rejected: {problem}")
        extra = f"\n\nIMPORTANT: your previous answer was rejected because: {problem}. Fix it."

    raise RuntimeError("Could not get a valid script from Gemini")


def full_narration(script):
    return "\n".join(seg["narration"] for seg in script["segments"])


if __name__ == "__main__":
    from pick_movie import pick_movie

    result = write_script(pick_movie(), "long")
    print(result["title"])
