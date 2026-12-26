import datetime
import json
import os
import signal

from pyrogram import Client, enums, filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import CallbackQuery

from .. import BOT_HANDLE, BOT_NAME, LOGGER, app, download_dir, log, owner, sudo_users
from ..plugins.queue import queue_answer
from ..utils.database.access_db import db
from ..utils.settings import AudioSettings, CompressSettings, ExtraSettings, OpenSettings, VideoSettings
from ..utils.task_tracker import clear_task, progress_buttons, render_live_progress_card
from ..utils.ui_style import bsc, sc
from ..video_utils.audio_selector import sessions
from ..video_utils.wm_remover import wr_sessions
from .start import showw_status


@app.on_callback_query(~filters.regex("^(status|set_thumb|del_thumb|panel:|uset:|mytask:|mtool:)"))
async def callback_handlers(bot: Client, cb: CallbackQuery):
    try:
        if cb.from_user and cb.data and (
            cb.data.startswith("trigger")
            or cb.data in ("OpenSettings", "VideoSettings", "CompressSettings", "AudioSettings", "ExtraSettings")
        ):
            await db.add_user(cb.from_user.id)
        # Close Button
        if cb.data == "closeMeh":
            await cb.answer()
            try:
                await cb.message.delete(revoke=True)
            except Exception:
                pass
            return

        # Settings Navigation
        elif cb.data == "VideoSettings":
            await cb.answer()
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "CompressSettings":
            await cb.answer()
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "OpenSettings":
            await cb.answer()
            await OpenSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "AudioSettings":
            await cb.answer()
            await AudioSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "ExtraSettings":
            await cb.answer()
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerMode":
            cur = await db.get_drive(cb.from_user.id)
            await db.set_drive(cb.from_user.id, drive=not cur)
            await cb.answer("Upload destination updated!")
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerUploadMode":
            cur = await db.get_upload_as_doc(cb.from_user.id)
            await db.set_upload_as_doc(cb.from_user.id, upload_as_doc=not cur)
            await cb.answer("Upload format updated!")
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerResize":
            cur = await db.get_resize(cb.from_user.id)
            await db.set_resize(cb.from_user.id, resize=not cur)
            await cb.answer()
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        # Section header label button
        elif cb.data == "Watermark":
            await cb.answer(f"⚡ {BOT_NAME} — Tap the setting buttons below to toggle.", show_alert=False)

        # Metadata
        elif cb.data == "triggerMetadata":
            cur = await db.get_metadata_w(cb.from_user.id)
            await db.set_metadata_w(cb.from_user.id, metadata=not cur)
            await cb.answer(f"Metadata tag {'enabled' if not cur else 'disabled'}!")
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        # Static Watermark
        elif cb.data == "triggerVideo":
            cur = await db.get_watermark(cb.from_user.id)
            await db.set_watermark(cb.from_user.id, watermark=not cur)
            await cb.answer(f"Static watermark {'enabled' if not cur else 'disabled'}!")
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        # Motion Watermark
        elif cb.data == "triggerMotion":
            cur = await db.get_motion_watermark(cb.from_user.id)
            await db.set_motion_watermark(cb.from_user.id, motion=not cur)
            await cb.answer(f"Motion watermark {'enabled' if not cur else 'disabled'}!")
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        # Motion Opacity
        elif cb.data == "triggerOpacity":
            op = await db.get_motion_opacity(cb.from_user.id)
            nxt = {"50": "75", "75": "100"}.get(op, "50")
            await db.set_motion_opacity(cb.from_user.id, opacity=nxt)
            await cb.answer(f"Opacity set to {nxt}%")
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        # Subtitles
        elif cb.data == "triggerHardsub":
            cur = await db.get_hardsub(cb.from_user.id)
            await db.set_hardsub(cb.from_user.id, hardsub=not cur)
            await cb.answer(f"Hardsub {'enabled' if not cur else 'disabled'}!")
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerSubtitles":
            cur = await db.get_subtitles(cb.from_user.id)
            await db.set_subtitles(cb.from_user.id, subtitles=not cur)
            await cb.answer(f"Copy subtitles {'enabled' if not cur else 'disabled'}!")
            await ExtraSettings(cb.message, user_id=cb.from_user.id)

        # Extension
        elif cb.data == "triggerextensions":
            ex = await db.get_extensions(cb.from_user.id)
            nxt = {"MP4": "MKV", "MKV": "AVI"}.get(ex, "MP4")
            await db.set_extensions(cb.from_user.id, extensions=nxt)
            await cb.answer(f"Container set to {nxt}")
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # Frame
        elif cb.data == "triggerframe":
            fr = await db.get_frame(cb.from_user.id)
            cycle = {
                "ntsc": "source",
                "source": "pal",
                "pal": "film",
                "film": "23.976",
                "23.976": "30",
                "30": "60",
            }
            nxt = cycle.get(fr, "ntsc")
            await db.set_frame(cb.from_user.id, frame=nxt)
            await cb.answer(f"FPS set to {nxt.upper()}")
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # Preset
        elif cb.data == "triggerPreset":
            p = await db.get_preset(cb.from_user.id)
            cycle = {"uf": "sf", "sf": "vf", "vf": "f", "f": "m", "m": "s"}
            nxt = cycle.get(p, "uf")
            await db.set_preset(cb.from_user.id, preset=nxt)
            await cb.answer()
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # Sample Rate
        elif cb.data == "triggersamplerate":
            sr = await db.get_samplerate(cb.from_user.id)
            nxt = {"44.1K": "48K", "48K": "source"}.get(sr, "44.1K")
            await db.set_samplerate(cb.from_user.id, sample=nxt)
            await cb.answer(f"Sample rate: {nxt}")
            await AudioSettings(cb.message, user_id=cb.from_user.id)

        # Bitrate
        elif cb.data == "triggerbitrate":
            bit = await db.get_bitrate(cb.from_user.id)
            cycle = {
                "400": "320",
                "320": "256",
                "256": "224",
                "224": "192",
                "192": "160",
                "160": "128",
                "128": "source",
            }
            nxt = cycle.get(bit, "400")
            await db.set_bitrate(cb.from_user.id, bitrate=nxt)
            await cb.answer(f"Audio bitrate: {nxt}")
            await AudioSettings(cb.message, user_id=cb.from_user.id)

        # Audio Codec
        elif cb.data == "triggerAudioCodec":
            a = await db.get_audio(cb.from_user.id)
            cycle = {"dd": "copy", "copy": "aac", "aac": "opus", "opus": "alac", "alac": "vorbis"}
            nxt = cycle.get(a, "dd")
            await db.set_audio(cb.from_user.id, audio=nxt)
            await cb.answer(f"Audio codec: {nxt.upper()}")
            await AudioSettings(cb.message, user_id=cb.from_user.id)

        # Audio Channel
        elif cb.data == "triggerAudioChannels":
            c = await db.get_channels(cb.from_user.id)
            cycle = {"source": "1.0", "1.0": "2.0", "2.0": "2.1", "2.1": "5.1", "5.1": "7.1"}
            nxt = cycle.get(c, "source")
            if nxt == "7.1":
                await cb.answer("Note: 7.1 surround is intended for Blu-ray sources.", show_alert=True)
            else:
                await cb.answer(f"Audio channels: {nxt}")
            await db.set_channels(cb.from_user.id, channels=nxt)
            await AudioSettings(cb.message, user_id=cb.from_user.id)

        # Resolution
        elif cb.data == "triggerResolution":
            r = str(await db.get_resolution(cb.from_user.id) or "OG").strip()
            r = "OG" if r.upper() == "OG" else r.rstrip("pP")
            cycle = {"OG": "1080", "1080": "720", "720": "576", "576": "480", "480": "360"}
            nxt = cycle.get(r, "OG")
            await db.set_resolution(cb.from_user.id, resolution=nxt)
            await cb.answer(f"Encode Quality: {'Source' if nxt == 'OG' else nxt + 'p'}")
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # Video Bits
        elif cb.data == "triggerBits":
            b = await db.get_bits(cb.from_user.id)
            if await db.get_hevc(cb.from_user.id):
                await db.set_bits(cb.from_user.id, bits=not b)
                await cb.answer(f"Color depth: {'10-bit' if not b else '8-bit'}")
            else:
                if b:
                    await db.set_bits(cb.from_user.id, bits=False)
                    await cb.answer("Reset to 8-bit.")
                else:
                    await cb.answer("H.264 only supports 8-bit here. Switch to H.265 for 10-bit.", show_alert=True)
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # HEVC
        elif cb.data == "triggerHevc":
            cur = await db.get_hevc(cb.from_user.id)
            if cur:
                await db.set_hevc(cb.from_user.id, hevc=False)
                # Ensure 10-bit is disabled when returning to H.264
                if await db.get_bits(cb.from_user.id):
                    await db.set_bits(cb.from_user.id, bits=False)
                await cb.answer("Switched to H.264 (8-bit)")
            else:
                await db.set_hevc(cb.from_user.id, hevc=True)
                await cb.answer("Switched to H.265 (HEVC). Higher compression, slower encode.", show_alert=True)
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # Tune
        elif cb.data == "triggertune":
            cur = await db.get_tune(cb.from_user.id)
            await db.set_tune(cb.from_user.id, tune=not cur)
            await cb.answer(f"Tune: {'Animation' if not cur else 'Film'}")
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # Reframe
        elif cb.data == "triggerreframe":
            rf = await db.get_reframe(cb.from_user.id)
            cycle = {"4": "8", "8": "16", "16": "pass"}
            nxt = cycle.get(rf, "4")
            await db.set_reframe(cb.from_user.id, reframe=nxt)
            if nxt == "16":
                await cb.answer("Note: Reframe 16 may not be supported on older players.", show_alert=True)
            else:
                await cb.answer(f"Reframe: {nxt}")
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # CABAC
        elif cb.data == "triggercabac":
            cur = await db.get_cabac(cb.from_user.id)
            await db.set_cabac(cb.from_user.id, cabac=not cur)
            await cb.answer(f"CABAC {'enabled' if not cur else 'disabled'}")
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # Aspect
        elif cb.data == "triggeraspect":
            cur = await db.get_aspect(cb.from_user.id)
            await db.set_aspect(cb.from_user.id, aspect=not cur)
            if not cur:
                await cb.answer("Aspect ratio forced to 16:9", show_alert=True)
            else:
                await cb.answer("Aspect ratio set to Source")
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # CRF
        elif cb.data == "triggerCRF":
            crf = int(await db.get_crf(cb.from_user.id))
            nextcrf = 18 if crf + 1 > 30 else crf + 1
            await db.set_crf(cb.from_user.id, crf=nextcrf)
            await cb.answer(f"CRF set to {nextcrf}")
            await VideoSettings(cb.message, user_id=cb.from_user.id)

        # ═══ SEPARATE COMPRESS SETTINGS (-cm) ═══
        elif cb.data == "triggerCmHevc":
            cur = await db.get_cm_hevc(cb.from_user.id)
            if cur:
                await db.set_cm_hevc(cb.from_user.id, cm_hevc=False)
                if await db.get_cm_bits(cb.from_user.id):
                    await db.set_cm_bits(cb.from_user.id, cm_bits=False)
                await cb.answer("Compress codec set to H.264 (AVC)")
            else:
                await db.set_cm_hevc(cb.from_user.id, cm_hevc=True)
                await cb.answer("Compress codec set to H.265 (HEVC)")
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerCmBits":
            cur = await db.get_cm_bits(cb.from_user.id)
            if cur:
                await db.set_cm_bits(cb.from_user.id, cm_bits=False)
                await cb.answer("Compress bit depth set to 8-bit")
            else:
                if await db.get_cm_hevc(cb.from_user.id):
                    await db.set_cm_bits(cb.from_user.id, cm_bits=True)
                    await cb.answer("Compress bit depth set to 10-bit")
                else:
                    await cb.answer("H.264 only supports 8-bit here. Switch Compress codec to H.265 for 10-bit.", show_alert=True)
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerCmCRF":
            crf = int(await db.get_cm_crf(cb.from_user.id))
            nextcrf = 22 if crf + 1 > 36 else crf + 1
            await db.set_cm_crf(cb.from_user.id, cm_crf=nextcrf)
            await cb.answer(f"Compress CRF set to {nextcrf}")
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerCmPreset":
            pre = await db.get_cm_preset(cb.from_user.id)
            pre = {"ft": "f", "md": "m", "sl": "s"}.get(pre, pre)
            nxt = {"uf": "sf", "sf": "vf", "vf": "f", "f": "m", "m": "s", "s": "uf"}.get(pre, "vf")
            lbl = {"uf": "UltraFast", "sf": "SuperFast", "vf": "VeryFast", "f": "Fast", "m": "Medium", "s": "Slow"}[nxt]
            await db.set_cm_preset(cb.from_user.id, cm_preset=nxt)
            await cb.answer(f"Compress preset: {lbl}")
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerCmResolution":
            res = str(await db.get_cm_resolution(cb.from_user.id) or "OG").strip()
            res = "OG" if res.upper() == "OG" else res.rstrip("pP")
            nxt = {
                "OG": "1080",
                "1080": "720",
                "720": "576",
                "576": "480",
                "480": "360",
                "360": "OG",
            }.get(res, "OG")
            await db.set_cm_resolution(cb.from_user.id, cm_resolution=nxt)
            await cb.answer(f"Compress quality: {'Source' if nxt == 'OG' else nxt + 'p'}")
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerCmExtensions":
            ex = await db.get_cm_extensions(cb.from_user.id)
            nxt = {"MKV": "MP4", "MP4": "MKV"}.get(ex, "MKV")
            await db.set_cm_extensions(cb.from_user.id, cm_extensions=nxt)
            await cb.answer(f"Compress format: {nxt}")
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerCmAudio":
            aud = await db.get_cm_audio(cb.from_user.id)
            aud = "opus" if aud == "libopus" else aud
            nxt = {"aac": "opus", "opus": "copy", "copy": "aac"}.get(aud, "aac")
            lbl = {"aac": "AAC", "opus": "OPUS", "copy": "Source"}[nxt]
            await db.set_cm_audio(cb.from_user.id, cm_audio=nxt)
            await cb.answer(f"Compress audio: {lbl}")
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        elif cb.data == "triggerCmBitrate":
            br = str(await db.get_cm_bitrate(cb.from_user.id) or "128")
            nxt = {"64": "96", "96": "128", "128": "160", "160": "192", "192": "source", "source": "64"}.get(br, "128")
            await db.set_cm_bitrate(cb.from_user.id, cm_bitrate=nxt)
            await cb.answer(f"Compress bitrate: {'Source' if nxt == 'source' else nxt + 'k'}")
            await CompressSettings(cb.message, user_id=cb.from_user.id)

        # Audio Selector Callbacks
        elif cb.data.startswith("wrsel:"):
            user_id = cb.from_user.id
            if user_id in wr_sessions:
                await wr_sessions[user_id].handle_callback(cb)
            else:
                await cb.answer("This watermark removal session has expired.", show_alert=True)

        elif cb.data.startswith("audiosel"):
            user_id = cb.from_user.id
            if user_id in sessions:
                await sessions[user_id].resolve_callback(cb)
            else:
                await cb.answer("Session expired. Please run /af again.", show_alert=True)

        # Cancel Running Encode
        elif cb.data == "cancel":
            status_path = os.path.join(download_dir, "status.json")
            try:
                with open(status_path, "r+", encoding="utf-8") as f:
                    statusMsg = json.load(f)
                    user = cb.from_user.id
                    db_sudo = (await db.get_sudo() or "").split()
                    is_privileged = (
                        user == statusMsg.get("user")
                        or user in sudo_users
                        or user in owner
                        or str(user) in db_sudo
                    )
                    if not is_privileged:
                        await cb.answer("❌ You can only cancel your own task!", show_alert=True)
                        return

                    statusMsg["running"] = False
                    f.seek(0)
                    json.dump(statusMsg, f, indent=2)
                    f.truncate()

                # Terminate active FFmpeg process if running
                pid = statusMsg.get("pid")
                if pid:
                    try:
                        os.kill(int(pid), signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    except Exception as kill_err:
                        LOGGER.warning(f"Could not SIGTERM pid {pid}: {kill_err}")

                proc_file = os.path.join(download_dir, "process.txt")
                if os.path.exists(proc_file):
                    try:
                        os.remove(proc_file)
                    except OSError:
                        pass

                clear_task()
                await cb.answer("🛑 Task cancelled!", show_alert=False)
                try:
                    await cb.message.edit_text(
                        f"╭── {bsc('🛑 PROCESS CANCELLED')}\n"
                        f"│ ▸ {sc('Task stopped and temporary files cleaned.')}\n"
                        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                    )
                except Exception:
                    pass

                active_log = await db.get_log_channel()
                if active_log is None:
                    active_log = log
                if active_log:
                    try:
                        utc_now = datetime.datetime.now(datetime.timezone.utc)
                        ist = (utc_now + datetime.timedelta(hours=5, minutes=30)).strftime("%d/%m/%Y, %H:%M:%S")
                        await bot.send_message(
                            int(active_log),
                            f"<b>🛑 Last Process Cancelled — {BOT_NAME} Bot is Free!</b>\n\n"
                            f"<b>• Time (IST):</b> <code>{ist} (GMT+05:30)</code>",
                            parse_mode=enums.ParseMode.HTML,
                        )
                    except Exception:
                        pass
            except FileNotFoundError:
                await cb.answer("Nothing to cancel or process already finished!", show_alert=True)

        # Live Refresh for normal progress bar
        elif cb.data == "progress_refresh":
            live_text = render_live_progress_card()
            if not live_text:
                await cb.answer("✅ No active task running right now!", show_alert=False)
                return
            try:
                await cb.message.edit_text(
                    text=live_text,
                    reply_markup=progress_buttons(),
                )
                await cb.answer("🔄 Progress refreshed!", show_alert=False)
            except MessageNotModified:
                await cb.answer("🔄 Already up to date!", show_alert=False)
            except Exception as ref_err:
                LOGGER.debug(f"progress_refresh skipped: {ref_err}")
                await cb.answer("🔄 Progress refreshed!", show_alert=False)

        # Stats popup
        elif "stats" in cb.data:
            stats = await showw_status(bot)
            stats = stats.replace("<b>", "").replace("</b>", "")
            await cb.answer(stats, show_alert=True)

        # Queue pagination
        elif "queue+" in cb.data:
            await queue_answer(app, cb)

    except Exception as e:
        LOGGER.error(f"Error in callback_handlers: {e}")
        try:
            await cb.answer("An error occurred. Please try again.", show_alert=True)
        except Exception:
            pass


@app.on_message(filters.incoming & filters.text, group=5)
async def audiosel_title_listener(client: Client, message):
    if not message.from_user:
        return
    uid = message.from_user.id
    wsess = wr_sessions.get(uid)
    if wsess and getattr(wsess, "awaiting_custom", False):
        try:
            await wsess.handle_custom_message(message)
        except Exception as e:
            LOGGER.warning(f"WatermarkRemover custom input error: {e}")
        return
    sess = sessions.get(uid)
    if sess and getattr(sess, "awaiting_title_idx", None) is not None:
        try:
            await sess.handle_title_message(message)
        except Exception as e:
            LOGGER.warning(f"AudioSelect title input error: {e}")
