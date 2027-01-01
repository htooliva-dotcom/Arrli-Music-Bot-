"""Connect the assistant account and prepare Telegram and YouTube media for calls."""

import asyncio
import json
import logging
import time

from pytgcalls.exceptions import NoActiveGroupCall
from pytgcalls.types import GroupCallConfig, MediaStream, VideoQuality
from telethon import errors, functions

from bot_api import BotError
from media import CHUNK_SIZE, PlaybackError, RelaySource, youtube_input

LOG = logging.getLogger(__name__)


async def check_telegram_stream(source, track):
    process = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-rw_timeout", "15000000", "-show_streams",
        "-show_format", "-of", "json", source,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 25)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    if process.returncode:
        raise PlaybackError("The Telegram media could not be read. Try sending it again.")
    info = json.loads(output)
    expected = "video" if track.video else "audio"
    if not any(
        stream.get("codec_type") == expected
        and not stream.get("disposition", {}).get("attached_pic")
        for stream in info.get("streams", [])
    ):
        raise PlaybackError(f"This file does not contain a playable {expected} stream.")
    if not track.duration:
        value = info.get("format", {}).get("duration")
        if value and value != "N/A":
            track.duration = int(float(value))


class Voice:
    def __init__(self, bot, assistant, assistant_id, calls, relay):
        self.bot = bot
        self.assistant = assistant
        self.assistant_id = assistant_id
        self.calls = calls
        self.relay = relay

    async def ensure_member(self, chat):
        member = await self.bot.quiet("getChatMember", chat_id=chat, user_id=self.assistant_id)
        if member:
            status = member["status"]
            if status == "kicked" or (status == "restricted" and not member.get("is_member")):
                raise PlaybackError("The assistant is blocked from joining this group. Check group permissions.")
            if status != "left":
                return
        try:
            invite = await self.bot.api(
                "createChatInviteLink", chat_id=chat, name="Arrli Assistant",
                member_limit=1, expire_date=int(time.time()) + 120,
            )
        except BotError:
            raise PlaybackError("Give Arrli the Invite Users admin permission or add the assistant manually.") from None
        link = invite["invite_link"]
        try:
            await self.assistant(functions.messages.ImportChatInviteRequest(link.rsplit("+", 1)[-1]))
        except errors.UserAlreadyParticipantError:
            pass
        except errors.FloodWaitError as error:
            raise PlaybackError(f"Telegram delayed the assistant invite. Try again in {error.seconds}s.") from None
        except errors.RPCError:
            raise PlaybackError("Assistant could not join this group. Check the assistant account and group permissions.") from None
        finally:
            await self.bot.quiet("revokeChatInviteLink", chat_id=chat, invite_link=link)

    async def telegram_input(self, chat, track):
        async def fetch_document():
            try:
                message = await self.assistant.get_messages(chat, ids=track.message_id)
            except (ValueError, errors.RPCError):
                raise PlaybackError("The assistant cannot read the source message. Check the group's chat history settings.") from None
            if not message or not message.document or not message.document.size:
                raise PlaybackError("The Telegram media is unavailable to the assistant. Repost it and try again.")
            return message.document

        document = await fetch_document()
        track.document_id = document.id
        if not track.duration:
            track.duration = int(next((a.duration for a in document.attributes if hasattr(a, "duration")), 0))

        async def read_chunks(offset):
            remaining = document.size - offset
            for attempt in range(2):
                current = document if not attempt else await fetch_document()
                if current.id != track.document_id or current.size != document.size:
                    raise PlaybackError("The Telegram media changed.")
                stream = self.assistant.iter_download(current, offset=offset, request_size=CHUNK_SIZE,
                                                      file_size=current.size)
                try:
                    async for chunk in stream:
                        offset += len(chunk)
                        remaining -= len(chunk)
                        yield chunk
                    return
                except errors.FileReferenceExpiredError:
                    if attempt or not remaining:
                        raise
                finally:
                    await stream.close()

        return self.relay.add(RelaySource(document.size, document.mime_type or "application/octet-stream", read_chunks))

    async def start_track(self, chat, track):
        await self.ensure_member(chat)
        key = None
        try:
            if track.message_id:
                key, source = await self.telegram_input(chat, track)
                await check_telegram_stream(source, track)
                options = {"ffmpeg_parameters": "-rw_timeout 15000000"}
            else:
                source, options = await youtube_input(track)

            if not track.video:
                options["video_flags"] = MediaStream.Flags.IGNORE
            await self.calls.play(
                chat,
                MediaStream(
                    source, video_parameters=VideoQuality.HD_720p,
                    **options,
                ),
                GroupCallConfig(auto_start=False),
            )
            return key
        except NoActiveGroupCall:
            self.relay.release(key)
            raise PlaybackError("Please start the voice chat first.") from None
        except (Exception, asyncio.CancelledError):
            self.relay.release(key)
            raise

    async def leave(self, chat):
        try:
            await self.calls.leave_call(chat)
        except Exception as error:
            LOG.debug("Could not leave %s (%s)", chat, type(error).__name__)

    async def cover(self, chat, track):
        if not track.message_id:
            return None
        try:
            message = await self.assistant.get_messages(chat, ids=track.message_id)
            if message and message.document and message.document.thumbs:
                return await self.assistant.download_media(message, file=bytes, thumb=-1)
        except (ValueError, errors.RPCError, OSError):
            return None
        return None
