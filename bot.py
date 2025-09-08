# bot.py
import os, json, re, pathlib
from datetime import datetime
from typing import Dict, List
import pytz

from lifecycle import parse_date, get_guidance_for_day, cycle_lengths, median_cycle_len, OPENAI_MODEL
import sys, urllib.request
import json as _json

from telegram import Update
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler, ConversationHandler,
    ContextTypes, filters
)
from telegram.request import HTTPXRequest
from telegram.error import TimedOut, RetryAfter, NetworkError
import datetime as dt

JOB_PREFIX = "daily_IST_14_00_"
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DATA_DIR = pathlib.Path("data")
DATA_DIR.mkdir(exist_ok=True)
USERS_PATH = DATA_DIR / "users.json"
IST = pytz.timezone("Asia/Kolkata")

MIN_DATES_REQUIRED = 6
# conversation states
ASK_PERIOD_LEN, ASK_DATES = range(2)
ADMIN_ID = 123456789  # <-- replace with your Telegram user id
JOB_PREFIX_UTC = "daily_UTC_08_00_"

# ----------------- presentation meta -----------------
PHASE_META = {
    "menstrual": {"energy": "low–moderate", "focus": "rest + recovery, gentle tasks"},
    "follicular": {"energy": "rising", "focus": "deep work, learning new stuff"},
    "ovulation_window": {"energy": "high", "focus": "social + creative, presentations"},
    "luteal": {"energy": "variable", "focus": "finish work, plan + buffer time"},
}

def preflight_check():
    tok = os.getenv("BOT_TOKEN", "")
    print(f"[BOOT] BOT_TOKEN len={len(tok)} head={tok[:6]} tail={tok[-4:]}")
    if not tok:
        print("[BOOT] BOT_TOKEN is empty -> exiting")
        return False
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/getMe", timeout=15) as r:
            body = r.read().decode("utf-8", "ignore")
            print("[BOOT] getMe status:", getattr(r, "status", "n/a"))
            print("[BOOT] getMe body:", body[:200])
            ok = _json.loads(body).get("ok")
            if not ok:
                print("[BOOT] getMe returned ok=false -> exiting")
            return bool(ok)
    except Exception as e:
        print("[BOOT] getMe exception:", repr(e))
        return False

async def diag_ai(update: Update, context: ContextTypes.DEFAULT_TYPE):
    key = os.getenv("OPENAI_API_KEY", "")
    model = os.getenv("OPENAI_MODEL", OPENAI_MODEL)
    masked = f"{key[:4]}…{key[-4:]}" if key else "(none)"
    await update.message.reply_text(
        "AI diagnostics:\n"
        f"- OPENAI_API_KEY present: {'yes' if key else 'no'} ({masked})\n"
        f"- OPENAI_MODEL: {model}\n"
        f"- tip_for_today will run with debug=True; check your terminal logs for [DEBUG] lines."
    )

def format_daily_card(today_str: str, avg_cycle: int, period_len: int, g: dict) -> str:
    phase_nice = g["_phase"].replace("_", " ")
    meta = PHASE_META.get(g["_phase"], {"energy": "—", "focus": "—"})
    return (
        f"📅 {today_str} | day {g['_day']} of ~{avg_cycle}-day cycle\n"
        f"🩸 phase: {phase_nice}\n"
        f"⚡ energy: {meta['energy']}\n"
        f"🎯 focus: {meta['focus']}\n"
        f"🏃 move: {g['move']}\n"
        f"🍽️ eat: {g['eat']}\n"
        f"💡 golden tip: {g['golden_tip']}"
    )

# ----------------- storage helpers -----------------
def load_users() -> Dict[str, dict]:
    if USERS_PATH.exists():
        return json.loads(USERS_PATH.read_text())
    return {}

def save_users(db: Dict[str, dict]):
    USERS_PATH.write_text(json.dumps(db, indent=2, sort_keys=True))

