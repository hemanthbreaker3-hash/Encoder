import asyncio

from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from .. import BOT_HANDLE, BOT_NAME, LOGGER
from .database.access_db import db


# Main Settings Menu
async def OpenSettings(event: Message, user_id: int):
    try:
        await event.edit(
            text=(
                f"<b>⚙️ {BOT_NAME} — Settings Panel</b>\n\n"
                f"Select a category below to customize your encoding pipeline.\n\n"
                f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
            ),
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("🎬 Video", callback_data="VideoSettings"),
                        InlineKeyboardButton("🔊 Audio", callback_data="AudioSettings"),
                    ],
                    [
                        InlineKeyboardButton("✨ Extras & WM", callback_data="ExtraSettings"),
                        InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
                    ],
                ]
            ),
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
        await OpenSettings(event, user_id)
    except MessageNotModified:
        pass
    except Exception as e:
        LOGGER.error(f"Error in OpenSettings: {e}")
        try:
            await event.edit(f"<b>❌ Error in OpenSettings:</b> <code>{e}</code>")
        except Exception:
            pass


# Video Settings
async def VideoSettings(event: Message, user_id: int):
    try:
        ex = await db.get_extensions(user_id)
        extensions = ex if ex in ("MP4", "MKV", "AVI") else "MKV"

        fr_map = {
            "ntsc": "NTSC",
            "pal": "PAL",
            "film": "FILM",
            "23.976": "23.976",
            "30": "30",
            "60": "60",
            "source": "Source",
        }
        frame = fr_map.get(await db.get_frame(user_id), "Source")

        p_map = {
            "uf": "UltraFast",
            "sf": "SuperFast",
            "vf": "VeryFast",
            "f": "Fast",
            "m": "Medium",
            "s": "Slow",
        }
        pre = p_map.get(await db.get_preset(user_id), "SuperFast")

        crf = await db.get_crf(user_id)

        r_map = {"OG": "Source", "1080": "1080p", "720": "720p", "576": "576p", "480": "480p"}
        res = r_map.get(await db.get_resolution(user_id), "Source")

        rf_map = {"4": "4", "8": "8", "16": "16", "pass": "Pass"}
        reframe = rf_map.get(await db.get_reframe(user_id), "Pass")

        bits = "10-bit" if (await db.get_bits(user_id)) is True else "8-bit"
        codec = "H.265" if (await db.get_hevc(user_id)) is True else "H.264"
        tune = "Animation" if (await db.get_tune(user_id)) is True else "Film"
        aspect = "16:9" if (await db.get_aspect(user_id)) is True else "Source"
        cabac = "✅" if (await db.get_cabac(user_id)) is True else "❌"

        await event.edit(
            text=(
                f"<b>🎬 {BOT_NAME} — Video Settings</b>\n\n"
                f"Tap any option below to cycle its value.\n\n"
                f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
            ),
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("━━ Basic Video ━━", callback_data="Watermark")],
                    [
                        InlineKeyboardButton(f"📦 Ext: {extensions}", callback_data="triggerextensions"),
                        InlineKeyboardButton(f"🎨 Bits: {bits}", callback_data="triggerBits"),
                    ],
                    [
                        InlineKeyboardButton(f"🎞 Codec: {codec}", callback_data="triggerHevc"),
                        InlineKeyboardButton(f"🎚 CRF: {crf}", callback_data="triggerCRF"),
                    ],
                    [
                        InlineKeyboardButton(f"📺 Quality: {res}", callback_data="triggerResolution"),
                        InlineKeyboardButton(f"🎭 Tune: {tune}", callback_data="triggertune"),
                    ],
                    [InlineKeyboardButton("━━ Advanced Video ━━", callback_data="Watermark")],
                    [
                        InlineKeyboardButton(f"⚡ Preset: {pre}", callback_data="triggerPreset"),
                        InlineKeyboardButton(f"⏱ FPS: {frame}", callback_data="triggerframe"),
                    ],
                    [
                        InlineKeyboardButton(f"📐 Aspect: {aspect}", callback_data="triggeraspect"),
                        InlineKeyboardButton(f"🔢 Reframe: {reframe}", callback_data="triggerreframe"),
                    ],
                    [InlineKeyboardButton(f"🧩 CABAC: {cabac}", callback_data="triggercabac")],
                    [
                        InlineKeyboardButton("⬅️ Back", callback_data="OpenSettings"),
                        InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
                    ],
                ]
            ),
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
        await VideoSettings(event, user_id)
    except MessageNotModified:
        pass
    except Exception as e:
        LOGGER.error(f"Error in VideoSettings: {e}")
        try:
            await event.edit(f"<b>❌ Error in VideoSettings:</b> <code>{e}</code>")
        except Exception:
            pass


