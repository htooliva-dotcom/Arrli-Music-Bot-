"""Per-group playback queues and Telegram playback controls."""

import asyncio
import contextlib
import itertools
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from html import escape
from uuid import uuid4

from bot_api import HELP, ROOT, BotError, button, clock, markup
from media import PlaybackError, find_track, telegram_track

LOG = logging.getLogger(__name__)
CONTROL_ACTIONS = {"resume", "pause", "repeat", "skip", "stop"}
STREAM_CARD = "➜ Started Streaming"


def track_details(track):
    duration = clock(track.duration) if track.duration else "Unknown"
    title = escape(track.title[:250])
    if track.page:
        title = f'<a href="{escape(track.page, quote=True)}">{title}</a>'
    return (
        f"▸ <b>Title</b> · {title}\n"
        f"▸ <b>Duration</b> · {duration}\n"
        f"▸ <b>Requested By</b> · {escape(track.requester[:100])}"
    )


@dataclass
class Group:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    queue: deque = field(default_factory=deque)
    playing: object = None
    connected: bool = False


@dataclass
class Playing:
    track: object
    requester_id: int
    relay_key: str | None
    token: str = field(default_factory=lambda: uuid4().hex[:16])
    started: float = field(default_factory=time.monotonic)
    stored_elapsed: float = 0
    paused: bool = False
    repeat: bool = False
    card: int | None = None
    progress: asyncio.Task | None = None

    def elapsed(self):
        elapsed = self.stored_elapsed
        if not self.paused:
            elapsed += time.monotonic() - self.started
        return min(elapsed, self.track.duration) if self.track.duration else elapsed

    def buttons(self):
        track_length = self.track.duration
        filled = min(9, int(9 * self.elapsed() / track_length)) if track_length else 0
        bar = "━" * filled + "●" + "─" * (9 - filled)
        duration = clock(track_length) if track_length else "—"
        progress = f"{clock(self.elapsed())} {bar} {duration}"
        def control(label, action):
            return button(label, action=f"{action}:{self.token}")
        return markup(
            [control("▷", "resume"), control("Ⅱ", "pause"), control("↻ ✓" if self.repeat else "↻", "repeat"),
             control("▸▸|", "skip"), control("□", "stop")],
            [control(progress, "progress")],
            [control("Close", "close")],
        )


