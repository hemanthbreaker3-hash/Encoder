import ast
import asyncio
import html
import inspect
import sys
import traceback
from io import BytesIO

from pyrogram import Client, enums, filters

from .. import memory_file
from ..utils.helper import check_chat


@Client.on_message(filters.command("exec"))
async def run_code(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return

    class UniqueExecReturnIdentifier:
        pass

    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply_text("<b>⚠️ Usage:</b> <code>/exec [python code]</code>")
        return
    code = parts[1].strip()

    try:
        tree = ast.parse(code)
    except SyntaxError:
        await message.reply_text(traceback.format_exc(), parse_mode=enums.ParseMode.DISABLED)
        return

    obody = tree.body
    body = obody.copy()
    body.append(ast.Return(ast.Name("_ueri", ast.Load())))

    def _gf(fn_body):
        func = ast.AsyncFunctionDef(
            "ex",
            ast.arguments([], [ast.arg(i, None, None) for i in ["m", "message", "c", "client", "_ueri"]], None, [], [], None, []),
            fn_body,
            [],
            None,
            None,
        )
        ast.fix_missing_locations(func)
        mod = ast.parse("")
        mod.body = [func]
        fl = locals().copy()
        exec(compile(mod, "<ast>", "exec"), globals(), fl)
        return fl["ex"]

    try:
        exx = _gf(body)
    except SyntaxError as ex:
        if ex.msg != "'return' with value in async generator":
            await message.reply_text(traceback.format_exc(), parse_mode=enums.ParseMode.DISABLED)
            return
        exx = _gf(obody)

    escaped_code = html.escape(code)
    async_obj = exx(message, message, client, client, UniqueExecReturnIdentifier)
    reply = await message.reply_text(f"<b>🐍 Python Exec</b>\n<code>{escaped_code}</code>\n<i>Executing...</i>")

    stdout = sys.stdout
    stderr = sys.stderr
    wrapped_stdout = memory_file(bytes=False)
    wrapped_stdout.buffer = memory_file()
    wrapped_stderr = memory_file(bytes=False)
    wrapped_stderr.buffer = memory_file()
    sys.stdout = wrapped_stdout
    sys.stderr = wrapped_stderr
    try:
        if inspect.isasyncgen(async_obj):
            returned = [i async for i in async_obj]
        else:
            returned = [await async_obj]
            if returned == [UniqueExecReturnIdentifier]:
                returned = []
    except Exception:
        await message.reply_text(traceback.format_exc(), parse_mode=enums.ParseMode.DISABLED)
        return
    finally:
        sys.stdout = stdout
        sys.stderr = stderr

    wrapped_stdout.seek(0)
    wrapped_stderr.seek(0)
    wrapped_stdout.buffer.seek(0)
    wrapped_stderr.buffer.seek(0)
    r = []
    outtxt = wrapped_stderr.read() + wrapped_stderr.buffer.read().decode(errors="replace")
    if outtxt.strip():
        r.append(outtxt)
    errtxt = wrapped_stdout.read() + wrapped_stdout.buffer.read().decode(errors="replace")
    if errtxt.strip():
        r.append(errtxt)
    r.extend(returned)

    raw_output = "\n".join(str(i).strip("\n") for i in r) or "undefined"
    formatted_r = "\n".join(f"<code>{html.escape(str(i).strip(chr(10)))}</code>" for i in r) or "<code>undefined</code>"
    final_text = f"<b>🐍 Python Exec</b>\n<code>{escaped_code}</code>\n<b>Output:</b>\n{formatted_r}"

    if len(final_text) > 4096:
        f = BytesIO(raw_output.encode("utf-8"))
        f.name = "exec_output.txt"
        await reply.delete()
        await message.reply_document(f, caption="<b>🐍 Python Exec Output</b>")
    else:
        await reply.edit_text(final_text)


@Client.on_message(filters.command("sh"))
async def run_shell(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    parts = message.text.split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply_text("<b>⚠️ Usage:</b> <code>/sh [command]</code>")
        return
    command = parts[1].strip()
    reply = await message.reply_text("<b>💻 Executing shell command...</b>")
    process = await asyncio.create_subprocess_shell(
        command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    returncode = process.returncode
    text = f"<b>💻 Shell Exit Code:</b> <code>{returncode}</code>\n"
    stdout = stdout.decode(errors="replace").replace("\r", "").strip("\n").rstrip()
    stderr = stderr.decode(errors="replace").replace("\r", "").strip("\n").rstrip()
    if stderr:
        text += f"<code>{html.escape(stderr)}</code>\n"
    if stdout:
        text += f"<code>{html.escape(stdout)}</code>"

    if len(text) > 4096:
        out = (stderr.strip() + "\n" + stdout.strip()).strip()
        f = BytesIO(out.encode("utf-8"))
        f.name = "output.txt"
        await reply.delete()
        await message.reply_document(f, caption=f"<b>💻 Exit Code:</b> <code>{returncode}</code>")
    else:
        await reply.edit_text(text)