# Audio Settings
async def AudioSettings(event: Message, user_id: int):
    try:
        a_map = {"dd": "AC3", "aac": "AAC", "opus": "OPUS", "vorbis": "VORBIS", "alac": "ALAC", "copy": "Source"}
        audio = a_map.get(await db.get_audio(user_id), "Source")

        bit = await db.get_bitrate(user_id)
        bitrate = f"{bit}k" if bit in ("400", "320", "256", "224", "192", "160", "128") else "Source"

        sr_map = {"44.1K": "44.1kHz", "48K": "48kHz", "source": "Source"}
        sample = sr_map.get(await db.get_samplerate(user_id), "Source")

        c_map = {"1.0": "Mono", "2.0": "Stereo", "2.1": "2.1", "5.1": "5.1", "7.1": "7.1", "source": "Source"}
        channels = c_map.get(await db.get_channels(user_id), "Source")

        await event.edit(
            text=(
                f"<b>🔊 {BOT_NAME} — Audio Settings</b>\n\n"
                f"Tap any option below to adjust audio encoding.\n\n"
                f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
            ),
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("🎵 Codec", callback_data="Watermark"),
                        InlineKeyboardButton(f"{audio}", callback_data="triggerAudioCodec"),
                    ],
                    [
                        InlineKeyboardButton("🔉 Channels", callback_data="Watermark"),
                        InlineKeyboardButton(f"{channels}", callback_data="triggerAudioChannels"),
                    ],
                    [
                        InlineKeyboardButton("📈 Sample Rate", callback_data="Watermark"),
                        InlineKeyboardButton(f"{sample}", callback_data="triggersamplerate"),
                    ],
                    [
                        InlineKeyboardButton("🎚 Bitrate", callback_data="Watermark"),
                        InlineKeyboardButton(f"{bitrate}", callback_data="triggerbitrate"),
                    ],
                    [
                        InlineKeyboardButton("⬅️ Back", callback_data="OpenSettings"),
                        InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
                    ],
                ]
            ),
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
        await AudioSettings(event, user_id)
    except MessageNotModified:
        pass
    except Exception as e:
        LOGGER.error(f"Error in AudioSettings: {e}")
        try:
            await event.edit(f"<b>❌ Error in AudioSettings:</b> <code>{e}</code>")
        except Exception:
            pass


# Extra Settings
async def ExtraSettings(event: Message, user_id: int):
    try:
        hardsub = "✅" if (await db.get_hardsub(user_id)) is True else "❌"
        softsub = "✅" if (await db.get_subtitles(user_id)) is True else "❌"
        dest = "☁️ G-Drive" if (await db.get_drive(user_id)) is True else "📨 Telegram"
        up_mode = "📄 Document" if (await db.get_upload_as_doc(user_id)) is True else "🎬 Video"
        meta = "✅" if (await db.get_metadata_w(user_id)) is True else "❌"
        static_wm = "✅" if (await db.get_watermark(user_id)) is True else "❌"
        motion_wm = "✅" if (await db.get_motion_watermark(user_id)) is True else "❌"
        opacity = await db.get_motion_opacity(user_id)

        await event.edit(
            text=(
                f"<b>✨ {BOT_NAME} — Extras &amp; Watermark</b>\n\n"
                f"Configure subtitles, upload destination, and {BOT_NAME} watermarks.\n\n"
                f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
            ),
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("━━ Subtitles ━━", callback_data="Watermark")],
                    [
                        InlineKeyboardButton(f"🔥 Hardsub: {hardsub}", callback_data="triggerHardsub"),
                        InlineKeyboardButton(f"📋 Copy Soft: {softsub}", callback_data="triggerSubtitles"),
                    ],
                    [InlineKeyboardButton("━━ Upload Target ━━", callback_data="Watermark")],
                    [
                        InlineKeyboardButton(dest, callback_data="triggerMode"),
                        InlineKeyboardButton(up_mode, callback_data="triggerUploadMode"),
                    ],
                    [InlineKeyboardButton("━━ Watermark & Tags ━━", callback_data="Watermark")],
                    [
                        InlineKeyboardButton(f"🏷 Metadata: {meta}", callback_data="triggerMetadata"),
                        InlineKeyboardButton(f"💧 Static WM: {static_wm}", callback_data="triggerVideo"),
                    ],
                    [
                        InlineKeyboardButton(f"🌊 Motion WM: {motion_wm}", callback_data="triggerMotion"),
                        InlineKeyboardButton(f"🔆 Opacity: {opacity}%", callback_data="triggerOpacity"),
                    ],
                    [
                        InlineKeyboardButton("⬅️ Back", callback_data="OpenSettings"),
                        InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
                    ],
                ]
            ),
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
        await ExtraSettings(event, user_id)
    except MessageNotModified:
        pass
    except Exception as e:
        LOGGER.error(f"Error in ExtraSettings: {e}")
        try:
            await event.edit(f"<b>❌ Error in ExtraSettings:</b> <code>{e}</code>")
        except Exception:
            pass
