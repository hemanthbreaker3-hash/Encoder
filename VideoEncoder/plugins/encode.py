import asyncio
import re

from pyrogram import filters

from .. import BOT_HANDLE, BOT_NAME, app, data
from ..utils.cmd_parser import parse_command_flags
from ..utils.database.add_user import AddUserToDatabase
from ..utils.helper import check_chat
from ..utils.tasks import handle_tasks
from ..utils.ui_style import bsc, sc


_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _has_tg_media(message) -> bool:
    return bool(
        (
            message.reply_to_message
            and (
                message.reply_to_message.video
                or message.reply_to_message.document
                or message.reply_to_message.animation
            )
        )
        or (message.video or message.document or message.animation)
    )


def _has_any_url(message, parsed: dict) -> bool:
    if parsed.get("url"):
        return True
    if message.reply_to_message:
        r_txt = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
        if _URL_RE.search(r_txt):
            return True
    return False


async def _enqueue_or_run(message, mode: str):
    data.append(message)
    if len(data) == 1:
        await handle_tasks(message, mode)
    else:
        await message.reply(
            f"⏳ {bsc('ADDED TO QUEUE')} — {sc('Position')}: <code>#{len(data)}</code>"
        )
    await asyncio.sleep(1)


@app.on_message(filters.command("dl"))
async def encode_video(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)

    parsed = parse_command_flags(message.text or message.caption)
    if _has_any_url(message, parsed):
        await _enqueue_or_run(message, "url")
        return

    if not _has_tg_media(message):
        await message.reply(
            f"╭── {bsc('⚠️ NO MEDIA FOUND!')}\n"
            f"│ {sc('Reply to a video/document or pass a URL with')} <code>/dl</code>.\n"
            f"│ ▸ {sc('Encode')}: <code>/dl -en 480p,720p -h.265</code>\n"
            f"│ ▸ {sc('Compress')}: <code>/dl -cm 480p,720p -h.264</code>\n"
            f"│ ▸ {sc('Remove Watermark')}: <code>/dl -wr tr</code> {sc('or')} <code>/dl -wr 20:15:200:60</code>\n"
            f"│ ▸ {sc('Multi-Flag')}: <code>/dl -af -wr tr -trim 00:01:00 00:05:00 -en 720p -h.265 -n Clean.mkv</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    await _enqueue_or_run(message, "tg")


@app.on_message(filters.command(["en", "encode"]))
async def quick_encode(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)

    parsed = parse_command_flags(message.text or message.caption)
    if _has_any_url(message, parsed):
        await _enqueue_or_run(message, "url")
        return

    if not _has_tg_media(message):
        await message.reply(
            f"╭── {bsc('🎬 ENCODE COMMAND USAGE')}\n"
            f"│ ▸ {sc('Reply to video')}: <code>/en 480p,720p -h.265</code>\n"
            f"│ ▸ {sc('Direct URL')}: <code>/en https://link/video.mkv 480p,720p -h.264</code>\n"
            f"│ ▸ {sc('Custom Name')}: <code>/en 720p -h.265 -n My Video.mkv</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    await _enqueue_or_run(message, "tg")


@app.on_message(filters.command(["cm", "compress"]))
async def quick_compress(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)

    parsed = parse_command_flags(message.text or message.caption)
    if _has_any_url(message, parsed):
        await _enqueue_or_run(message, "url")
        return

    if not _has_tg_media(message):
        await message.reply(
            f"╭── {bsc('🗜 COMPRESS COMMAND USAGE')}\n"
            f"│ ▸ {sc('Reply to video')}: <code>/cm 480p,720p -h.265</code>\n"
            f"│ ▸ {sc('Direct URL')}: <code>/cm https://link/video.mkv 480p,720p -h.264</code>\n"
            f"│ ▸ {sc('Custom Name')}: <code>/cm 480p -h.264 -n Small.mkv</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    await _enqueue_or_run(message, "tg")


@app.on_message(filters.command("af"))
async def audio_features(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)

    parsed = parse_command_flags(message.text or message.caption)
    if not _has_tg_media(message) and not _has_any_url(message, parsed):
        await message.reply(
            f"╭── {bsc('⚠️ NO MEDIA OR LINK FOUND!')}\n"
            f"│ {sc('Reply to a multi-audio video/file or pass a direct URL with')} <code>/af</code>.\n"
            f"│ ▸ {sc('Optional flags')}: <code>/af -en 480p,720p -h.265</code> {sc('or')} <code>/af https://... -cm 720p</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    await _enqueue_or_run(message, "af")


@app.on_message(filters.command("ddl"))
async def url_encode(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)

    parsed = parse_command_flags(message.text or message.caption)
    if not _has_any_url(message, parsed):
        await message.reply_text(
            f"╭── {bsc('🔗 DIRECT LINK ENCODE USAGE')}\n"
            f"│ ▸ <code>/ddl [url] | [optional_name]</code>\n"
            f"│ ▸ <code>/ddl [url] -en 480p,720p -h.265</code>\n"
            f"│ ▸ <code>/ddl [url] -cm 480p,720p -h.264 -n Custom.mkv</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    await _enqueue_or_run(message, "url")


@app.on_message(filters.command("batch"))
async def batch_encode(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)

    parsed = parse_command_flags(message.text or message.caption)
    has_url = _has_any_url(message, parsed)
    has_reply_doc = bool((message.reply_to_message and message.reply_to_message.document) or message.document)
    if not has_url and not has_reply_doc:
        await message.reply_text(
            f"╭── {bsc('📦 BATCH ENCODE USAGE')}\n"
            f"│ ▸ <code>/batch [url] [-en/-cm 480p,720p] [-h.264/-h.265]</code>\n"
            f"│ ▸ {sc('Or reply to an archive with')} <code>/batch -cm 480p,720p -h.265</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    await _enqueue_or_run(message, "batch")


@app.on_message(filters.command(["wr", "delogo", "remwm"]))
async def watermark_remover_cmd(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)

    parsed = parse_command_flags(message.text or message.caption)
    if _has_any_url(message, parsed):
        await _enqueue_or_run(message, "url")
        return

    if not _has_tg_media(message):
        await message.reply(
            f"╭── {bsc('🧽 WATERMARK REMOVER (-WR) USAGE')}\n"
            f"│ ▸ {sc('Interactive visual box')}: <code>/wr</code> ({sc('reply to video')})\n"
            f"│ ▸ {sc('Corner presets')}: <code>/wr tr</code>, <code>/wr tl,br</code>, <code>/wr tr:l</code>\n"
            f"│ ▸ {sc('Exact coordinates')}: <code>/wr 20:15:200:60</code>\n"
            f"│ ▸ {sc('Combine flags')}: <code>/wr tr -af -en 720p -h.265 -n Clean.mkv</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    await _enqueue_or_run(message, "tg")