class Player:
    def __init__(self, bot, voice, announcements=None):
        self.bot = bot
        self.voice = voice
        self.announcements = announcements
        self.groups = {}

    async def handle(self, update):
        if "callback_query" in update:
            await self.callback(update["callback_query"])
            return
        message = update.get("message", {})
        chat_info = message.get("chat", {})
        if not chat_info:
            return
        chat = chat_info["id"]
        thread = message.get("message_thread_id") if message.get("is_topic_message") else None
        if "video_chat_ended" in message:
            await self.disconnected(chat)
            return
        parts = message.get("text", "").strip().split(maxsplit=1)
        if not parts:
            return
        command, _, target = parts[0].lower().partition("@")
        if target and target != self.bot.identity["username"].lower():
            return
        user = message.get("from", {})
        name = " ".join(filter(None, (user.get("first_name"), user.get("last_name")))) or "Listener"
        if command == "/start":
            if chat_info["type"] == "private":
                await self.bot.welcome(chat, name)
            else:
                await self.bot.say(chat, "🎧 <b>Arrli Music Bot</b> is ready. Start a Voice Chat and use /play or /vplay.",
                                   thread, reply_markup=self.bot.start_buttons())
            return
        if command == "/help":
            await self.bot.say(chat, HELP, thread)
            return
        if command not in {"/play", "/vplay", "/queue", "/loop", *(f"/{c}" for c in CONTROL_ACTIONS)}:
            return
        if chat_info["type"] not in {"group", "supergroup"}:
            await self.bot.say(chat, "Add Arrli to a group and start a Voice Chat.",
                               reply_markup=self.bot.start_buttons())
            return
        group = self.groups.setdefault(chat, Group())
        async with group.lock:
            if command in {"/play", "/vplay"}:
                await self.request(chat, thread, group, message, parts[1] if len(parts) > 1 else "",
                                   command == "/vplay", name, user.get("id", 0))
            elif command == "/queue":
                await self.show_queue(chat, thread, group, 0)
            else:
                action = "repeat" if command == "/loop" else command[1:]
                result = await self.control(chat, thread, group, action, user.get("id", 0), message)
                await self.bot.say(chat, result, thread)

    async def request(self, chat, thread, group, message, query, video, name, user_id):
        await self.bot.delete(chat, message["message_id"])
        reply = message.get("reply_to_message") or {}
        label = f"“{escape(query[:300])}”" if query else "Telegram media"
        if self.announcements:
            pending = await self.announcements.searching(chat, label, thread)
        else:
            pending = await self.bot.say(chat, f"🎧 Searching for {label}…", thread)
        pending_id = pending["message_id"]
        try:
            if query:
                track = await find_track(query, name, video)
            else:
                track = telegram_track(reply, name, video)
            track.thread_id = thread
            if group.playing:
                group.queue.append((track, user_id))
                notice = f"➜ <b>Added To Queue At #{len(group.queue)}</b>\n\n{track_details(track)}"
                keyboard = markup([button("Close", action="close")])
                try:
                    await self.bot.say(chat, notice, thread, reply_markup=keyboard)
                    await self.bot.delete(chat, pending_id)
                except BotError:
                    await self.bot.quiet("editMessageText", chat_id=chat, message_id=pending_id,
                                         text=notice, parse_mode="HTML", reply_markup=keyboard)
            else:
                await self.begin(chat, group, track, user_id, pending_id)
        except (PlaybackError, TimeoutError) as error:
            text = str(error) if isinstance(error, PlaybackError) else "Playback timed out. Please try again."
            await self.bot.quiet("editMessageText", chat_id=chat, message_id=pending_id,
                                 text=escape(text[:1200]), parse_mode="HTML")
        except Exception as error:
            LOG.warning("Request failed in %s (%s)", chat, type(error).__name__)
            await self.bot.quiet("editMessageText", chat_id=chat, message_id=pending_id,
                                 text="Could not start playback. Check the voice chat and try again.")

    async def begin(self, chat, group, track, user_id, pending_id=None):
        key = await asyncio.wait_for(self.voice.start_track(chat, track), timeout=100)
        group.connected = True
        playing = group.playing = Playing(track, user_id, key)
        await self.bot.delete(chat, pending_id)
        fields = {
            "chat_id": chat, "caption": f"<b>{STREAM_CARD}</b>\n\n{track_details(track)}",
            "parse_mode": "HTML", "reply_markup": playing.buttons(),
        }
        if track.thread_id:
            fields["message_thread_id"] = track.thread_id
        card = None
        if track.cover and track.cover.startswith("https://"):
            card = await self.bot.quiet("sendPhoto", photo=track.cover, **fields)
        if not card:
            cover = None
            with contextlib.suppress(TimeoutError, OSError, ValueError):
                cover = await asyncio.wait_for(self.voice.cover(chat, track), 5)
            card = await self.bot.quiet("sendPhoto", photo_file=cover or ROOT / "start.jpg", **fields)
        if not card:
            fields["text"] = fields.pop("caption")
            card = await self.bot.quiet("sendMessage", **fields)
        if card:
            playing.card = card["message_id"]
            playing.progress = asyncio.create_task(self.update_progress(chat, playing))

    async def update_progress(self, chat, playing):
        while playing.card:
            await asyncio.sleep(10)
            if playing.card and not playing.paused:
                await self.refresh_card(chat, playing)

    async def refresh_card(self, chat, playing):
        if playing.card:
            await self.bot.quiet("editMessageReplyMarkup", chat_id=chat, message_id=playing.card,
                                 reply_markup=playing.buttons())

    async def clear_playing(self, chat, group):
        playing = group.playing
        group.playing = None
        if not playing:
            return
        if playing.progress:
            playing.progress.cancel()
        self.voice.relay.release(playing.relay_key)
        if playing.card:
            await self.bot.quiet("editMessageReplyMarkup", chat_id=chat, message_id=playing.card,
                                 reply_markup=markup([button("Close", action="close")]))

    async def advance(self, chat, group, repeat=False):
        current = group.playing
        await self.clear_playing(chat, group)
        if repeat and current and current.repeat:
            group.queue.appendleft((current.track, current.requester_id))
        while group.queue:
            track, user = group.queue.popleft()
            try:
                await self.begin(chat, group, track, user)
                if repeat and current and current.repeat and current.track is track:
                    group.playing.repeat = True
                    await self.refresh_card(chat, group.playing)
                return
            except Exception as error:
                LOG.warning("Skipping unavailable track in %s (%s)", chat, type(error).__name__)
                reason = f" {escape(str(error))}" if isinstance(error, PlaybackError) else ""
                await self.bot.quiet("sendMessage", chat_id=chat, text=f"Could not play <b>{escape(track.title[:250])}</b>.{reason}",
                                     parse_mode="HTML", **({"message_thread_id": track.thread_id} if track.thread_id else {}))
                if reason == " Please start the voice chat first.":
                    group.queue.clear()
                    break
        await self.leave(chat, group)

    async def leave(self, chat, group):
        if group.connected:
            group.connected = False
            await self.voice.leave(chat)

    async def finished(self, chat, playing, video):
        group = self.groups.get(chat)
        if group is None:
            return
        async with group.lock:
            if group.playing is playing and playing and playing.track.video == video:
                await self.advance(chat, group, repeat=True)

    async def disconnected(self, chat):
        group = self.groups.get(chat)
        if not group:
            return
        async with group.lock:
            group.connected = False
            group.queue.clear()
            await self.clear_playing(chat, group)

    async def show_queue(self, chat, thread, group, page, message_id=None):
        page_size = 8
        total = len(group.queue)
        if not total:
            text = "The queue is empty."
            keyboard = markup([button("Close", action="close")])
        else:
            page = min(page, (total - 1) // page_size)
            start = page * page_size
            items = itertools.islice(group.queue, start, start + page_size)
            text = f"🎧 <b>Queue · {total} waiting</b>\n\n" + "\n".join(
                f"#{i} · {escape(track.title[:180])}" for i, (track, _) in enumerate(items, start + 1)
            )
            row = []
            if page:
                row.append(button("‹ Previous", action=f"queue:{page - 1}"))
            if start + page_size < total:
                row.append(button("Next ›", action=f"queue:{page + 1}"))
            keyboard = markup(*([row] if row else []), [button("Close", action="close")])
        if message_id:
            await self.bot.quiet("editMessageText", chat_id=chat, message_id=message_id,
                                 text=text, parse_mode="HTML", reply_markup=keyboard)
        else:
            await self.bot.say(chat, text, thread, reply_markup=keyboard)

    async def control(self, chat, thread, group, action, user, message=None):
        playing = group.playing
        if not playing:
            return "Nothing is playing."
        bot_staff = self.announcements and self.announcements.can_manage(user)
        is_requester = bool(user and user == playing.requester_id)
        if not bot_staff and not is_requester and not await self.bot.admin(message or {"chat": {"id": chat}}, user):
            return "Playback controls are for the bot owner, bot admin, group admins, and the current requester."
        if action == "skip":
            await self.advance(chat, group)
        elif action == "stop":
            group.queue.clear()
            await self.clear_playing(chat, group)
            await self.leave(chat, group)
        elif action == "repeat":
            playing.repeat = not playing.repeat
            await self.refresh_card(chat, playing)
            return f"Repeat {'on' if playing.repeat else 'off'}."
        elif action == "pause" and not playing.paused:
            await self.voice.calls.pause(chat)
            playing.stored_elapsed = playing.elapsed()
            playing.paused = True
            await self.refresh_card(chat, playing)
        elif action == "resume" and playing.paused:
            await self.voice.calls.resume(chat)
            playing.started = time.monotonic()
            playing.paused = False
            await self.refresh_card(chat, playing)
        else:
            return f"Already {'paused' if playing.paused else 'playing'}."
        return {"skip": "Skipped.", "stop": "Playback stopped.", "pause": "Paused.", "resume": "Resumed."}[action]

    async def callback(self, query):
        message = query.get("message")
        if not message:
            return
        chat = message["chat"]["id"]
        thread = message.get("message_thread_id")
        message_id = message["message_id"]
        action, _, value = query.get("data", "").partition(":")
        fields = {"callback_query_id": query["id"]}
        if action == "help":
            await self.bot.quiet("answerCallbackQuery", **fields)
            await self.bot.say(chat, HELP, thread, reply_markup=markup([button("Close", action="close")]))
            return
        if action == "close" and not value:
            await self.bot.quiet("answerCallbackQuery", **fields)
            await self.bot.delete(chat, message_id)
            return
        group = self.groups.get(chat)
        if not group:
            await self.bot.quiet("answerCallbackQuery", text="Nothing is playing.", **fields)
            return
        async with group.lock:
            playing = group.playing
            if action == "queue" and value.isascii() and value.isdigit() and len(value) <= 12:
                await self.bot.quiet("answerCallbackQuery", **fields)
                await self.show_queue(chat, thread, group, int(value), message_id)
            elif action == "close":
                await self.bot.quiet("answerCallbackQuery", **fields)
                if playing and playing.card == message_id:
                    playing.card = None
                    if playing.progress:
                        playing.progress.cancel()
                await self.bot.delete(chat, message_id)
            elif playing and playing.token == value and playing.card == message_id:
                if action in CONTROL_ACTIONS:
                    try:
                        text = await self.control(chat, thread, group, action, query["from"]["id"])
                    except Exception as error:
                        LOG.warning("Playback control failed (%s)", type(error).__name__)
                        text = "Playback control failed."
                    await self.bot.quiet("answerCallbackQuery", text=text, **fields)
                elif action == "progress":
                    await self.bot.quiet("answerCallbackQuery", text=clock(playing.elapsed()), **fields)
            else:
                await self.bot.quiet("answerCallbackQuery", text="This playback card is no longer active.", **fields)
