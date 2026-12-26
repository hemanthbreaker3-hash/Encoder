import asyncio
import json

from pyrogram import filters

from .. import BOT_HANDLE, BOT_NAME, LOGGER, app
from ..utils.display_progress import humanbytes
from ..utils.helper import check_chat


@app.on_message(filters.command("speedtest"))
async def speedtest_handler(_, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    msg = await message.reply("<b>🚀 Running network speedtest...</b>")
    try:
        proc = await asyncio.create_subprocess_exec(
            "speedtest-cli",
            "--json",
            "--share",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()

        if proc.returncode != 0:
            raise RuntimeError(stderr.decode(errors="replace").strip() or "speedtest-cli exited with an error")

        result = json.loads(stdout.decode(errors="replace"))

        caption = (
            f"<b>🚀 {BOT_NAME} — Speedtest Result</b>\n\n"
            f"<b>┌ IP:</b> <code>{result['client'].get('ip', 'N/A')}</code>\n"
            f"<b>├ ISP:</b> <code>{result['client'].get('isp', 'N/A')}</code>\n"
            f"<b>├ Ping:</b> <code>{int(result.get('ping', 0))} ms</code>\n"
            f"<b>├ Sponsor:</b> <code>{result['server'].get('sponsor', 'N/A')}</code>\n"
            f"<b>├ Upload:</b> <code>{humanbytes(result.get('upload', 0) / 8)}/s</code>\n"
            f"<b>├ Download:</b> <code>{humanbytes(result.get('download', 0) / 8)}/s</code>\n"
            f"<b>├ Server:</b> <code>{result['server'].get('name', 'N/A')}</code>\n"
            f"<b>└ Location:</b> <code>{result['server'].get('country', 'N/A')}, {result['server'].get('cc', '')}</code>\n\n"
            f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
        )

        share_url = result.get("share")
        if share_url:
            try:
                await message.reply_photo(photo=share_url, caption=caption)
                await msg.delete()
            except Exception:
                await msg.edit(caption)
        else:
            await msg.edit(caption)
    except Exception as e:
        LOGGER.error(f"Speedtest error: {e}")
        await msg.edit(f"<b>❌ Speedtest failed:</b> <code>{e}</code>")
