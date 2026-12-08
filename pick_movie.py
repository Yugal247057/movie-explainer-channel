import json
import re
import requests
import config
from gemini_client import ask_gemini

API = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": "DetectiveCinemaBot/1.0 (YouTube movie explainer channel)"}


def _used_movies():
    if config.USED_FILE.exists():
        lines = config.USED_FILE.read_text(encoding="utf-8").splitlines()
        return [l.strip() for l in lines if l.strip()]
    return []


def mark_used(title):
    with open(config.USED_FILE, "a", encoding="utf-8") as f:
        f.write(title + "\n")


def _list_movies():
    if not config.MOVIES_FILE.exists():
        return []
    lines = config.MOVIES_FILE.read_text(encoding="utf-8").splitlines()
    return [l.strip() for l in lines if l.strip()]


def _suggest_with_gemini(used):
    prompt = (
        "Suggest ONE well-known thriller, suspense or crime movie that has a "
        "strong twist or mystery and a proper English Wikipedia page with a plot "
        "section. Hindi, Hollywood or Korean films are all fine. "
        'Return ONLY JSON like {"title": "exact English Wikipedia page title"}. '
        f"Do NOT suggest any of these already used movies: {used[-150:]}"
    )
    data = json.loads(ask_gemini(prompt, json_mode=True))
    return data["title"].strip()


def _get_extract(title):
    params = {
        "action": "query",
        "prop": "extracts",
        "explaintext": 1,
        "titles": title,
        "redirects": 1,
        "format": "json",
    }
    r = requests.get(API, params=params, headers=HEADERS, timeout=60)
    r.raise_for_status()
    page = next(iter(r.json()["query"]["pages"].values()))
    if "missing" in page:
        return None, ""
    return page["title"], page.get("extract", "")


def _search_title(query):
    params = {
        "action": "query",
        "list": "search",
        "srsearch": query + " film",
        "srlimit": 1,
        "format": "json",
    }
    r = requests.get(API, params=params, headers=HEADERS, timeout=60)
    r.raise_for_status()
    hits = r.json()["query"]["search"]
    return hits[0]["title"] if hits else None


def _extract_plot(text):
    m = re.search(
        r"==\s*(Plot|Plot summary|Synopsis|Premise)\s*==\s*(.*?)(?=\n==[^=]|\Z)",
        text,
        re.S | re.I,
    )
    plot = m.group(2).strip() if m else text[:6000]
    plot = re.sub(r"\n=+[^=\n]+=+\n", "\n", plot)  # remove sub-headings
    return plot[:8000]


def pick_movie():
    used = _used_movies()
    candidates = []

    if config.AUTO_PICK_MOVIES:
        try:
            candidates.append(_suggest_with_gemini(used))
        except Exception as e:
            print(f"Gemini movie suggestion failed, using movies.txt: {e}")

    candidates += _list_movies()

    for name in candidates:
        title, text = _get_extract(name)
        if not title:
            alt = _search_title(name)
            if alt:
                title, text = _get_extract(alt)
        if not title or title in used or name in used:
            continue
        plot = _extract_plot(text)
        if len(plot) < 500:
            continue
        print(f"Picked movie: {title}")
        return {"title": title, "plot": plot}

    raise RuntimeError("No usable movie found. Add more titles to movies.txt")


if __name__ == "__main__":
    movie = pick_movie()
    print(movie["title"])
    print(movie["plot"][:500])
