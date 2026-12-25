from pyrogram import Client, filters
from pyrogram.types import Message

from .. import BOT_HANDLE, BOT_NAME
from ..utils.database.access_db import db
from ..utils.database.add_user import AddUserToDatabase
from ..utils.helper import check_chat, output
from ..utils.settings import OpenSettings


@Client.on_message(filters.command("reset"))
async def reset(bot: Client, update: Message):
    c = await check_chat(update, chat="Both")
    if not c:
        return
    await db.delete_user(update.from_user.id)
    await db.add_user(update.from_user.id)
    await update.reply(
        text=f"<b>✅ {BOT_NAME} — Settings reset to defaults!</b>",
        reply_markup=output,
    )


@Client.on_message(filters.command("settings"))
async def settings_handler(bot: Client, event: Message):
    c = await check_chat(event, chat="Both")
    if not c:
        return
    await AddUserToDatabase(bot, event)
    editable = await event.reply_text("<b>⚙️ Loading settings panel...</b>")
    await OpenSettings(editable, user_id=event.from_user.id)


@Client.on_message(filters.command("vset"))
async def settings_viewer(bot: Client, event: Message):
    c = await check_chat(event, chat="Both")
    if not c:
        return
    await AddUserToDatabase(bot, event)

    if event.reply_to_message and event.reply_to_message.from_user:
        user_id = event.reply_to_message.from_user.id
    elif len(event.command) == 1:
        user_id = event.from_user.id
    else:
        try:
            user_id = int(event.command[1])
        except ValueError:
            await event.reply_text("<b>❌ Invalid User ID.</b>\nUsage: <code>/vset [user_id]</code>")
            return

    reframe_map = {"4": "4", "8": "8", "16": "16"}
    reframe = reframe_map.get(await db.get_reframe(user_id), "Pass")

    frame_map = {
        "ntsc": "NTSC",
        "pal": "PAL",
        "film": "FILM",
        "23.976": "23.976",
        "30": "30",
        "60": "60",
    }
    frame = frame_map.get(await db.get_frame(user_id), "Source")

    preset_map = {
        "uf": "UltraFast",
        "sf": "SuperFast",
        "vf": "VeryFast",
        "f": "Fast",
        "m": "Medium",
        "s": "Slow",
        "sl": "Slower",
        "vs": "VerySlow",
    }
    pre = preset_map.get(await db.get_preset(user_id), "SuperFast")

    crf = await db.get_crf(user_id)

    res_map = {
        "OG": "Source",
        "1080": "1080p",
        "720": "720p",
        "576": "576p",
        "540": "540p",
        "480": "480p",
        "360": "360p",
        "240": "240p",
        "1440": "2K",
        "2160": "4K",
    }
    res = res_map.get(await db.get_resolution(user_id), "Source")

    ex = await db.get_extensions(user_id)
    extensions = ex if ex in ("MP4", "MKV", "AVI") else "MKV"

    audio_map = {
        "dd": "AC3",
        "aac": "AAC",
        "vorbis": "VORBIS",
        "alac": "ALAC",
        "opus": "OPUS",
        "copy": "Source",
    }
    audio = audio_map.get(await db.get_audio(user_id), "Source")

    bit = await db.get_bitrate(user_id)
    bitrate = f"{bit}K" if bit in ("400", "320", "256", "224", "192", "160", "128") else "Source"

    sr_map = {"44.1K": "44.1kHz", "48K": "48kHz"}
    sample = sr_map.get(await db.get_samplerate(user_id), "Source")

    ch_map = {"1.0": "Mono", "2.0": "Stereo", "2.1": "2.1", "5.1": "5.1", "7.1": "7.1"}
    channels = ch_map.get(await db.get_channels(user_id), "Source")

    m = await db.get_metadata_w(user_id)
    metadata = f"{BOT_NAME} ({BOT_HANDLE})" if m else "Disabled"

    hevc_on = (await db.get_hevc(user_id)) is True
    aspect_on = (await db.get_aspect(user_id)) is True
    tune_on = (await db.get_tune(user_id)) is True
    bits_on = (await db.get_bits(user_id)) is True
    cabac_on = (await db.get_cabac(user_id)) is True
    hardsub_on = (await db.get_hardsub(user_id)) is True
    softsub_on = (await db.get_subtitles(user_id)) is True
    wm_on = (await db.get_watermark(user_id)) is True
    motion_on = (await db.get_motion_watermark(user_id)) is True
    opacity = await db.get_motion_opacity(user_id)
    drive_on = (await db.get_drive(user_id)) is True
    doc_on = (await db.get_upload_as_doc(user_id)) is True

    vset = (
        f"<b>⚙️ {BOT_NAME} — Active Encode Settings</b>\n\n"
        f"<b>🎬 Video Settings</b>\n"
        f"• <b>Format:</b> <code>{extensions}</code> | <b>Quality:</b> <code>{res}</code>\n"
        f"• <b>Codec:</b> <code>{'H.265 (HEVC)' if hevc_on else 'H.264 (AVC)'}</code> | <b>Bits:</b> <code>{'10-bit' if bits_on else '8-bit'}</code>\n"
        f"• <b>Preset:</b> <code>{pre}</code> | <b>CRF:</b> <code>{crf}</code>\n"
        f"• <b>Tune:</b> <code>{'Animation' if tune_on else 'Film'}</code> | <b>Aspect:</b> <code>{'16:9' if aspect_on else 'Source'}</code>\n"
        f"• <b>FPS:</b> <code>{frame}</code> | <b>Reframe:</b> <code>{reframe}</code> | <b>CABAC:</b> {'✅' if cabac_on else '❌'}\n\n"
        f"<b>🔊 Audio Settings</b>\n"
        f"• <b>Codec:</b> <code>{audio}</code> | <b>Channels:</b> <code>{channels}</code>\n"
        f"• <b>Bitrate:</b> <code>{bitrate}</code> | <b>Sample Rate:</b> <code>{sample}</code>\n\n"
        f"<b>📜 Subtitles &amp; Watermark</b>\n"
        f"• <b>Hardsub:</b> {'✅' if hardsub_on else '❌'} | <b>Copy Softsubs:</b> {'✅' if softsub_on else '❌'}\n"
        f"• <b>Metadata:</b> <code>{metadata}</code>\n"
        f"• <b>Static WM:</b> {'✅' if wm_on else '❌'} | <b>Motion WM:</b> {'✅' if motion_on else '❌'} (Opacity: <code>{opacity}%</code>)\n\n"
        f"<b>📤 Upload Target</b>\n"
        f"• <b>Destination:</b> <code>{'Google Drive' if drive_on else 'Telegram'}</code> | <b>Mode:</b> <code>{'Document' if doc_on else 'Video'}</code>\n\n"
        f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
    )
    await event.reply_text(vset, reply_markup=output)
