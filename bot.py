#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Save Restricted Content Bot
===========================
Private channel (forwarding off / saving off) -> download -> re-upload to your own channel.

Features
- Original quality (koi compression nahi)
- Resume: /go dobara chalao, jo ho chuka wo skip
- FloodWait safe: Telegram jo wait bole utna ruk ke retry
- Parallel workers: 2 files ek saath (speed) -> /workers se badla ja sakta hai
- Login wizard bot ke andar: phone -> OTP -> 2FA (OTP kahin bahar nahi jata)
- Single file, koi database server nahi (SQLite local)

Run:  python3 bot.py
"""

import asyncio
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import traceback
from pathlib import Path

from telethon import TelegramClient, events, functions, types
from telethon.errors import (
    SessionPasswordNeededError,
    FloodWaitError,
    PhoneCodeInvalidError,
    PhoneCodeExpiredError,
    PasswordHashInvalidError,
    RPCError,
)

BASE = Path(__file__).resolve().parent
CFG_FILE = BASE / "config.json"
DB_FILE = BASE / "data.db"
TMP = BASE / "tmp"

# Telegram Desktop ka public api_id (kaam chalta hai, par apna lena better hai:
# my.telegram.org -> API development tools -> /api <id> <hash> se set kar do)
DEFAULT_API_ID = 2040
DEFAULT_API_HASH = "b18441a1ff607e10a989891a5462e627"

MAX_FILE = 2000 * 1024 * 1024      # 2GB (non-premium limit). Premium ho to config me badha lo.
MIN_FREE = 700 * 1024 * 1024       # disk pe itna free chhodna hai

cfg = {}


# --------------------------------------------------------------------- config
def load_cfg():
    global cfg
    cfg = {}
    if CFG_FILE.exists():
        try:
            cfg = json.loads(CFG_FILE.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    cfg.setdefault("api_id", DEFAULT_API_ID)
    cfg.setdefault("api_hash", DEFAULT_API_HASH)
    cfg.setdefault("owner", 0)
    cfg.setdefault("phone", "")
    cfg.setdefault("src", "")
    cfg.setdefault("dest", "")
    cfg.setdefault("workers", 2)
    cfg.setdefault("max_file_mb", 2000)
    cfg.setdefault("bot_token", os.environ.get("BOT_TOKEN", ""))
    return cfg


def save_cfg():
    try:
        CFG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception as ex:
        print("config save failed:", ex, flush=True)


# ------------------------------------------------------------------- database
_db = None


def db_init():
    global _db
    _db = sqlite3.connect(DB_FILE, check_same_thread=False)
    _db.execute(
        "CREATE TABLE IF NOT EXISTS done (chat_id INTEGER, msg_id INTEGER, "
        "size INTEGER, ts INTEGER, PRIMARY KEY (chat_id, msg_id))"
    )
    _db.commit()


def is_done(chat_id, msg_id):
    cur = _db.execute("SELECT 1 FROM done WHERE chat_id=? AND msg_id=?", (chat_id, msg_id))
    return cur.fetchone() is not None


def mark_done(chat_id, msg_id, size=0):
    _db.execute(
        "INSERT OR REPLACE INTO done (chat_id, msg_id, size, ts) VALUES (?,?,?,?)",
        (chat_id, msg_id, size, int(time.time())),
    )
    _db.commit()


def count_done():
    return _db.execute("SELECT COUNT(*) FROM done").fetchone()[0]


def sum_size():
    return _db.execute("SELECT COALESCE(SUM(size),0) FROM done").fetchone()[0]


def reset_done():
    _db.execute("DELETE FROM done")
    _db.commit()


# ---------------------------------------------------------------------- state
class Job:
    def __init__(self):
        self.running = False
        self.cancel = False
        self.done = 0
        self.failed = 0
        self.skipped = 0
        self.total = 0
        self.current = ""
        self.started = 0.0
        self.last_error = ""
        self.notify = None
        self.last_notify = 0.0

    def reset(self):
        self.cancel = False
        self.done = self.failed = self.skipped = 0
        self.current = ""
        self.started = time.time()
        self.last_error = ""
        self.last_notify = 0.0

    @property
    def seen(self):
        return self.done + self.failed + self.skipped


JOB = Job()
LOGIN = {}
USER_CLIENT = None
BOT = None


# --------------------------------------------------------------------- utils
def human(n):
    n = float(n or 0)
    for unit in ["B", "KB", "MB", "GB"]:
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


def dur(sec):
    sec = int(max(0, sec))
    h, sec = divmod(sec, 3600)
    m, sec = divmod(sec, 60)
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {sec}s"
    return f"{sec}s"


def safe_name(name, fallback):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "").strip()
    name = name.strip(". ")
    if not name:
        name = fallback
    return name[:110]


def clean_tmp():
    try:
        if TMP.exists():
            shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    TMP.mkdir(parents=True, exist_ok=True)


def status_text():
    lines = ["📊 <b>Status</b>", ""]
    lines.append(f"Source: <code>{cfg.get('src') or '—'}</code>")
    lines.append(f"Destination: <code>{cfg.get('dest') or '—'}</code>")
    lines.append(f"Workers: <b>{cfg.get('workers')}</b>")
    lines.append("")
    lines.append(f"✅ Copied: <b>{JOB.done}</b>")
    lines.append(f"⏭ Skipped: <b>{JOB.skipped}</b>")
    lines.append(f"⚠️ Failed: <b>{JOB.failed}</b>")
    if JOB.total:
        lines.append(f"📦 This run: {JOB.seen}/{JOB.total}")
    lines.append(f"📚 Total saved (all time): <b>{count_done()}</b> ({human(sum_size())})")
    if JOB.running:
        el = time.time() - JOB.started
        lines.append("")
        lines.append(f"🟢 Running — {dur(el)}")
        if el > 20 and JOB.done:
            speed = JOB.done / el * 3600
            lines.append(f"⚡ Speed: {speed:.0f} files/hour")
            if JOB.total:
                left = max(0, JOB.total - JOB.seen)
                eta = left / (JOB.done / el) if JOB.done else 0
                lines.append(f"⏳ ETA: ~{dur(eta)}")
        if JOB.current:
            lines.append(f"📥 Now: {JOB.current}")
    else:
        lines.append("")
        lines.append("⚪️ Idle")
    if JOB.last_error:
        lines.append("")
        lines.append(f"Last error: <code>{JOB.last_error[:180]}</code>")
    return "\n".join(lines)


# ------------------------------------------------------------------- telegram
async def resolve_entity(client, link):
    """@channel, t.me/+invite, t.me/name, ya -1001234567890 sab handle karta hai."""
    link = (link or "").strip()
    if not link:
        raise ValueError("empty link")

    if re.fullmatch(r"-?\d{6,}", link):
        return await client.get_entity(int(link))

    m = re.search(r"(?:joinchat/|\+)([A-Za-z0-9_-]{8,})", link)
    if m:
        h = m.group(1)
        try:
            inv = await client(functions.messages.CheckChatInviteRequest(h))
            if isinstance(inv, types.ChatInviteAlready):
                return inv.chat
        except RPCError:
            pass
        try:
            upd = await client(functions.messages.ImportChatInviteRequest(h))
            return upd.chats[0]
        except RPCError:
            # already member / invite invalid -> neeche fallback
            pass

    if "t.me/" in link:
        link = link.split("t.me/")[-1]
    link = link.strip("/").split("?")[0]
    if link.startswith("c/"):
        link = link[2:]
    return await client.get_entity(link)


async def retry(fn, *a, **kw):
    last = None
    for attempt in range(6):
        try:
            return await fn(*a, **kw)
        except FloodWaitError as e:
            await asyncio.sleep(int(e.seconds) + 3)
        except (PhoneCodeInvalidError, SessionPasswordNeededError):
            raise
        except Exception as e:
            last = e
            if attempt >= 5:
                raise
            await asyncio.sleep(4 * (attempt + 1))
    if last:
        raise last


async def send_media(client, dest, msg, path, caption):
    if msg.video or msg.gif:
        return await retry(client.send_file, dest, path, video=True,
                           supports_streaming=True, caption=caption)
    if msg.photo:
        return await retry(client.send_file, dest, path, caption=caption)
    if msg.audio or msg.voice:
        return await retry(client.send_file, dest, path, caption=caption)
    return await retry(client.send_file, dest, path, force_document=True, caption=caption)


async def wait_space(need):
    while True:
        free = shutil.disk_usage(str(TMP)).free
        if free >= (need or 0) + MIN_FREE:
            return
        await asyncio.sleep(10)


async def download_msg(msg, target):
    tries = 4
    for i in range(tries):
        try:
            return await USER_CLIENT.download_media(msg, file=str(target))
        except FloodWaitError as e:
            await asyncio.sleep(int(e.seconds) + 3)
        except Exception:
            if i == tries - 1:
                raise
            await asyncio.sleep(3 * (i + 1))


# --------------------------------------------------------------- copy engine
async def copy_one(msg, size, dest, src_id, src_link):
    caption = msg.message or ""
    src_name = msg.file.name if (msg.file and msg.file.name) else ""
    fallback = f"{msg.id}.bin"
    if not src_name:
        if msg.video:
            fallback = f"{msg.id}.mp4"
        elif msg.photo:
            fallback = f"{msg.id}.jpg"
        elif msg.audio:
            fallback = f"{msg.id}.mp3"
        elif msg.voice:
            fallback = f"{msg.id}.ogg"
    name = safe_name(src_name, fallback)
    JOB.current = f"{name} ({human(size)})"

    workdir = TMP / f"m{msg.id}"
    path = None
    try:
        workdir.mkdir(parents=True, exist_ok=True)
        target = workdir / name
        await wait_space(size)
        path = await download_msg(msg, target)
        if not path or not os.path.exists(path):
            raise RuntimeError("download failed")
        await send_media(USER_CLIENT, dest, msg, path, caption)
        mark_done(src_id, msg.id, size)
        JOB.done += 1
        await progress_ping()
    except FloodWaitError as e:
        JOB.failed += 1
        JOB.last_error = f"flood wait {e.seconds}s (msg {msg.id})"
    except Exception as e:
        JOB.failed += 1
        JOB.last_error = f"{type(e).__name__}: {str(e)[:150]}"
    finally:
        try:
            shutil.rmtree(workdir, ignore_errors=True)
        except Exception:
            pass


async def progress_ping():
    now = time.time()
    if JOB.notify and now - JOB.last_notify > 25:
        JOB.last_notify = now
        try:
            await JOB.notify(
                f"📈 {JOB.done} copied • {JOB.failed} failed • {JOB.skipped} skipped\n"
                f"{'📥 ' + JOB.current if JOB.current else ''}"
            )
        except Exception:
            pass


async def do_copy(notify):
    global USER_CLIENT
    if USER_CLIENT is None:
        await notify("❌ Pehle /login karo.")
        return
    if not cfg.get("src") or not cfg.get("dest"):
        await notify("❌ Pehle set karo:\n/setsrc &lt;link&gt;\n/setdest &lt;link&gt;")
        return
    if JOB.running:
        await notify("⚠️ Copy already chal rahi hai. /status dekho, /cancel se roko.")
        return

    JOB.reset()
    JOB.running = True
    JOB.notify = notify
    workers = max(1, min(4, int(cfg.get("workers", 2))))
    max_file = int(cfg.get("max_file_mb", 2000)) * 1024 * 1024

    queue = asyncio.Queue(maxsize=workers * 3)
    src = dest = None
    try:
        src = await resolve_entity(USER_CLIENT, cfg["src"])
        dest = await resolve_entity(USER_CLIENT, cfg["dest"])
        src_id = src.id
        try:
            JOB.total = (await USER_CLIENT.get_messages(src, limit=0)).total or 0
        except Exception:
            JOB.total = 0

        await notify(
            f"🚀 Copy shuru\n"
            f"📡 From: {getattr(src, 'title', src_id)}\n"
            f"➡️ To: {getattr(dest, 'title', cfg['dest'])}\n"
            f"📊 Total messages: {JOB.total or '?'}\n"
            f"⚙️ Workers: {workers}\n\n"
            f"/status = progress • /cancel = stop"
        )

        async def producer():
            try:
                async for msg in USER_CLIENT.iter_messages(src, reverse=True):
                    if JOB.cancel:
                        break
                    if msg.action or not msg.media:
                        continue
                    if is_done(src_id, msg.id):
                        continue
                    size = 0
                    if msg.file:
                        size = msg.file.size or 0
                    if size and size > max_file:
                        JOB.skipped += 1
                        mark_done(src_id, msg.id, size)
                        continue
                    await queue.put((msg, size))
            except FloodWaitError as e:
                JOB.last_error = f"listing flood wait {e.seconds}s"
                await asyncio.sleep(int(e.seconds) + 3)
            except Exception as ex:
                JOB.last_error = f"listing: {type(ex).__name__}: {str(ex)[:150]}"
            finally:
                for _ in range(workers):
                    await queue.put(None)

        async def worker():
            while True:
                item = await queue.get()
                if item is None:
                    return
                if JOB.cancel:
                    continue
                msg, size = item
                try:
                    await copy_one(msg, size, dest, src_id, cfg["src"])
                except Exception as ex:
                    JOB.failed += 1
                    JOB.last_error = f"{type(ex).__name__}: {str(ex)[:150]}"

        await asyncio.gather(producer(), *[worker() for _ in range(workers)])

    except Exception as e:
        JOB.last_error = f"{type(e).__name__}: {str(e)[:180]}"
    finally:
        el = time.time() - JOB.started
        JOB.running = False
        JOB.current = ""
        head = "🛑 Stopped" if JOB.cancel else "✅ Finished"
        msg = (
            f"{head}\n\n"
            f"✅ Copied: {JOB.done}\n"
            f"⏭ Skipped: {JOB.skipped}\n"
            f"⚠️ Failed: {JOB.failed}\n"
            f"⏱ Time: {dur(el)}"
        )
        if JOB.last_error:
            msg += f"\n\nLast error: <code>{JOB.last_error[:180]}</code>"
        if JOB.failed and not JOB.cancel:
            msg += "\n\n💡 Jo fail hue wo /go dobara chalao — sirf wahi retry honge."
        try:
            await notify(msg)
        except Exception:
            pass
        JOB.notify = None


# ------------------------------------------------------------------------ app
def build_app():
    global BOT, USER_CLIENT

    api_id = int(cfg["api_id"])
    api_hash = cfg["api_hash"]
    token = (cfg.get("bot_token") or "").strip()
    if not token:
        print("FATAL: bot_token nahi mila (config.json me ya BOT_TOKEN env me daalo)", flush=True)
        sys.exit(1)

    BOT = TelegramClient(str(BASE / "bot"), api_id, api_hash)

    if cfg.get("owner") and (BASE / "user.session").exists():
        USER_CLIENT = TelegramClient(str(BASE / "user"), api_id, api_hash)

    def owner_only(event):
        owner = cfg.get("owner")
        return bool(owner) and event.sender_id == owner

    def err(m):
        return f"❌ {m}"

    @BOT.on(events.NewMessage(pattern=r"^/start\b"))
    async def cmd_start(e):
        if not cfg.get("owner"):
            cfg["owner"] = e.sender_id
            save_cfg()
            await e.reply(
                "👋 <b>Welcome!</b>\n\nTum is bot ke owner ho. Setup 4 step:\n"
                "1️⃣ /login — apna Telegram account (OTP tumhare app me aayega)\n"
                "2️⃣ /setsrc &lt;source link&gt; — jahan se copy karna hai\n"
                "3️⃣ /setdest &lt;apna channel&gt; — wahan tum admin ho (Post messages)\n"
                "4️⃣ /go — copy shuru 🚀\n\n"
                "/help se saare commands",
                parse_mode="html",
            )
            return
        if e.sender_id != cfg["owner"]:
            await e.reply("🔒 Ye bot private hai.")
            return
        await e.reply(
            "👋 Wapas aa gaye!\n\n"
            f"Login: {'✅' if USER_CLIENT else '❌ /login'}\n"
            f"Source: {cfg.get('src') or '❌ /setsrc'}\n"
            f"Destination: {cfg.get('dest') or '❌ /setdest'}\n\n"
            "/go = copy • /status = progress",
            parse_mode="html",
        )

    @BOT.on(events.NewMessage(pattern=r"^/help\b"))
    async def cmd_help(e):
        if cfg.get("owner") and e.sender_id != cfg["owner"]:
            return
        await e.reply(
            "<b>Commands</b>\n\n"
            "<code>/login</code> — Telegram account login (OTP yahan)\n"
            "<code>/logout</code> — session hatao\n"
            "<code>/setsrc &lt;link&gt;</code> — source channel (private invite link chalega)\n"
            "<code>/setdest &lt;link | @channel&gt;</code> — apna destination channel\n"
            "<code>/go</code> — copy shuru\n"
            "<code>/status</code> — progress\n"
            "<code>/cancel</code> — rok do\n"
            "<code>/stats</code> — kitna save hua\n"
            "<code>/reset</code> — history saaf (dubara sab copy hoga)\n"
            "<code>/workers 1-4</code> — speed (default 2, flood aaye to 1)\n"
            "<code>/api &lt;api_id&gt; &lt;api_hash&gt;</code> — apna API (my.telegram.org)\n\n"
            "⚠️ Jis account se login karo wo source channel ka <b>member</b> ho, "
            "aur destination me <b>admin (Post messages)</b> ho.",
            parse_mode="html",
        )

    @BOT.on(events.NewMessage(pattern=r"^/api\b"))
    async def cmd_api(e):
        if not owner_only(e):
            return
        parts = (e.text or "").split()
        if len(parts) < 3:
            await e.reply("Use: <code>/api 1234567 abcdef1234567890abcdef1234567890</code>", parse_mode="html")
            return
        try:
            cfg["api_id"] = int(parts[1])
            cfg["api_hash"] = parts[2].strip()
            save_cfg()
            await e.reply("✅ API saved. Ab /logout karke /login dobara karo.")
        except Exception as ex:
            await e.reply(err(str(ex)))

    @BOT.on(events.NewMessage(pattern=r"^/workers\b"))
    async def cmd_workers(e):
        if not owner_only(e):
            return
        parts = (e.text or "").split()
        if len(parts) < 2:
            await e.reply(f"Abhi: <b>{cfg.get('workers')}</b>\nChange: <code>/workers 2</code> (1-4)", parse_mode="html")
            return
        try:
            n = max(1, min(4, int(parts[1])))
            cfg["workers"] = n
            save_cfg()
            await e.reply(f"✅ Workers = {n}. Agli /go se lagega.\n(Flood wait aaye to /workers 1)")
        except Exception:
            await e.reply("Number do: /workers 2")

    # ------------------------------------------------------------ login wizard
    @BOT.on(events.NewMessage(pattern=r"^/login\b"))
    async def cmd_login(e):
        global USER_CLIENT
        if not owner_only(e):
            return
        if USER_CLIENT is not None:
            try:
                me = await USER_CLIENT.get_me()
                await e.reply(f"✅ Pehle se logged in: <b>{me.first_name or me.username}</b>\n"
                              f"Badalna ho to /logout pehle.", parse_mode="html")
                return
            except Exception:
                USER_CLIENT = None
        LOGIN[e.sender_id] = {"step": "phone"}
        await e.reply(
            "📱 <b>Login</b>\n\n"
            "Apna phone number bhejo country code ke saath (jaise <code>+919672053866</code>).\n\n"
            "OTP tumhare Telegram app me aayega — wahi yahan paste karna.\n"
            "Cancel: /cancel",
            parse_mode="html",
        )

    @BOT.on(events.NewMessage(pattern=r"^/logout\b"))
    async def cmd_logout(e):
        global USER_CLIENT
        if not owner_only(e):
            return
        try:
            if USER_CLIENT:
                await USER_CLIENT.log_out()
        except Exception:
            pass
        USER_CLIENT = None
        for f in BASE.glob("user.session*"):
            try:
                f.unlink()
            except Exception:
                pass
        cfg["phone"] = ""
        save_cfg()
        await e.reply("👋 Logged out.")

    # ---------------------------------------------------------------- settings
    @BOT.on(events.NewMessage(pattern=r"^/setsrc\b"))
    async def cmd_setsrc(e):
        if not owner_only(e):
            return
        arg = (e.text or "").split(maxsplit=1)
        if len(arg) < 2:
            await e.reply("Use: <code>/setsrc https://t.me/+AbCdEf123</code>", parse_mode="html")
            return
        cfg["src"] = arg[1].strip()
        save_cfg()
        await e.reply("✅ Source set. Ab /setdest karo.")

    @BOT.on(events.NewMessage(pattern=r"^/setdest\b"))
    async def cmd_setdest(e):
        if not owner_only(e):
            return
        arg = (e.text or "").split(maxsplit=1)
        if len(arg) < 2:
            await e.reply("Use: <code>/setdest @mychannel</code>", parse_mode="html")
            return
        cfg["dest"] = arg[1].strip()
        save_cfg()
        await e.reply("✅ Destination set. Ab /go 🚀")

    @BOT.on(events.NewMessage(pattern=r"^/go\b"))
    async def cmd_go(e):
        if not owner_only(e):
            return

        async def notify(text):
            try:
                await BOT.send_message(e.chat_id, text, parse_mode="html")
            except Exception:
                try:
                    await BOT.send_message(e.chat_id, re.sub(r"<[^>]+>", "", text))
                except Exception:
                    pass

        asyncio.create_task(do_copy(notify))

    @BOT.on(events.NewMessage(pattern=r"^/status\b"))
    async def cmd_status(e):
        if not owner_only(e):
            return
        await e.reply(status_text(), parse_mode="html")

    @BOT.on(events.NewMessage(pattern=r"^/cancel\b"))
    async def cmd_cancel(e):
        if not owner_only(e):
            return
        if not JOB.running:
            await e.reply("Kuch chal nahi raha.")
            return
        JOB.cancel = True
        await e.reply("🛑 Rok rahi hoon — abhi wali files ke baad ruk jayega.")

    @BOT.on(events.NewMessage(pattern=r"^/stats\b"))
    async def cmd_stats(e):
        if not owner_only(e):
            return
        await e.reply(
            f"📚 Total saved: <b>{count_done()}</b> files\n💾 {human(sum_size())}",
            parse_mode="html",
        )

    @BOT.on(events.NewMessage(pattern=r"^/reset\b"))
    async def cmd_reset(e):
        if not owner_only(e):
            return
        reset_done()
        await e.reply("🧹 History saaf. Ab /go sab dobara copy karega (duplicate ho sakta hai).")

    # ------------------------------------------------------- login text input
    @BOT.on(events.NewMessage(func=lambda e: e.is_private and not (e.text or "").startswith("/")))
    async def cmd_text(e):
        global USER_CLIENT
        if not owner_only(e):
            return
        st = LOGIN.get(e.sender_id)
        if not st:
            return
        txt = (e.text or "").strip()

        if st["step"] == "phone":
            phone = txt.replace(" ", "").replace("-", "")
            if not phone.startswith("+"):
                phone = "+" + phone.lstrip("+")
            try:
                cli = TelegramClient(str(BASE / "user_pending"), int(cfg["api_id"]), cfg["api_hash"])
                await cli.connect()
                sent = await cli.send_code_request(phone)
                LOGIN[e.sender_id] = {
                    "step": "otp",
                    "phone": phone,
                    "hash": sent.phone_code_hash,
                    "cli": cli,
                }
                await e.reply("📩 OTP bhej diya. Yahan paste karo (jaise <code>12345</code>).", parse_mode="html")
            except FloodWaitError as ex:
                LOGIN.pop(e.sender_id, None)
                await e.reply(err(f"Telegram ne {ex.seconds} sec wait bola. Thodi der baad /login dobara."))
            except Exception as ex:
                LOGIN.pop(e.sender_id, None)
                await e.reply(err(f"{ex}\n\nNumber check karo (+91…) aur /login dobara."))
            return

        if st["step"] == "otp":
            code = txt.replace(" ", "")
            cli = st["cli"]
            try:
                await cli.sign_in(phone=st["phone"], code=code, phone_code_hash=st["hash"])
            except SessionPasswordNeededError:
                LOGIN[e.sender_id] = {"step": "2fa", "cli": cli, "phone": st["phone"]}
                await e.reply("🔐 2-step password on hai. Password bhejo.")
                return
            except PhoneCodeInvalidError:
                await e.reply("❌ OTP galat. Dobara bhejo.")
                return
            except PhoneCodeExpiredError:
                LOGIN.pop(e.sender_id, None)
                await e.reply("⌛️ OTP expire. /login dobara karo.")
                return
            except Exception as ex:
                LOGIN.pop(e.sender_id, None)
                await e.reply(err(str(ex)))
                return
            await finish_login(e, cli, st["phone"])
            return

        if st["step"] == "2fa":
            try:
                await st["cli"].sign_in(password=txt)
            except PasswordHashInvalidError:
                await e.reply("❌ Password galat. Dobara bhejo.")
                return
            except Exception as ex:
                LOGIN.pop(e.sender_id, None)
                await e.reply(err(str(ex)))
                return
            await finish_login(e, st["cli"], st["phone"])
            return

    async def finish_login(e, cli, phone):
        global USER_CLIENT
        try:
            me = await cli.get_me()
        except Exception:
            me = None
        # pending session -> user.session
        try:
            await cli.disconnect()
        except Exception:
            pass
        src = BASE / "user_pending.session"
        dst = BASE / "user.session"
        try:
            if src.exists():
                if dst.exists():
                    dst.unlink()
                src.rename(dst)
        except Exception as ex:
            print("session rename failed:", ex, flush=True)
        USER_CLIENT = TelegramClient(str(BASE / "user"), int(cfg["api_id"]), cfg["api_hash"])
        await USER_CLIENT.connect()
        cfg["phone"] = phone
        save_cfg()
        LOGIN.pop(e.sender_id, None)
        name = getattr(me, "first_name", None) or getattr(me, "username", None) or phone
        await e.reply(
            f"✅ Login ho gaya: <b>{name}</b>\n\n"
            f"Ab:\n1) /setsrc &lt;source link&gt;\n2) /setdest &lt;apna channel&gt;\n3) /go 🚀",
            parse_mode="html",
        )

    return BOT


async def amain():
    load_cfg()
    db_init()
    clean_tmp()
    global USER_CLIENT
    app = build_app()

    await app.start(bot_token=cfg["bot_token"])
    me = await app.get_me()
    print(f"BOT ONLINE @{me.username}", flush=True)

    if USER_CLIENT is not None:
        try:
            await USER_CLIENT.connect()
            if await USER_CLIENT.is_user_authorized():
                u = await USER_CLIENT.get_me()
                print(f"USER SESSION OK: {u.id}", flush=True)
            else:
                print("user session not authorized -> /login", flush=True)
                USER_CLIENT = None
        except Exception as ex:
            print(f"user session failed: {ex}", flush=True)
            USER_CLIENT = None

    print("Ready. Telegram me /start bhejo.", flush=True)
    await app.run_until_disconnected()


def main():
    while True:
        try:
            asyncio.run(amain())
            break
        except KeyboardInterrupt:
            print("bye", flush=True)
            break
        except Exception as ex:
            print(f"CRASH: {ex}", flush=True)
            traceback.print_exc()
            time.sleep(5)


if __name__ == "__main__":
    main()
