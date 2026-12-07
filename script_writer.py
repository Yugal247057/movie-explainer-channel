import json
import re
import config
from gemini_client import ask_gemini

SCHEMA = """{
  "title": "video title",
  "description": "video description",
  "tags": ["tag1", "tag2"],
  "thumbnail_prompt": "thumbnail image prompt",
  "segments": [
    {
      "narration": "Hindi narration for this part",
      "stock_queries": ["rainy night street", "dark corridor"],
      "image_prompts": ["dark noir city alley at night, silhouette of a man walking away"]
    }
  ]
}"""


def _build_prompt(movie, kind):
    if kind == "short":
        words = config.SHORT_TARGET_WORDS
        form = (
            "a YouTube Short that is under 50 seconds. The very first sentence must be "
            "a shocking hook. Cover the core mystery and the twist quickly in 2 to 3 "
            "segments, and end by saying the full story is on the channel."
        )
    else:
        words = config.LONG_TARGET_WORDS
        form = (
            "a full movie explainer video of about 5 to 6 minutes. The first two "
            "sentences must be a strong hook that makes people curious without "
            "revealing the ending. Then explain the whole story in order, including "
            "the twist and the ending. Use 12 to 16 segments, each with 4 to 6 short "
            "sentences. The last line should ask viewers to comment their theory and "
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
        "Narration rules:\n"
        "- Write narration in Hindi using Devanagari script (simple, spoken, energetic "
        "storyteller tone; common English words like police, murder, plan are fine, "
        "written in Devanagari).\n"
        "- Tell the story in your own words. Do not copy Wikipedia sentences.\n"
        "- Mention the movie name in the first segment.\n"
        "- Plain text only: no emojis, no markdown, no stage directions, no brackets. "
        "Use normal punctuation so a text-to-speech voice sounds natural.\n"
        "- Keep every fact true to the plot above.\n\n"
        "Visual rules (for every segment):\n"
        "- stock_queries: 5 to 7 short English search terms (2 to 3 words) for generic "
        "atmospheric stock footage, like rainy night street, dark corridor, city "
        "skyline night, detective desk.\n"
        "- image_prompts: 5 to 7 English prompts for cinematic AI images in a dark, "
        "moody, noir style. Show locations, objects, hands, silhouettes or people from "
        "behind. Never a close-up of a face.\n"
        "- Never use real actor names, character names or the movie name in "
        "stock_queries or image_prompts.\n\n"
        "Other fields:\n"
        "- title: English or Hinglish, under 70 characters, curiosity-driven but "
        "honest, includes the movie name.\n"
        "- description: English, 3 to 4 lines plus 5 hashtags.\n"
        "- tags: 10 to 15 tags.\n"
        "- thumbnail_prompt: one English prompt for a dark cinematic thumbnail image, "
        "no close-up of a face.\n\n"
        "Return ONLY valid JSON in exactly this shape:\n" + SCHEMA
    )


def _clean(raw):
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return raw


def _word_count(script):
    return sum(len(seg["narration"].split()) for seg in script["segments"])


def _check(script, target_words):
    if not isinstance(script, dict):
        return "output is not a JSON object"
    for key in ("title", "description", "tags", "segments"):
        if not script.get(key):
            return f"missing '{key}'"
    for i, seg in enumerate(script["segments"]):
        if not seg.get("narration"):
            return f"segment {i} has no narration"
        if not re.search(r"[\u0900-\u097F]", seg["narration"]):
            return f"segment {i} is not in Devanagari Hindi"
        if len(seg.get("stock_queries", [])) < 3:
            return f"segment {i} needs at least 3 stock_queries"
        if len(seg.get("image_prompts", [])) < 3:
            return f"segment {i} needs at least 3 image_prompts"
    words = _word_count(script)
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
            script["movie"] = movie["title"]
            script["kind"] = kind
            _save(script, kind)
            print(f"Script ready: {script['title']} ({_word_count(script)} words)")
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
