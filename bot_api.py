"""Bot API messages, inline keyboards, and group permissions."""

import asyncio
import json
import logging
import time
from html import escape
from pathlib import Path

import aiohttp
import psutil

ROOT = Path(__file__).resolve().parent
BOT_NAME = "Arrli Music Bot"
LOG = logging.getLogger(__name__)
HELP = """🎧 <b>Arrli Music Bot Commands</b>

<b>/play</b> &lt;song or YouTube link&gt; · Play audio in Voice Chat
<b>/vplay</b> &lt;song or YouTube link&gt; · Play video in Voice Chat
Reply to Telegram audio or video with either command to stream it.
<b>/queue</b> · Show queued songs
<b>/pause</b> · Pause the stream
<b>/resume</b> · Resume the stream
<b>/skip</b> · Play the next song
<b>/stop</b> · Stop playback and clear the queue
<b>/security</b> · Open the group security panel (group admins)

Playback controls are available to the bot owner, bot admin, group admins, and the current requester.
Add Arrli as a group admin with Delete Messages and Invite Users, then start a Voice Chat."""


class BotError(Exception):
    def __init__(self, code, description, retry_after=0):
        super().__init__(description)
        self.code = code
        self.retry_after = retry_after


def button(label, *, url=None, action=None):
    return {"text": label, **({"url": url} if url else {"callback_data": action})}


def markup(*rows):
    return {"inline_keyboard": rows}


def clock(seconds):
    seconds = int(max(seconds, 0))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


class Bot:
    def __init__(self, http, token):
        self.http = http
        self.base = f"https://api.telegram.org/bot{token}/"
        self.started = time.monotonic()
        self.identity = None

    async def api(self, method, *, photo_file=None, **fields):
        if photo_file:
            data = aiohttp.FormData()
            for name, value in fields.items():
                if isinstance(value, (dict, list, tuple)):
                    value = json.dumps(value)
                data.add_field(name, str(value))
            if isinstance(photo_file, bytes):
                data.add_field("photo", photo_file, filename="cover.jpg", content_type="image/jpeg")
                return await self.request(method, data=data)
            with photo_file.open("rb") as photo:
                data.add_field("photo", photo, filename=photo_file.name, content_type="image/jpeg")
                return await self.request(method, data=data)
        return await self.request(method, json=fields)

    async def request(self, method, **body):
        try:
            async with self.http.post(self.base + method, **body) as response:
                result = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            raise BotError(0, f"Telegram connection failed ({type(error).__name__}).") from None
        if not result.get("ok"):
            raise BotError(
                result.get("error_code", 0), result.get("description", "Telegram error."),
                result.get("parameters", {}).get("retry_after", 0),
            )
        return result["result"]

    async def say(self, chat, text, thread=None, **extra):
        if thread:
            extra["message_thread_id"] = thread
        return await self.api("sendMessage", chat_id=chat, text=text, parse_mode="HTML", **extra)

    async def quiet(self, method, **fields):
        try:
            return await self.api(method, **fields)
        except BotError as error:
            LOG.debug("%s failed (%s)", method, error.code)
            return None

    async def delete(self, chat, message_id):
        if message_id:
            await self.quiet("deleteMessage", chat_id=chat, message_id=message_id)

    def start_buttons(self):
        return markup(
            [button("Add Me To Your Group", url=f"https://t.me/{self.identity['username']}?startgroup=true")],
            [button("Help And Commands", action="help")],
            [button("Owner", url="https://t.me/Pcpeam21226"),
             button("Support", url="https://t.me/+58fhK0dX8g8xY2Fl")],
            [button("Channel", url="https://t.me/Arrlifndrnyx")],
        )

    async def welcome(self, chat, name, thread=None):
        cpu = psutil.cpu_percent()
        disk = psutil.disk_usage(str(ROOT)).percent
        ram = psutil.virtual_memory().percent
        caption = (
            f"🎧 <b>ARRLI MUSIC</b>\n\n"
            f"Hello, {escape(name)}!\n\n"
            "I am your music player for Telegram group voice chats. "
            "Search a song, add it to the queue and enjoy the music.\n\n"
            f"➜ <b>Uptime:</b> {clock(time.monotonic() - self.started)}\n"
            f"➜ <b>Storage:</b> {disk:.1f}%\n"
            f"➜ <b>CPU Load:</b> {cpu:.1f}%\n"
            f"➜ <b>RAM Usage:</b> {ram:.1f}%\n\n"
            "Tap Help And Commands to see what I can do.\n"
            "<i>Device statistics at the time this message was generated.</i>"
        )
        fields = {"chat_id": chat, "caption": caption, "parse_mode": "HTML",
                  "reply_markup": self.start_buttons()}
        if thread:
            fields["message_thread_id"] = thread
        await self.api("sendPhoto", photo_file=ROOT / "start.jpg", **fields)

    async def admin(self, message, user):
        chat = message["chat"]["id"]
        if message.get("sender_chat", {}).get("id") == chat:
            return True
        member = await self.quiet("getChatMember", chat_id=chat, user_id=user)
        return bool(member and member["status"] in {"administrator", "creator"})

    async def updates(self):
        offset = 0
        while True:
            try:
                updates = await self.api("getUpdates", offset=offset, timeout=28,
                                         allowed_updates=["message", "callback_query", "my_chat_member"])
            except BotError as error:
                if error.code in {401, 404, 409}:
                    raise
                await asyncio.sleep(error.retry_after or 3)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                yield update
