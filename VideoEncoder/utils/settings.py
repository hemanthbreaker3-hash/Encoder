import asyncio
import html

from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import InlineKeyboardMarkup, Message

from .. import BOT_HANDLE, BOT_NAME, LOGGER
from .database.access_db import db
from .audio_lang import format_lang_label
from .ui_style import bsc, btn, sc


async def _collect_user_summary(user_id: int) -> dict:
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
        "ft": "Fast",
        "m": "Medium",
        "md": "Medium",
        "s": "Slow",
        "sl": "Slow",
    }
    preset = p_map.get(await db.get_preset(user_id), "SuperFast")
    crf = int(await db.get_crf(user_id) or 22)

    r_map = {"OG": "Source", "1080": "1080p", "720": "720p", "576": "576p", "480": "480p", "360": "360p"}
    raw_res = str(await db.get_resolution(user_id) or "OG").strip()
    norm_res = "OG" if raw_res.upper() == "OG" else raw_res.rstrip("pP")
    resolution = r_map.get(norm_res, "Source")

    rf_map = {"4": "4", "8": "8", "16": "16", "pass": "Pass"}
    reframe = rf_map.get(await db.get_reframe(user_id), "Pass")

    bits = "10-bit" if (await db.get_bits(user_id)) is True else "8-bit"
    codec = "H.265 (HEVC)" if (await db.get_hevc(user_id)) is True else "H.264 (AVC)"
    codec_short = "H.265" if (await db.get_hevc(user_id)) is True else "H.264"
    tune = "Animation" if (await db.get_tune(user_id)) is True else "Film"
    aspect = "16:9" if (await db.get_aspect(user_id)) is True else "Source"
    cabac = (await db.get_cabac(user_id)) is True

    a_map = {"dd": "AC3", "aac": "AAC", "opus": "OPUS", "libopus": "OPUS", "vorbis": "VORBIS", "alac": "ALAC", "copy": "Source"}
    audio = a_map.get(await db.get_audio(user_id), "Source")

    bit = str(await db.get_bitrate(user_id) or "source")
    bitrate = f"{bit}k" if bit in ("400", "320", "256", "224", "192", "160", "128", "96", "64") else "Source"

    sr_map = {"44.1K": "44.1kHz", "48K": "48kHz", "source": "Source"}
    sample = sr_map.get(await db.get_samplerate(user_id), "Source")

    c_map = {"1.0": "Mono", "2.0": "Stereo", "2.1": "2.1", "5.1": "5.1", "7.1": "7.1", "source": "Source"}
    channels = c_map.get(await db.get_channels(user_id), "Source")

    hardsub = (await db.get_hardsub(user_id)) is True
    softsub = (await db.get_subtitles(user_id)) is True
    drive = (await db.get_drive(user_id)) is True
    doc = (await db.get_upload_as_doc(user_id)) is True
    meta_on = (await db.get_metadata_w(user_id)) is True
    static_wm = (await db.get_watermark(user_id)) is True
    motion_wm = (await db.get_motion_watermark(user_id)) is True
    opacity = await db.get_motion_opacity(user_id)

    thumb = await db.get_thumbnail(user_id)
    user_meta = await db.get_user_metadata(user_id)
    global_meta = await db.get_custom_metadata()
    effective_meta = user_meta or global_meta or f"{BOT_NAME} ({BOT_HANDLE})"

    user_wm = await db.get_user_watermark(user_id)
    global_wm = await db.get_custom_watermark()
    effective_wm = user_wm or global_wm or f"Encoded By {BOT_HANDLE}"

    user_caption = await db.get_user_caption(user_id)
    caption_bold = (await db.get_caption_bold(user_id)) is True
    default_audio_lang = await db.get_default_audio_lang(user_id)

    return {
        "extensions": extensions,
        "frame": frame,
        "preset": preset,
        "crf": crf,
        "resolution": resolution,
        "reframe": reframe,
        "bits": bits,
        "codec": codec,
        "codec_short": codec_short,
        "tune": tune,
        "aspect": aspect,
        "cabac": cabac,
        "audio": audio,
        "bitrate": bitrate,
        "sample": sample,
        "channels": channels,
        "hardsub": hardsub,
        "softsub": softsub,
        "drive": drive,
        "doc": doc,
        "meta_on": meta_on,
        "static_wm": static_wm,
        "motion_wm": motion_wm,
        "opacity": opacity,
        "thumb": thumb,
        "user_meta": user_meta,
        "effective_meta": effective_meta,
        "user_wm": user_wm,
        "effective_wm": effective_wm,
        "user_caption": user_caption,
        "caption_bold": caption_bold,
        "default_audio_lang": default_audio_lang,
        "cm_codec": "H.265 (HEVC)" if (await db.get_cm_hevc(user_id)) is True else "H.264 (AVC)",
        "cm_codec_short": "H.265" if (await db.get_cm_hevc(user_id)) is True else "H.264",
        "cm_bits": "10-bit" if (await db.get_cm_bits(user_id)) is True else "8-bit",
        "cm_crf": int(await db.get_cm_crf(user_id) or 28),
        "cm_preset": p_map.get(await db.get_cm_preset(user_id), "VeryFast"),
        "cm_resolution": r_map.get(
            "OG"
            if str(await db.get_cm_resolution(user_id) or "OG").strip().upper() == "OG"
            else str(await db.get_cm_resolution(user_id)).strip().rstrip("pP"),
            "Source",
        ),
        "cm_extensions": (await db.get_cm_extensions(user_id)) or "MKV",
        "cm_audio": a_map.get(await db.get_cm_audio(user_id), "AAC"),
        "cm_bitrate": (
            f"{str(await db.get_cm_bitrate(user_id))}k"
            if str(await db.get_cm_bitrate(user_id)) in ("192", "160", "128", "96", "64")
            else "Source"
        ),
    }


