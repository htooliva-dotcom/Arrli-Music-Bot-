"""Resolve supported sources and expose Telegram media through loopback HTTP."""

import asyncio
import contextlib
import json
import re
import secrets
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from aiohttp import web

CHUNK_SIZE = 512 * 1024
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}


class PlaybackError(Exception):
    """A playback failure that can be shown in the group."""


@dataclass
class Track:
    title: str
    duration: int
    requester: str
    video: bool
    message_id: int | None = None
    document_id: int | None = None
    page: str | None = None
    cover: str | None = None
    thread_id: int | None = None


def telegram_track(reply, requester, video):
    for kind in ("video", "audio", "voice", "video_note", "animation", "document"):
        item = reply.get(kind)
        if not item:
            continue
        mime = item.get("mime_type", "")
        is_video = kind in {"video", "video_note", "animation"} or mime.startswith("video/")
        if kind == "document" and not (is_video or mime.startswith("audio/")):
            break
        if video and not is_video:
            raise PlaybackError("Reply to a video to use /vplay.")
        title = item.get("title") or item.get("file_name") or ("Telegram video" if is_video else "Telegram audio")
        return Track(title, item.get("duration") or 0, requester, video, reply["message_id"])
    raise PlaybackError("Reply to a Telegram audio or video, or enter a song name.")


def youtube_query(query):
    if "://" not in query:
        return "ytsearch1:" + query
    url = urlsplit(query)
    if url.scheme not in {"http", "https"} or url.netloc.lower() not in YOUTUBE_HOSTS:
        raise PlaybackError("Use a YouTube link, a song name, or a reply to Telegram audio/video.")
    pieces = url.path.strip("/").split("/")
    if url.netloc.lower() == "youtu.be":
        video_id = pieces[0]
    elif pieces[0] == "watch":
        video_id = parse_qs(url.query).get("v", [""])[0]
    elif pieces[0] in {"shorts", "live", "embed"} and len(pieces) == 2:
        video_id = pieces[1]
    else:
        video_id = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise PlaybackError("Use a link to a single YouTube video.")
    return "https://www.youtube.com/watch?v=" + video_id


async def youtube_extract(query, video, search=False):
    format_selector = (
        "best[height<=720]/bestvideo[height<=720]+bestaudio/best[vcodec!=none]"
        if video else "bestaudio/best[acodec!=none]"
    )
    args = [
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
        "--no-warnings", "--skip-download", "--js-runtimes", "node:/usr/bin/node", "--socket-timeout", "12",
        "--retries", "1", "--dump-single-json", "-f", format_selector,
    ]
    if search and query.startswith("ytsearch1:"):
        args += ["--flat-playlist"]
    process = await asyncio.create_subprocess_exec(
        *args, "--", query, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        data, _ = await asyncio.wait_for(process.communicate(), 35)
    except (TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise
    if process.returncode or not data:
        return None
    info = json.loads(data)
    if "entries" in info:
        return next((item for item in info["entries"] if item), None)
    return info


async def find_track(query, requester, video):
    try:
        info = await youtube_extract(youtube_query(query), video, search=True)
    except TimeoutError:
        raise PlaybackError("Search timed out. Please try again.") from None
    if not info or not (info.get("webpage_url") or info.get("url")):
        raise PlaybackError(f"No results found for “{query}”.")
    source = info.get("webpage_url") or info["url"]
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", source):
        source = "https://www.youtube.com/watch?v=" + source
    page = youtube_query(source)
    if page.startswith("ytsearch1:"):
        raise PlaybackError("This search result has no playable YouTube link.")
    return Track(
        info.get("title") or query, int(info.get("duration") or 0), requester, video,
        page=page, cover=info.get("thumbnail"),
    )


async def youtube_input(track):
    info = await youtube_extract(track.page, track.video)
    if not info:
        raise PlaybackError("YouTube could not provide a playable stream. Try another result or Telegram media.")
    track.duration = int(info.get("duration") or track.duration)
    track.cover = info.get("thumbnail") or track.cover
    sources = info.get("requested_formats") or [info]
    primary = sources[0]
    options = {"headers": primary.get("http_headers") or info.get("http_headers") or {}}
    if len(sources) > 1:
        options["audio_path"] = sources[1]["url"]
    return primary["url"], options


def range_bounds(header, size):
    if not header:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", header)
    if not match or not any(match.groups()):
        raise ValueError("Invalid byte range")
    first, last = match.groups()
    if not first:
        if int(last) == 0:
            raise ValueError("Empty suffix")
        return max(0, size - int(last)), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        raise ValueError("Unsatisfiable range")
    return start, end


@dataclass
class RelaySource:
    size: int
    mime: str
    read_chunks: Callable[[int], AsyncIterator[bytes]]


class MediaRelay:
    def __init__(self):
        self.sources = {}
        self.runner = None
        self.port = None

    async def start(self):
        app = web.Application()
        app.router.add_get("/media/{key}", self.serve)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        self.port = self.runner.addresses[0][1]

    def add(self, source):
        key = secrets.token_urlsafe(24)
        self.sources[key] = source
        return key, f"http://127.0.0.1:{self.port}/media/{key}"

    def release(self, key):
        self.sources.pop(key, None)

    async def close(self):
        await self.runner.cleanup()

    async def serve(self, request):
        source = self.sources.get(request.match_info["key"])
        if not source:
            raise web.HTTPNotFound()
        header = request.headers.get("Range")
        try:
            start, end = range_bounds(header, source.size)
        except ValueError:
            raise web.HTTPRequestRangeNotSatisfiable(
                headers={"Content-Range": f"bytes */{source.size}"},
            ) from None
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
            "Content-Type": source.mime,
        }
        if header:
            headers["Content-Range"] = f"bytes {start}-{end}/{source.size}"
        response = web.StreamResponse(status=206 if header else 200, headers=headers)
        await response.prepare(request)
        if request.method == "HEAD":
            return response

        aligned = start - start % CHUNK_SIZE
        remaining = end - start + 1
        discard = start - aligned
        try:
            async with contextlib.aclosing(source.read_chunks(aligned)) as chunks:
                async for chunk in chunks:
                    data = chunk[discard:discard + remaining]
                    discard = 0
                    if data:
                        await response.write(data)
                        remaining -= len(data)
                    if not remaining:
                        break
            if remaining:
                response.force_close()
                if request.transport:
                    request.transport.close()
            else:
                await response.write_eof()
        except ConnectionError:
            return response
        except asyncio.CancelledError:
            raise
        except Exception:
            response.force_close()
            if request.transport:
                request.transport.close()
        return response