def _normalize_dates(raw_text: str) -> List[str]:
    tokens = re.split(r"[,\s]+", raw_text.strip())
    dates = [parse_date(t) for t in tokens if t]
    if len(dates) < MIN_DATES_REQUIRED:
        raise ValueError(f"need at least {MIN_DATES_REQUIRED} dates (got {len(dates)})")
    dates.sort()
    return [d.isoformat() for d in dates]

# ----------------- onboarding flow -----------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "hey! i’ll set you up for daily women’s health tips.\n\n"
        "first, how many days do you usually bleed on your period? (e.g., 5)"
    )
    return ASK_PERIOD_LEN

async def ask_period_len(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        p = int(update.message.text.strip())
        if not (2 <= p <= 10):
            raise ValueError
        context.user_data["period_len"] = p
    except Exception:
        await update.message.reply_text("enter a number between 2 and 10. try again.")
        return ASK_PERIOD_LEN

    await update.message.reply_text(
        "nice. now send your last 6 period start dates (YYYY-MM-DD), "
        "comma/space separated. any order is fine."
    )
    return ASK_DATES

async def ask_dates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        tokens = re.split(r"[,\s]+", update.message.text.strip())
        dates = sorted(parse_date(t) for t in tokens if t)
        if len(dates) < MIN_DATES_REQUIRED:
            raise ValueError(f"need at least {MIN_DATES_REQUIRED} dates (got {len(dates)})")
    except Exception as e:
        await update.message.reply_text(
            f"format error: {e}. send like: 2025-06-02 2025-07-01 2025-08-12 ..."
        )
        return ASK_DATES

    diffs = cycle_lengths(dates)
    avg_cycle = median_cycle_len(diffs)

    users = load_users()
    uid = str(update.effective_user.id)
    users[uid] = {
        "period_len": context.user_data["period_len"],
        "period_starts": [d.isoformat() for d in dates],
        "avg_cycle_len": avg_cycle,
    }
    save_users(users)

    await update.message.reply_text(
        "all set ✅\n"
        f"period length: {context.user_data['period_len']} days\n"
        f"avg cycle (auto): {avg_cycle} days\n"
        f"last start: {dates[-1].isoformat()}\n\n"
        "any morning, send /tip_for_today\n"
        "log a new start: /logstart YYYY-MM-DD\n"
        "update period length: /setperiodlen N\n"
        "see your profile: /profile"
    )
    return ConversationHandler.END

# ----------------- commands -----------------
async def tip_for_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    uid = str(update.effective_user.id)
    if uid not in users:
        await update.message.reply_text("first run /start.")
        return

    u = users[uid]
    if not u.get("period_starts"):
        await update.message.reply_text("add at least 2 period starts via /logstart YYYY-MM-DD")
        return

    avg = int(u["avg_cycle_len"])
    period_len = int(u["period_len"])
    last = parse_date(u["period_starts"][-1])
    today = datetime.now(IST).date()

    g = get_guidance_for_day(avg, last, today, period_len=period_len, debug=True)
    card = format_daily_card(today.isoformat(), avg, period_len, g)
    await update.message.reply_text(card)

async def logstart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    uid = str(update.effective_user.id)
    if uid not in users:
        await update.message.reply_text("first run /start.")
        return

    args = update.message.text.split(maxsplit=1)
    if len(args) != 2:
        await update.message.reply_text("usage: /logstart YYYY-MM-DD")
        return
    try:
        d = parse_date(args[1])
    except Exception:
        await update.message.reply_text("date must be YYYY-MM-DD")
        return

    u = users[uid]
    existing = [parse_date(x) for x in u.get("period_starts", [])]
    dates = sorted({*existing, d})
    u["period_starts"] = [x.isoformat() for x in dates]

    diffs = cycle_lengths([parse_date(x) for x in u["period_starts"]])
    if diffs:
        u["avg_cycle_len"] = median_cycle_len(diffs)

    save_users(users)
    await update.message.reply_text(
        f"logged ✅ latest start: {u['period_starts'][-1]}\n"
        f"avg cycle (auto): {u.get('avg_cycle_len','n/a')} days"
    )

async def setcycle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    uid = str(update.effective_user.id)
    if uid not in users:
        await update.message.reply_text("first run /start.")
        return

    args = update.message.text.split(maxsplit=1)
    if len(args) != 2:
        await update.message.reply_text("usage: /setcycle N")
        return
    try:
        n = int(args[1])
        if not (20 <= n <= 60):
            raise ValueError
    except Exception:
        await update.message.reply_text("cycle length must be 20–60.")
        return

    users[uid]["avg_cycle_len"] = n
    save_users(users)
    await update.message.reply_text(f"updated avg cycle length to {n} days ✅")

async def setperiodlen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    uid = str(update.effective_user.id)
    if uid not in users:
        await update.message.reply_text("first run /start.")
        return

    args = update.message.text.split(maxsplit=1)
    if len(args) != 2:
        await update.message.reply_text("usage: /setperiodlen N")
        return
    try:
        n = int(args[1])
        if not (2 <= n <= 10):
            raise ValueError
    except Exception:
        await update.message.reply_text("period length must be 2–10.")
        return

    users[uid]["period_len"] = n
    save_users(users)
    await update.message.reply_text(f"updated period length to {n} days ✅")

async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    uid = str(update.effective_user.id)
    if uid not in users:
        await update.message.reply_text("no profile yet. run /start.")
        return
    u = users[uid]
    await update.message.reply_text(
        "your profile:\n"
        f"period length: {u.get('period_len','?')} days\n"
        f"avg cycle (auto): {u.get('avg_cycle_len','?')} days\n"
        f"period starts: {', '.join(u.get('period_starts', [])[-6:])}"
    )

async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    uid = str(update.effective_user.id)
    users.pop(uid, None)
    save_users(users)
    await update.message.reply_text("profile deleted. run /start to set up again.")

async def all_profiles(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = str(update.effective_user.id)
    if int(uid) != ADMIN_ID:
        await update.message.reply_text("not authorized 🚫")
        return

    users = load_users()
    if not users:
        await update.message.reply_text("no users stored yet.")
        return

    lines = []
    for u, data in users.items():
        lines.append(
            f"user {u}:\n"
            f"  period_len: {data.get('period_len','?')}\n"
            f"  avg_cycle_len: {data.get('avg_cycle_len','?')}\n"
            f"  period_starts: {', '.join(data.get('period_starts', [])[-6:])}"
        )
    msg = "\n\n".join(lines)
    for chunk in [msg[i:i+3500] for i in range(0, len(msg), 3500)]:
        await update.message.reply_text(chunk)

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("cancelled.")
    return ConversationHandler.END

async def send_daily_tip(context: ContextTypes.DEFAULT_TYPE):
    uid = str(context.job.data["uid"])
    users = load_users()
    u = users.get(uid)
    if not u:
        return

    # same logic as /tip_for_today
    if not u.get("period_starts"):
        await context.bot.send_message(chat_id=int(uid), text="add at least 2 period starts via /logstart YYYY-MM-DD")
        return

    avg = int(u["avg_cycle_len"])
    period_len = int(u["period_len"])
    last = parse_date(u["period_starts"][-1])
    today = datetime.now(IST).date()
    g = get_guidance_for_day(avg, last, today, period_len=period_len, debug=True)
    card = format_daily_card(today.isoformat(), avg, period_len, g)
    await context.bot.send_message(chat_id=int(uid), text=card)

def _job_name(uid: str) -> str:
    return f"{JOB_PREFIX}{uid}"

def schedule_daily_for_user(app, uid: str):
    # 14:00 IST
    t = dt.time(hour=14, minute=0, tzinfo=IST)
    # avoid duplicates
    for job in app.job_queue.jobs():
        if job.name == _job_name(uid):
            return
    app.job_queue.run_daily(
        send_daily_tip,
        time=t,
        name=_job_name(uid),
        data={"uid": uid},
        chat_id=int(uid),  # not required for jobs, but handy in PTB
    )

def unschedule_daily_for_user(app, uid: str):
    for job in app.job_queue.jobs():
        if job.name == _job_name(uid):
            job.schedule_removal()

async def daily_on(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    uid = str(update.effective_user.id)
    if uid not in users:
        await update.message.reply_text("first run /start.")
        return
    users[uid]["daily"] = True
    save_users(users)
    schedule_daily_for_user(context.application, uid)
    await update.message.reply_text("daily tips on ✅ — i’ll DM you every day at 2:00 PM IST.")

async def daily_off(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = load_users()
    uid = str(update.effective_user.id)
    if uid not in users:
        await update.message.reply_text("first run /start.")
        return
    users[uid]["daily"] = False
    save_users(users)
    unschedule_daily_for_user(context.application, uid)
    await update.message.reply_text("daily tips off ⏸️")

def _job_name_utc(uid: str) -> str:
    return f"{JOB_PREFIX_UTC}{uid}"

async def diag(update: Update, context: ContextTypes.DEFAULT_TYPE):
    bot_token = os.getenv("BOT_TOKEN", "")
    openai_key = os.getenv("OPENAI_API_KEY", "")
    openai_project = os.getenv("OPENAI_PROJECT", "")
    openai_model = os.getenv("OPENAI_MODEL", "")

    def mask(val: str) -> str:
        if not val:
            return "(not set)"
        if len(val) <= 8:
            return val
        return f"{val[:4]}…{val[-4:]}"

    msg = (
        "🔍 Diagnostics\n"
        f"BOT_TOKEN: {mask(bot_token)} (len={len(bot_token)})\n"
        f"OPENAI_API_KEY: {mask(openai_key)} (len={len(openai_key)})\n"
        f"OPENAI_PROJECT: {openai_project or '(not set)'}\n"
        f"OPENAI_MODEL: {openai_model or '(not set)'}"
    )
    await update.message.reply_text(msg)


# ----------------- error handler -----------------
async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    try:
        raise context.error
    except RetryAfter as e:
        if update and isinstance(update, Update) and update.effective_chat:
            await context.application.bot.send_message(
                chat_id=update.effective_chat.id,
                text=f"rate limited, retrying in {int(e.retry_after)}s…"
            )
    except (TimedOut, NetworkError):
        print("network timeout — will retry")
    except Exception as e:
        print("unexpected error:", repr(e))

# ----------------- wiring -----------------
def main():
    if not preflight_check():
        sys.exit(1)
    if not BOT_TOKEN:
        raise SystemExit("Set BOT_TOKEN env var.")

    # more generous timeouts to avoid transient failures
    req = HTTPXRequest(
        connect_timeout=30,
        read_timeout=90,
        write_timeout=30,
        pool_timeout=30,
    )

    app = ApplicationBuilder().token(BOT_TOKEN).request(req).build()

    convo = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            ASK_PERIOD_LEN: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_period_len)],
            ASK_DATES: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_dates)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

    app.add_handler(convo)
    app.add_handler(CommandHandler("tip_for_today", tip_for_today))
    app.add_handler(CommandHandler("logstart", logstart))
    app.add_handler(CommandHandler("setperiodlen", setperiodlen))
    # optional manual override:
    # app.add_handler(CommandHandler("setcycle", setcycle))
    app.add_handler(CommandHandler("profile", profile))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("all_profiles", all_profiles))  # admin-only
    app.add_handler(CommandHandler("daily_on", daily_on))
    app.add_handler(CommandHandler("daily_off", daily_off))
    app.add_handler(CommandHandler("diag", diag))

    # re-schedule for existing subscribers on restart
    users = load_users()
    for uid, data in users.items():
        if data.get("daily"):
            schedule_daily_for_user(app, str(uid))

    app.add_error_handler(error_handler)

    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
