"""Owner-controlled broadcasts and Searching custom emoji settings."""

import asyncio
import re
import sqlite3
import time
from dataclasses import dataclass
from uuid import uuid4

from bot_api import ROOT, BotError, button, markup

AUDIENCES = {"users": "Users", "groups": "Groups", "both": "Users and Groups"}
GROUP_TYPES = {"group", "supergroup"}
BROADCAST_ADMIN_IDS = {1959204357, 8672107673}


@dataclass
class Draft:
    chat_id: int
    message_id: int
    created: float
    audience: str | None = None


class Announcements:
    def __init__(self, bot, owner_id, db_path=None):
        self.bot = bot
        self.owner_id = owner_id
        self.db = sqlite3.connect(db_path or ROOT / f"arrli-{bot.identity['id']}.sqlite3")
        self.db.execute("CREATE TABLE IF NOT EXISTS recipients (id INTEGER PRIMARY KEY, kind TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS emoji (position INTEGER PRIMARY KEY, emoji_id TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS bot_admin (slot INTEGER PRIMARY KEY CHECK (slot = 1), user_id INTEGER NOT NULL)")
        row = self.db.execute("SELECT user_id FROM bot_admin WHERE slot = 1").fetchone()
        self.admin_id = row[0] if row else None
        self.drafts = {}
        self.sending = False

    def can_manage(self, user_id):
        return bool(user_id and (user_id == self.owner_id or user_id == self.admin_id or user_id in BROADCAST_ADMIN_IDS))

    def update_admin(self, user_id):
        if self.admin_id and self.admin_id != user_id:
            self.drafts.pop(self.admin_id, None)
        with self.db:
            if user_id:
                self.db.execute("INSERT OR REPLACE INTO bot_admin VALUES (1, ?)", (user_id,))
            else:
                self.db.execute("DELETE FROM bot_admin WHERE slot = 1")
        self.admin_id = user_id

    async def manage_admin(self, chat_id, command, argument):
        if command == "/admin":
            status = f"Admin ID · <code>{self.admin_id}</code>" if self.admin_id else "No bot admin is set."
        elif command == "/deladmin":
            self.update_admin(None)
            status = "Bot admin access removed."
        elif not re.fullmatch(r"[1-9][0-9]{0,15}", argument):
            status = "Usage: /setadmin TELEGRAM_ID. Ask your admin to send /id to Arrli."
        elif int(argument) == self.owner_id:
            status = "This is the owner ID. Enter your admin’s Telegram ID."
        else:
            self.update_admin(int(argument))
            status = f"Bot admin set · <code>{self.admin_id}</code>"
        await self.bot.say(chat_id, status)

    def track_chat(self, chat):
        kind = chat.get("type")
        if kind == "private" or kind in GROUP_TYPES:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO recipients VALUES (?, ?)", (chat["id"], kind))

    def forget(self, chat_id):
        with self.db:
            self.db.execute("DELETE FROM recipients WHERE id = ?", (chat_id,))

    def recipients(self, audience):
        kinds = {"users": ("private",), "groups": ("group", "supergroup"), "both": ("private", "group", "supergroup")}
        selected = kinds[audience]
        placeholders = ",".join("?" for _ in selected)
        return [row[0] for row in self.db.execute(
            f"SELECT id FROM recipients WHERE kind IN ({placeholders}) ORDER BY id", selected
        )]

    def apply_emoji(self, message):
        entities = message.get("entities") or message.get("caption_entities") or []
        ids = [value for entry in entities if entry.get("type") == "custom_emoji"
               and (value := entry.get("custom_emoji_id", "")).isascii() and value.isdecimal()]
        if not ids:
            return False
        with self.db:
            self.db.execute("DELETE FROM emoji")
            self.db.executemany("INSERT INTO emoji VALUES (?, ?)", enumerate(ids[:2]))
        return True

    async def searching(self, chat, label, thread):
        ids = [row[0] for row in self.db.execute("SELECT emoji_id FROM emoji ORDER BY position")]
        if ids:
            prefix = f'<tg-emoji emoji-id="{ids[0]}">🎵</tg-emoji>'
            suffix = f' <tg-emoji emoji-id="{ids[1]}">⭐</tg-emoji>' if len(ids) > 1 else ""
            try:
                return await self.bot.say(chat, f"{prefix} Searching for {label}{suffix}…", thread)
            except BotError as error:
                if error.code != 400:
                    raise
        return await self.bot.say(chat, f"🎧 Searching for {label}…", thread)

    async def handle(self, update):
        callback = update.get("callback_query")
        if callback:
            if callback.get("data", "").startswith("bc:"):
                await self.callback(callback)
                return True
            return False

        membership = update.get("my_chat_member")
        if membership:
            chat = membership["chat"]
            new = membership["new_chat_member"]
            if new["status"] in {"member", "administrator", "creator"} or new.get("is_member"):
                self.track_chat(chat)
            else:
                self.forget(chat["id"])
            return True

        message = update.get("message")
        if not message:
            return False
        chat = message["chat"]
        self.track_chat(chat)
        if message.get("migrate_to_chat_id"):
            self.forget(chat["id"])
            self.track_chat({"id": message["migrate_to_chat_id"], "type": "supergroup"})
        if chat["type"] != "private":
            return False
        words = message.get("text", "").split(maxsplit=1)
        if not words:
            return False
        command, _, target = words[0].lower().partition("@")
        if target and target != self.bot.identity["username"].lower():
            return False
        user_id = message.get("from", {}).get("id")
        if command == "/id":
            await self.bot.say(chat["id"], f"Your Telegram ID · <code>{user_id}</code>")
            return True
        if command in {"/setadmin", "/deladmin", "/admin"}:
            if user_id and user_id == self.owner_id:
                argument = words[1].strip() if len(words) > 1 else ""
                await self.manage_admin(chat["id"], command, argument)
            return True
        if command not in {"/broadcast", "/emoji"}:
            return False
        if not self.can_manage(user_id):
            return True

        source = message.get("reply_to_message", {})
        if command == "/emoji":
            if len(words) > 1 and words[1].lower() == "reset":
                with self.db:
                    self.db.execute("DELETE FROM emoji")
                await self.bot.say(chat["id"], "Searching emoji reset.")
            elif self.apply_emoji(source):
                await self.bot.say(chat["id"], "Searching emoji saved.")
            else:
                await self.bot.say(chat["id"], "Reply with /emoji to a message containing one or two custom emoji.")
        elif self.sending:
            await self.bot.say(chat["id"], "A broadcast is already running.")
        elif source.get("message_id"):
            await self.preview(chat["id"], source["message_id"])
        else:
            await self.bot.say(chat["id"], "Send your announcement here, then reply to it with /broadcast.")
        return True

    async def preview(self, chat_id, message_id):
        try:
            await self.bot.api("copyMessage", chat_id=chat_id, from_chat_id=chat_id, message_id=message_id)
        except BotError:
            await self.bot.say(chat_id, "Telegram could not copy that message. Try text, a photo, or a video.")
            return
        key = uuid4().hex[:16]
        if not self.can_manage(chat_id):
            return
        self.drafts[chat_id] = (key, Draft(chat_id, message_id, time.monotonic()))
        await self.bot.say(chat_id, "Broadcast preview above. Choose the recipients.",
                           reply_markup=markup(
                               [button("Users", action=f"bc:{key}:users"),
                                button("Groups", action=f"bc:{key}:groups"),
                                button("Both", action=f"bc:{key}:both")],
                               [button("Cancel", action=f"bc:{key}:cancel")],
                           ))

    async def callback(self, query):
        message = query.get("message") or {}
        chat = message.get("chat", {})
        fields = {"callback_query_id": query["id"]}
        user_id = query["from"]["id"]
        if not self.can_manage(user_id) or chat.get("type") != "private" or chat.get("id") != user_id:
            await self.bot.quiet("answerCallbackQuery", text="Owner or bot admin only.", **fields)
            return
        _, _, action_key = query["data"].partition(":")
        key, _, action = action_key.partition(":")
        selected = self.drafts.get(user_id)
        if not selected or selected[0] != key or time.monotonic() - selected[1].created > 900:
            await self.bot.quiet("answerCallbackQuery", text="This draft expired. Start a new broadcast.", **fields)
            return
        _, draft = selected
        chat_id = draft.chat_id
        edit = {"chat_id": chat_id, "message_id": message["message_id"]}
        if action == "cancel":
            self.drafts.pop(user_id, None)
            await self.bot.quiet("answerCallbackQuery", **fields)
            await self.bot.quiet("editMessageText", text="Broadcast cancelled.", **edit)
        elif action in AUDIENCES:
            draft.audience = action
            count = len(self.recipients(action))
            await self.bot.quiet("answerCallbackQuery", **fields)
            await self.bot.quiet(
                "editMessageText", text=f"Send to {AUDIENCES[action]} · {count} recipients?", **edit,
                reply_markup=markup(
                    [button("Confirm", action=f"bc:{key}:send"), button("Cancel", action=f"bc:{key}:cancel")]
                ),
            )
        elif action == "send" and draft.audience and not self.sending:
            targets = self.recipients(draft.audience)
            self.drafts.pop(user_id, None)
            self.sending = True
            try:
                await self.bot.quiet("answerCallbackQuery", **fields)
                await self.bot.quiet("editMessageText", text=f"Broadcasting to {len(targets)} recipients…", **edit)
                await self.send(chat_id, draft.message_id, targets)
            finally:
                self.sending = False
        else:
            await self.bot.quiet("answerCallbackQuery", text="This action is unavailable.", **fields)

    async def send(self, owner_chat, message_id, targets):
        sent = failed = 0
        for target in targets:
            if not self.can_manage(owner_chat):
                await self.bot.say(owner_chat, f"Broadcast stopped.\nSent · {sent}\nFailed · {failed}")
                return
            for attempt in range(3):
                if not self.can_manage(owner_chat):
                    break
                try:
                    await self.bot.api("copyMessage", chat_id=target, from_chat_id=owner_chat, message_id=message_id)
                except BotError as error:
                    if error.code == 429 and attempt < 2:
                        await asyncio.sleep(error.retry_after or 2)
                        continue
                    if error.code == 403 or (error.code == 400 and str(error).lower() == "bad request: chat not found"):
                        self.forget(target)
                    failed += 1
                else:
                    sent += 1
                break
            await asyncio.sleep(0.09)
        await self.bot.say(owner_chat, f"Broadcast complete.\nSent · {sent}\nFailed · {failed}")
