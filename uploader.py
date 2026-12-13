import json
import random
import re
import time
from datetime import datetime, timedelta, timezone

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

import config

TOKEN_URI = "https://oauth2.googleapis.com/token"
IST = timezone(timedelta(hours=5, minutes=30))


def _publish_time(kind):
    """Next publish time in UTC (RFC 3339) as per config."""
    now = datetime.now(IST)
    day = now
    target = now
    for _ in range(3):
        weekend = day.weekday() >= 5
        if kind == "short":
            hour, minute = config.PUBLISH_SHORT
        elif weekend:
            hour, minute = config.PUBLISH_LONG_WEEKEND
        else:
            hour, minute = config.PUBLISH_LONG_WEEKDAY
        target = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target > now + timedelta(minutes=30):
            break
        day = day + timedelta(days=1)
    print(f"Will publish at (IST): {target.strftime('%Y-%m-%d %H:%M')}")
    return target.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _youtube():
    raw = json.loads(config.YOUTUBE_CLIENT_SECRET)
    info = raw.get("installed") or raw.get("web") or raw
    creds = Credentials(
        token=None,
        refresh_token=config.YOUTUBE_REFRESH_TOKEN,
        token_uri=info.get("token_uri", TOKEN_URI),
        client_id=info["client_id"],
        client_secret=info["client_secret"],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _clean_tags(tags):
    out, total = [], 0
    for tag in tags:
        tag = re.sub(r"[<>]", "", str(tag)).strip()
        if not tag:
            continue
        cost = len(tag) + (2 if " " in tag else 0) + 1
        if total + cost > 450:
            break
        out.append(tag)
        total += cost
    return out


def _make_title(script, kind):
    title = re.sub(r"[<>]", "", script["title"]).strip()
    if kind == "short" and "#shorts" not in title.lower():
        if len(title) + 8 <= 100:
            title += " #Shorts"
    return title[:100]


def _make_description(script, kind):
    text = re.sub(r"[<>]", "", script["description"]).strip()
    footer = (
        "\n\nThis is an original narration explaining the story of the movie. "
        "All rights of the movie belong to their respective owners. "
        "Narration voice and visuals are AI-generated."
    )
    if kind == "short":
        footer += "\n#Shorts"
    return (text + footer)[:4900]


def _resumable_upload(request):
    response = None
    retries = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                print(f"Upload {int(status.progress() * 100)}%")
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retries < 6:
                retries += 1
                time.sleep(2 ** retries + random.random())
            else:
                raise
        except (IOError, TimeoutError) as e:
            if retries < 6:
                retries += 1
                print(f"Network problem, retrying: {e}")
                time.sleep(2 ** retries)
            else:
                raise
    return response


def _insert(youtube, parts, body, video_path):
    media = MediaFileUpload(
        video_path, mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True
    )
    request = youtube.videos().insert(part=",".join(parts), body=body, media_body=media)
    return _resumable_upload(request)


def upload_video(video_path, script, kind="long", thumbnail_path=None):
    youtube = _youtube()

    body = {
        "snippet": {
            "title": _make_title(script, kind),
            "description": _make_description(script, kind),
            "tags": _clean_tags(script.get("tags", [])),
            "categoryId": "24",  # Entertainment
            "defaultAudioLanguage": "hi",
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
            "containsSyntheticMedia": bool(getattr(config, "AI_DISCLOSURE", True)),
        },
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }

    if getattr(config, "SCHEDULE_PUBLISH", False):
        body["status"]["publishAt"] = _publish_time(kind)

    try:
        response = _insert(
            youtube, ["snippet", "status", "paidProductPlacementDetails"], body, video_path
        )
    except HttpError as e:
        if e.resp.status != 400:
            raise
        print(f"Upload rejected ({e}); retrying without paid-placement field")
        body.pop("paidProductPlacementDetails")
        response = _insert(youtube, ["snippet", "status"], body, video_path)

    video_id = response["id"]
    print(f"Uploaded: https://www.youtube.com/watch?v={video_id}")

    if thumbnail_path:
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumbnail_path, mimetype="image/jpeg"),
            ).execute()
            print("Thumbnail set")
        except Exception as e:
            print(f"Thumbnail failed (channel must be phone-verified): {e}")

    return video_id