# Main Settings Menu (Clean Bold Tiny Small-Caps + Full Live Summary + Backup/Import)
async def OpenSettings(event: Message, user_id: int):
    try:
        s = await _collect_user_summary(user_id)
        thumb_lbl = "Custom Set" if s["thumb"] else "Auto Frame"
        cap_preview = (
            html.escape(s["user_caption"][:44] + ("…" if len(s["user_caption"]) > 44 else ""))
            if s["user_caption"]
            else "Default (Filename)"
        )
        meta_preview = html.escape(s["effective_meta"][:44]) if s["meta_on"] else "Disabled"
        wm_preview = html.escape(s["effective_wm"][:36])

        text = (
            f"╭── {bsc(f'✦ {BOT_NAME} • ENCODING SETTINGS ✦')}\n"
            f"│\n"
            f"│ {bsc('🎬 ENCODE SETTINGS (-en)')}\n"
            f"│ ▸ <code>{s['codec_short']} {s['bits']}</code> • <code>{s['resolution']}</code> • CRF <code>{s['crf']}</code> • <code>{s['preset']}</code> • <code>{s['extensions']}</code>\n"
            f"│ ▸ {sc('Audio')}: <code>{s['audio']}</code> • <code>{s['channels']}</code> • <code>{s['bitrate']}</code> • <code>{s['sample']}</code>\n"
            f"│\n"
            f"│ {bsc('🗜 COMPRESS SETTINGS (-cm)')}\n"
            f"│ ▸ <code>{s['cm_codec_short']} {s['cm_bits']}</code> • <code>{s['cm_resolution']}</code> • CRF <code>{s['cm_crf']}</code> • <code>{s['cm_preset']}</code> • <code>{s['cm_extensions']}</code>\n"
            f"│ ▸ {sc('Audio')}: <code>{s['cm_audio']}</code> • <code>{s['cm_bitrate']}</code>\n"
            f"│\n"
            f"│ {bsc('✨ EXTRAS & UPLOAD')}\n"
            f"│ ▸ {sc('Subs')}: {sc('Hard')} {'✅' if s['hardsub'] else '✖️'} | {sc('Soft')} {'✅' if s['softsub'] else '✖️'}\n"
            f"│ ▸ {sc('Target')}: <code>{'G-Drive' if s['drive'] else 'Telegram'}</code> ({'Doc' if s['doc'] else 'Video'})\n"
            f"│ ▸ {sc('Thumb')}: <code>{thumb_lbl}</code>\n"
            f"│ ▸ {sc('Meta')}: <code>{meta_preview}</code>\n"
            f"│ ▸ {sc('Caption')}: <code>{cap_preview}</code>  •  {sc('Font')}: <code>{'Bold ✅' if s['caption_bold'] else 'Normal'}</code>\n"
            f"│ ▸ {sc('WM')}: {sc('Static')} {'✅' if s['static_wm'] else '✖️'} | {sc('Motion')} {'✅' if s['motion_wm'] else '✖️'} (<code>{wm_preview}</code>, {s['opacity']}%)\n"
            f"│ ▸ {sc('Default Audio Lang')}: <code>{html.escape(format_lang_label(s['default_audio_lang']))}</code>\n"
            f"│\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        await event.edit(
            text=text,
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        btn("🎬 Encode Settings", callback_data="VideoSettings", style="primary"),
                        btn("🗜 Compress Settings", callback_data="CompressSettings", style="success"),
                    ],
                    [
                        btn("🔊 Encode Audio", callback_data="AudioSettings"),
                        btn("✨ Extras & WM", callback_data="ExtraSettings"),
                    ],
                    [
                        btn("🖼 Thumb • Meta • Cap", callback_data="uset:menu"),
                        btn("🔤 Caption Font", callback_data="uset:cap_font"),
                    ],
                    [
                        btn(
                            f"🌐 Default Audio Lang: {(s['default_audio_lang'] or 'Off').upper()}",
                            callback_data="uset:def_alang",
                            style="primary" if s["default_audio_lang"] else None,
                        ),
                    ],
                    [
                        btn("📤 Backup Settings", callback_data="uset:backup"),
                        btn("📥 Import Settings", callback_data="uset:import"),
                    ],
                    [
                        btn("♻️ Reset Defaults", callback_data="uset:reset", style="danger"),
                    ],
                    [
                        btn("✖️ Close", callback_data="closeMeh"),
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
            await event.edit(f"<b>❌ {sc('Error in OpenSettings')}:</b> <code>{html.escape(str(e))}</code>")
        except Exception:
            pass


# Per-User Manual Thumbnail, Metadata, Caption & Watermark Menu
async def UserCustomSettings(event: Message, user_id: int):
    try:
        s = await _collect_user_summary(user_id)
        thumb_lbl = "Custom Thumbnail Saved" if s["thumb"] else "Auto-Generated Frame"
        meta_lbl = html.escape(s["user_meta"]) if s["user_meta"] else f"Default ({html.escape(s['effective_meta'])})"
        cap_lbl = html.escape(s["user_caption"]) if s["user_caption"] else "Default (Output Filename)"
        wm_lbl = html.escape(s["user_wm"]) if s["user_wm"] else f"Default ({html.escape(s['effective_wm'])})"

        text = (
            f"╭── {bsc(f'✦ {BOT_NAME} • PERSONAL CUSTOMIZATION ✦')}\n"
            f"│\n"
            f"│ ▸ {bsc('🖼 Thumbnail')}: <code>{thumb_lbl}</code>\n"
            f"│ ▸ {bsc('🏷 Manual Meta')}: <code>{meta_lbl}</code>\n"
            f"│ ▸ {bsc('💧 Manual WM')}: <code>{wm_lbl}</code>\n"
            f"│ ▸ {bsc('📝 Caption')}: <code>{cap_lbl}</code>\n"
            f"│ ▸ {bsc('🔤 Caption Font')}: <code>{'Bold (Enabled ✅)' if s['caption_bold'] else 'Normal (Disabled)'}</code>\n"
            f"│\n"
            f"│ {bsc('◈ CAPTION VARIABLES')}\n"
            f"│ <code>{{filename}}</code> • <code>{{size}}</code> • <code>{{duration}}</code>\n"
            f"│ <code>{{resolution}}</code> • <code>{{codec}}</code> • <code>{{brand}}</code>\n"
            f"│ <code>{{languages}}</code> (English) • <code>{{languagesn}}</code> (Native)\n"
            f"│\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )

        rows = [
            [
                btn("🖼 Set Thumb", callback_data="uset:set_thumb"),
                btn("👁 View", callback_data="uset:view_thumb"),
                btn("🗑 Del", callback_data="uset:del_thumb"),
            ],
            [
                btn("🏷 Set Metadata", callback_data="uset:set_meta"),
                btn("🗑 Clear Meta", callback_data="uset:del_meta"),
            ],
            [
                btn("📝 Set Caption", callback_data="uset:set_cap"),
                btn("🗑 Clear Cap", callback_data="uset:del_cap"),
            ],
            [
                btn("🔤 Caption Font", callback_data="uset:cap_font"),
            ],
            [
                btn("💧 Set Watermark", callback_data="uset:set_wm"),
                btn("🗑 Clear WM", callback_data="uset:del_wm"),
            ],
            [
                btn("⬅️ Back", callback_data="OpenSettings"),
                btn("✖️ Close", callback_data="closeMeh"),
            ],
        ]
        await event.edit(text=text, disable_web_page_preview=True, reply_markup=InlineKeyboardMarkup(rows))
    except FloodWait as e:
        await asyncio.sleep(e.value)
        await UserCustomSettings(event, user_id)
    except MessageNotModified:
        pass
    except Exception as e:
        LOGGER.error(f"Error in UserCustomSettings: {e}")
        try:
            await event.edit(f"<b>❌ {sc('Error')}:</b> <code>{html.escape(str(e))}</code>")
        except Exception:
            pass




# Caption Font Settings (Bold Enable / Disable)
async def CaptionFontSettings(event: Message, user_id: int):
    try:
        bold_on = (await db.get_caption_bold(user_id)) is True
        status_lbl = "✅ Enabled (Total Caption in Bold)" if bold_on else "❌ Disabled (Normal Font)"
        preview = (
            "<b>Sample Caption • Telugu, Hindi | తెలుగు, हिन्दी</b>"
            if bold_on
            else "Sample Caption • Telugu, Hindi | తెలుగు, हिन्दी"
        )
        toggle_btn = (
            btn("❌ Disable Bold", callback_data="uset:toggle_cap_bold")
            if bold_on
            else btn("✅ Enable Bold", callback_data="uset:toggle_cap_bold")
        )

        text = (
            f"╭── {bsc(f'✦ {BOT_NAME} • CAPTION FONT ✦')}\n"
            f"│\n"
            f"│ ▸ {bsc('🔤 Bold Caption')}: <code>{status_lbl}</code>\n"
            f"│ ▸ {sc('When enabled, your entire Telegram upload caption is sent in bold font.')}\n"
            f"│ ▸ {sc('When disabled, your caption is sent in normal font.')}\n"
            f"│\n"
            f"│ {bsc('👁 PREVIEW')}\n"
            f"│ {preview}\n"
            f"│\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        rows = [
            [toggle_btn],
            [
                btn("⬅️ Back", callback_data="uset:menu"),
                btn("🏠 Settings", callback_data="OpenSettings"),
            ],
            [btn("✖️ Close", callback_data="closeMeh")],
        ]
        await event.edit(text=text, disable_web_page_preview=True, reply_markup=InlineKeyboardMarkup(rows))
    except FloodWait as e:
        await asyncio.sleep(e.value)
        await CaptionFontSettings(event, user_id)
    except MessageNotModified:
        pass
    except Exception as e:
        LOGGER.error(f"Error in CaptionFontSettings: {e}")
        try:
            await event.edit(f"<b>❌ {sc('Error')}:</b> <code>{html.escape(str(e))}</code>")
        except Exception:
            pass


# Video Settings
async def VideoSettings(event: Message, user_id: int):
    try:
        s = await _collect_user_summary(user_id)
        cabac = "✅" if s["cabac"] else "✖️"

        await event.edit(
            text=(
                f"╭── {bsc(f'✦ {BOT_NAME} • VIDEO SETTINGS ✦')}\n"
                f"│\n"
                f"│ ▸ {sc('Format')}: <code>{s['extensions']}</code>  •  {sc('Quality')}: <code>{s['resolution']}</code>\n"
                f"│ ▸ {sc('Codec')}: <code>{s['codec']}</code>  •  {sc('Depth')}: <code>{s['bits']}</code>\n"
                f"│ ▸ {sc('CRF')}: <code>{s['crf']}</code>  •  {sc('Preset')}: <code>{s['preset']}</code>  •  {sc('Tune')}: <code>{s['tune']}</code>\n"
                f"│ ▸ {sc('FPS')}: <code>{s['frame']}</code>  •  {sc('Aspect')}: <code>{s['aspect']}</code>  •  {sc('Reframe')}: <code>{s['reframe']}</code>  •  {sc('CABAC')}: {cabac}\n"
                f"│\n"
                f"╰── <i>{sc('Tap any button below to cycle its value')}</i>"
            ),
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [btn("━━ Basic Video ━━", callback_data="Watermark")],
                    [
                        btn(f"📦 Ext: {s['extensions']}", callback_data="triggerextensions"),
                        btn(f"🎨 Bits: {s['bits']}", callback_data="triggerBits"),
                    ],
                    [
                        btn(f"🎞 Codec: {s['codec_short']}", callback_data="triggerHevc"),
                        btn(f"🎚 CRF: {s['crf']}", callback_data="triggerCRF"),
                    ],
                    [
                        btn(f"📺 Quality: {s['resolution']}", callback_data="triggerResolution"),
                        btn(f"🎭 Tune: {s['tune']}", callback_data="triggertune"),
                    ],
                    [btn("━━ Advanced Video ━━", callback_data="Watermark")],
                    [
                        btn(f"⚡ Preset: {s['preset']}", callback_data="triggerPreset"),
                        btn(f"⏱ FPS: {s['frame']}", callback_data="triggerframe"),
                    ],
                    [
                        btn(f"📐 Aspect: {s['aspect']}", callback_data="triggeraspect"),
                        btn(f"🔢 Reframe: {s['reframe']}", callback_data="triggerreframe"),
                    ],
                    [btn(f"🧩 CABAC: {cabac}", callback_data="triggercabac")],
                    [
                        btn("⬅️ Back", callback_data="OpenSettings"),
                        btn("✖️ Close", callback_data="closeMeh"),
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
            await event.edit(f"<b>❌ {sc('Error in VideoSettings')}:</b> <code>{html.escape(str(e))}</code>")
        except Exception:
            pass


# Audio Settings
async def AudioSettings(event: Message, user_id: int):
    try:
        s = await _collect_user_summary(user_id)

        await event.edit(
            text=(
                f"╭── {bsc(f'✦ {BOT_NAME} • AUDIO SETTINGS ✦')}\n"
                f"│\n"
                f"│ ▸ {sc('Codec')}: <code>{s['audio']}</code>\n"
                f"│ ▸ {sc('Channels')}: <code>{s['channels']}</code>\n"
                f"│ ▸ {sc('Sample Rate')}: <code>{s['sample']}</code>\n"
                f"│ ▸ {sc('Bitrate')}: <code>{s['bitrate']}</code>\n"
                f"│\n"
                f"╰── <i>{sc('Tap any button below to cycle its value')}</i>"
            ),
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        btn("🎵 Codec", callback_data="Watermark"),
                        btn(f"{s['audio']}", callback_data="triggerAudioCodec"),
                    ],
                    [
                        btn("🔉 Channels", callback_data="Watermark"),
                        btn(f"{s['channels']}", callback_data="triggerAudioChannels"),
                    ],
                    [
                        btn("📈 Sample Rate", callback_data="Watermark"),
                        btn(f"{s['sample']}", callback_data="triggersamplerate"),
                    ],
                    [
                        btn("🎚 Bitrate", callback_data="Watermark"),
                        btn(f"{s['bitrate']}", callback_data="triggerbitrate"),
                    ],
                    [
                        btn("⬅️ Back", callback_data="OpenSettings"),
                        btn("✖️ Close", callback_data="closeMeh"),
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
            await event.edit(f"<b>❌ {sc('Error in AudioSettings')}:</b> <code>{html.escape(str(e))}</code>")
        except Exception:
            pass


# Extra Settings
async def ExtraSettings(event: Message, user_id: int):
    try:
        s = await _collect_user_summary(user_id)
        hardsub = "✅" if s["hardsub"] else "✖️"
        softsub = "✅" if s["softsub"] else "✖️"
        dest = "☁️ G-Drive" if s["drive"] else "📨 Telegram"
        up_mode = "📄 Document" if s["doc"] else "🎬 Video"
        meta = "✅" if s["meta_on"] else "✖️"
        static_wm = "✅" if s["static_wm"] else "✖️"
        motion_wm = "✅" if s["motion_wm"] else "✖️"

        await event.edit(
            text=(
                f"╭── {bsc(f'✦ {BOT_NAME} • EXTRAS & WATERMARK ✦')}\n"
                f"│\n"
                f"│ ▸ {sc('Subtitles')}: {sc('Hardsub')} {hardsub} | {sc('Softsubs')} {softsub}\n"
                f"│ ▸ {sc('Upload')}: {sc(dest)} ({sc(up_mode)})\n"
                f"│ ▸ {sc('Metadata')}: {meta} (<code>{html.escape(s['effective_meta'][:38])}</code>)\n"
                f"│ ▸ {sc('Static WM')}: {static_wm} | {sc('Motion WM')}: {motion_wm} (<code>{s['opacity']}%</code>)\n"
                f"│\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            ),
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [btn("━━ Subtitles ━━", callback_data="Watermark")],
                    [
                        btn(f"🔥 Hardsub: {hardsub}", callback_data="triggerHardsub"),
                        btn(f"📋 Copy Soft: {softsub}", callback_data="triggerSubtitles"),
                    ],
                    [btn("━━ Upload Target ━━", callback_data="Watermark")],
                    [
                        btn(dest, callback_data="triggerMode"),
                        btn(up_mode, callback_data="triggerUploadMode"),
                    ],
                    [btn("━━ Watermark & Tags ━━", callback_data="Watermark")],
                    [
                        btn(f"🏷 Metadata: {meta}", callback_data="triggerMetadata"),
                        btn(f"💧 Static WM: {static_wm}", callback_data="triggerVideo"),
                    ],
                    [
                        btn(f"🌊 Motion WM: {motion_wm}", callback_data="triggerMotion"),
                        btn(f"🔆 Opacity: {s['opacity']}%", callback_data="triggerOpacity"),
                    ],
                    [
                        btn("🖼 Edit Thumb • Meta • Cap", callback_data="uset:menu"),
                    ],
                    [
                        btn("⬅️ Back", callback_data="OpenSettings"),
                        btn("✖️ Close", callback_data="closeMeh"),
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
            await event.edit(f"<b>❌ {sc('Error in ExtraSettings')}:</b> <code>{html.escape(str(e))}</code>")
        except Exception:
            pass


# Dedicated Compress Settings (-cm / /cm) Sub-Menu
async def CompressSettings(event: Message, user_id: int):
    try:
        s = await _collect_user_summary(user_id)
        text = (
            f"╭── {bsc(f'✦ {BOT_NAME} • COMPRESS SETTINGS (-cm) ✦')}\n"
            f"│ <i>{sc('Applied only when using')} <code>-cm</code> {sc('or')} <code>/cm</code></i>\n"
            f"│\n"
            f"│ ▸ {sc('Codec')}: <code>{s['cm_codec']}</code> ({s['cm_bits']})\n"
            f"│ ▸ {sc('CRF')}: <code>{s['cm_crf']}</code>  •  {sc('Preset')}: <code>{s['cm_preset']}</code>\n"
            f"│ ▸ {sc('Resolution')}: <code>{s['cm_resolution']}</code>  •  {sc('Format')}: <code>{s['cm_extensions']}</code>\n"
            f"│ ▸ {sc('Audio')}: <code>{s['cm_audio']}</code>  •  {sc('Bitrate')}: <code>{s['cm_bitrate']}</code>\n"
            f"│\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        await event.edit(
            text=text,
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        btn(f"🎞 Codec: {s['cm_codec_short']}", callback_data="triggerCmHevc", style="primary"),
                        btn(f"🎨 Bits: {s['cm_bits']}", callback_data="triggerCmBits"),
                    ],
                    [
                        btn(f"🎚 CRF: {s['cm_crf']}", callback_data="triggerCmCRF", style="success"),
                        btn(f"⚡ Preset: {s['cm_preset']}", callback_data="triggerCmPreset"),
                    ],
                    [
                        btn(f"📺 Quality: {s['cm_resolution']}", callback_data="triggerCmResolution"),
                        btn(f"📦 Format: {s['cm_extensions']}", callback_data="triggerCmExtensions"),
                    ],
                    [
                        btn(f"🎵 Audio: {s['cm_audio']}", callback_data="triggerCmAudio"),
                        btn(f"🔊 Bitrate: {s['cm_bitrate']}", callback_data="triggerCmBitrate"),
                    ],
                    [
                        btn("⬅️ Back", callback_data="OpenSettings"),
                        btn("✖️ Close", callback_data="closeMeh", style="danger"),
                    ],
                ]
            ),
        )
    except FloodWait as e:
        await asyncio.sleep(e.value)
        await CompressSettings(event, user_id)
    except MessageNotModified:
        pass
    except Exception as err:
        LOGGER.error(f"CompressSettings error: {err}")


async def DefaultAudioLangSettings(event: Message, user_id: int):
    try:
        cur = await db.get_default_audio_lang(user_id)
        cur_lbl = format_lang_label(cur)
        presets = [
            [("🇮🇳 Telugu", "tel"), ("🇮🇳 Hindi", "hin"), ("🇮🇳 Tamil", "tam")],
            [("🇬🇧 English", "eng"), ("🇯🇵 Japanese", "jpn"), ("🇮🇳 Malayalam", "mal")],
            [("🇮🇳 Kannada", "kan"), ("🇰🇷 Korean", "kor"), ("🇮🇳 Bengali", "ben")],
        ]
        rows = []
        for prow in presets:
            r = []
            for lbl, code in prow:
                active = (cur == code)
                r.append(
                    btn(
                        f"{'✅ ' if active else ''}{lbl}",
                        callback_data=f"uset:set_def_alang:{code}",
                        style="success" if active else "primary",
                    )
                )
            rows.append(r)
        rows.append([
            btn("✏️ Custom ISO Code", callback_data="uset:set_def_alang_custom", style="primary"),
            btn("🚫 Disable (Off)", callback_data="uset:clear_def_alang", style="danger"),
        ])
        rows.append([btn("⬅️ Back to Settings", callback_data="Settings")])

        text = (
            f"╭── {bsc(f'🌐 {BOT_NAME} • DEFAULT AUDIO LANGUAGE')}\n"
            f"│\n"
            f"│ ▸ {sc('Active Default')}: <code>{html.escape(cur_lbl)}</code>\n"
            f"│\n"
            f"│ {sc('Whenever ANY task (encode, compress, lossless copy, trim, rename, merge, addaudio, addsub, sample) finds an audio track with NO language tag (or UND), this language is applied automatically.')}\n"
            f"│ <i>{sc('Tracks that already have a real language tag are always preserved untouched.')}</i>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        await event.edit(text=text, disable_web_page_preview=True, reply_markup=InlineKeyboardMarkup(rows))
    except FloodWait as e:
        await asyncio.sleep(e.value)
        await DefaultAudioLangSettings(event, user_id)
    except MessageNotModified:
        pass
    except Exception as e:
        LOGGER.error(f"Error in DefaultAudioLangSettings: {e}")
