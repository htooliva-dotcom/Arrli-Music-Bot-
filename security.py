"""Per-group moderation and safety controls for Arrli Music Bot."""

import re
import sqlite3
import time
from collections import defaultdict, deque
from html import escape

from bot_api import ROOT, button, markup

GROUP_TYPES = {"group", "supergroup"}
FEATURES = {
    "antiflood": ("🌊 Anti-Flood", "Limit rapid messages"),
    "antispam": ("🚫 Anti-Spam", "Remove repeated messages and unsolicited links"),
    "antiraid": ("🛡️ Anti-Raid", "Temporarily limit non-admin messages during join surges"),
    "photodel": ("🖼️ Photo Protection", "Delete photos sent while enabled"),
    "welcome": ("👋 Welcome", "Greet new members"),
    "goodbye": ("🌙 Goodbye", "Notify when members leave"),
}


class Security:
    def __init__(self, bot, db_path=None):
        self.bot = bot
        self.db = sqlite3.connect(db_path or ROOT / "arrli-security.sqlite3")
        self.db.execute("""CREATE TABLE IF NOT EXISTS security_settings (
            chat_id INTEGER PRIMARY KEY,
            antiflood INTEGER NOT NULL DEFAULT 0,
            antispam INTEGER NOT NULL DEFAULT 0,
            antiraid INTEGER NOT NULL DEFAULT 0,
            photodel INTEGER NOT NULL DEFAULT 0,
            welcome INTEGER NOT NULL DEFAULT 0,
            goodbye INTEGER NOT NULL DEFAULT 0
        )""")
        self.messages = defaultdict(deque)
        self.repeats = defaultdict(lambda: ("", 0))
        self.joins = defaultdict(deque)
        self.raid_until = defaultdict(float)

    def settings(self, chat_id):
        row = self.db.execute(
            "SELECT antiflood, antispam, antiraid, photodel, welcome, goodbye "
            "FROM security_settings WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        return dict(zip(FEATURES, map(bool, row))) if row else {key: False for key in FEATURES}

    def set_feature(self, chat_id, feature, enabled):
        if feature not in FEATURES:
            return
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO security_settings (chat_id) VALUES (?)", (chat_id,))
            self.db.execute(
                f"UPDATE security_settings SET {feature} = ? WHERE chat_id = ?",
                (int(enabled), chat_id),
            )

    def panel(self, chat_id):
        settings = self.settings(chat_id)
        rows = []
        keys = list(FEATURES)
        for index in range(0, len(keys), 2):
            row = []
            for key in keys[index:index + 2]:
                label = FEATURES[key][0]
                row.append(button(f"{'🟢 ON' if settings[key] else '🔴 OFF'} · {label}",
                                  action=f"sec:{chat_id}:{key}"))
            rows.append(row)
        rows.append([button("🔄 Refresh", action=f"sec:{chat_id}:refresh")])
        return markup(*rows)

    async def show_panel(self, chat_id, message_id=None):
        text = (
            "🛡️ <b>ARRLI SECURITY PANEL</b>\n\n"
            "Choose the protection you want to enable for this group. "
            "Only group administrators can change these settings.\n\n"
            "<i>Anti-Raid detects a sudden join surge and briefly removes messages "
            "from non-admins; it does not ban members.</i>"
        )
        if message_id:
            await self.bot.quiet("editMessageText", chat_id=chat_id, message_id=message_id,
                                 text=text, parse_mode="HTML", reply_markup=self.panel(chat_id))
        else:
            await self.bot.say(chat_id, text, reply_markup=self.panel(chat_id))

    async def handle_callback(self, query):
        data = query.get("data", "")
        if not data.startswith("sec:"):
            return False
        message = query.get("message") or {}
        chat = message.get("chat") or {}
        try:
            _, raw_chat, feature = data.split(":", 2)
            chat_id = int(raw_chat)
        except (ValueError, TypeError):
            await self.bot.quiet("answerCallbackQuery", callback_query_id=query["id"], text="Invalid panel.")
            return True
        user_id = query.get("from", {}).get("id")
        if chat.get("id") != chat_id or chat.get("type") not in GROUP_TYPES:
            await self.bot.quiet("answerCallbackQuery", callback_query_id=query["id"], text="Invalid group.")
            return True
        if not await self.bot.admin({"chat": chat}, user_id):
            await self.bot.quiet("answerCallbackQuery", callback_query_id=query["id"],
                                 text="Group admins only.", show_alert=True)
            return True
        if feature != "refresh":
            if feature not in FEATURES:
                await self.bot.quiet("answerCallbackQuery", callback_query_id=query["id"], text="Unknown setting.")
                return True
            new_value = not self.settings(chat_id)[feature]
            self.set_feature(chat_id, feature, new_value)
        await self.bot.quiet("answerCallbackQuery", callback_query_id=query["id"], text="Security settings updated.")
        await self.show_panel(chat_id, message.get("message_id"))
        return True

    async def handle(self, update):
        callback = update.get("callback_query")
        if callback:
            return await self.handle_callback(callback)
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") not in GROUP_TYPES:
            return False
        chat_id = chat["id"]

        # Member service messages
        new_members = message.get("new_chat_members") or []
        left_member = message.get("left_chat_member")
        if new_members:
            now = time.monotonic()
            joins = self.joins[chat_id]
            for _ in new_members:
                joins.append(now)
            while joins and now - joins[0] > 30:
                joins.popleft()
            settings = self.settings(chat_id)
            if settings["antiraid"] and len(joins) >= 5:
                self.raid_until[chat_id] = now + 60
                await self.bot.say(chat_id, "🛡️ <b>Anti-Raid:</b> sudden join activity detected. Non-admin messages will be removed briefly.")
            if settings["welcome"]:
                for member in new_members[:5]:
                    name = escape(member.get("first_name") or "there")
                    await self.bot.say(chat_id, f"👋 Welcome, <b>{name}</b>!")
            return False
        if left_member and self.settings(chat_id)["goodbye"]:
            name = escape(left_member.get("first_name") or "A member")
            await self.bot.say(chat_id, f"🌙 <b>{name}</b> left the group.")
            return False

        user = message.get("from") or {}
        user_id = user.get("id")
        text = message.get("text") or message.get("caption") or ""
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text else ""
        if command == "/security":
            if not user_id or not await self.bot.admin(message, user_id):
                await self.bot.say(chat_id, "🔒 Only group administrators can open Security settings.")
            else:
                await self.show_panel(chat_id)
            return True

        if not user_id or user.get("is_bot"):
            return False
        settings = self.settings(chat_id)
        is_admin = await self.bot.admin(message, user_id)
        if is_admin:
            return False

        message_id = message.get("message_id")
        if settings["photodel"] and message.get("photo"):
            await self.bot.delete(chat_id, message_id)
            return True

        now = time.monotonic()
        if settings["antiraid"] and self.raid_until[chat_id] > now:
            await self.bot.delete(chat_id, message_id)
            return True

        key = (chat_id, user_id)
        if settings["antiflood"]:
            bucket = self.messages[key]
            bucket.append(now)
            while bucket and now - bucket[0] > 8:
                bucket.popleft()
            if len(bucket) > 6:
                await self.bot.delete(chat_id, message_id)
                return True

        if settings["antispam"] and text and not text.lstrip().startswith("/"):
            normalized = re.sub(r"\s+", " ", text).strip().lower()
            previous, count = self.repeats[key]
            count = count + 1 if normalized == previous else 1
            self.repeats[key] = (normalized, count)
            has_link = bool(re.search(r"(?:https?://|www\.|t\.me/|telegram\.me/)", normalized))
            if count >= 3 or has_link:
                await self.bot.delete(chat_id, message_id)
                return True
        return False

    def close(self):
        self.db.close()
