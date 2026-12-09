"""Download public X/Twitter photos and MP4 videos without account cookies."""
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import requests

HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.x.com", "mobile.twitter.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com", "fixvx.com"}
QUALITIES = {"360", "480", "720", "1080", "best"}
MAX_BYTES = 49 * 1024 * 1024


def status_id(url):
    parsed = urlparse(url)
    match = re.search(r"/(?:i/)?(?:web/)?status(?:es)?/(\d+)(?:/|$)", parsed.path)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in HOSTS or not match:
        raise ValueError("Send an X/Twitter post link.")
    return match[1]


def pick_video(item, quality):
    formats = [f for f in item.get("formats", []) if f.get("container") == "mp4" and f.get("url")]
    if not formats:
        raise ValueError("This post has no downloadable MP4 video.")
    compatible = [f for f in formats if f.get("codec") in {None, "h264"}]
    formats = compatible or formats

    def rank(fmt):
        dimensions = re.search(r"/(\d+)x(\d+)/", fmt["url"])
        width = fmt.get("width") or (int(dimensions[1]) if dimensions else item.get("width", 0))
        height = fmt.get("height") or (int(dimensions[2]) if dimensions else item.get("height", 0))
        return min(width, height), fmt.get("bitrate", 0)

    formats.sort(key=rank, reverse=True)
    ceiling = float("inf") if quality == "best" else int(quality)
    fits = [f for f in formats if rank(f)[0] <= ceiling and (f.get("size") or 0) <= MAX_BYTES]
    return (fits or formats[-1:])[0]["url"]


def download_x(url, quality="best"):
    identifier = status_id(url)
    if quality not in QUALITIES:
        raise ValueError("Quality must be 360, 480, 720, 1080, or best.")
    base = os.environ.get("FXTWITTER_BASE_URL", "https://api.fxtwitter.com").rstrip("/")
    directory = tempfile.mkdtemp(prefix="xdl-")
    try:
        with requests.Session() as session:
            session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; kamui-bot)"})
            response = session.get(f"{base}/2/status/{identifier}", timeout=30)
            response.raise_for_status()
            payload = response.json()
            if payload.get("code", 200) != 200:
                raise ValueError("Post unavailable: deleted, protected, or age-restricted.")
            post = payload.get("status") or payload.get("tweet") or {}
            media = post.get("media") or {}
            entries = media.get("all") or media.get("photos", []) + media.get("videos", [])
            items = []
            for index, item in enumerate(entries):
                kind = item.get("type")
                if kind not in {"photo", "mosaic_photo", "video", "gif"}:
                    continue
                video = kind in {"video", "gif"}
                source = pick_video(item, quality) if video else item.get("url")
                if kind == "mosaic_photo":
                    source = (item.get("formats") or {}).get("jpeg")
                if not source:
                    continue
                parsed = urlparse(source)
                if parsed.scheme != "https" or parsed.hostname not in {"pbs.twimg.com", "video.twimg.com"}:
                    raise ValueError("Unexpected X media host.")
                extension = "mp4" if video else "jpg"
                target = Path(directory) / f"x-{identifier}-{index}.{extension}"
                with session.get(source, stream=True, timeout=(15, 60)) as download:
                    download.raise_for_status()
                    size = 0
                    with target.open("wb") as output:
                        for chunk in download.iter_content(256 * 1024):
                            size += len(chunk)
                            if size > MAX_BYTES:
                                raise ValueError("Media exceeds the 49 MB chat limit. Try a lower video quality.")
                            output.write(chunk)
                if not size:
                    raise ValueError("X returned an empty media file.")
                items.append({"type": "video" if video else "photo", "filePath": str(target)})
            if not items:
                raise ValueError("This post has no photo or video to download.")
            author = post.get("author") or {}
            body = re.sub(r"https://t\.co/\w+", "", post.get("text", "")).strip()[:600]
            caption = f"X · @{author.get('screen_name', 'unknown')}\n\n{body}\n\n{url}"
            return {"text": caption[:1024], "items": items, "directory": directory}
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise
