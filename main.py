from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from datetime import datetime, timedelta
from functools import lru_cache
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import (
    BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, WebAppInfo,
    ReplyKeyboardMarkup, Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, TelegramError, TimedOut
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes, Defaults,
    MessageHandler, filters,
)

import games
from config import (
    ADMIN_ID, API_FOOTBALL_KEY, BOT_TIMEZONE, BOT_TOKEN, 
    DAILY_BONUS_POINTS, DAYS_AHEAD, DB_PATH, PROXY_URL, STARTING_POINTS,
    SUPPORT_USERNAME, SYNC_INTERVAL_SECONDS, WEBAPP_URL,
)
from database import DB, GameError
from football_api import ApiError, FootballAPI
from i18n import CHOOSE_LANGUAGE, LANG_NAMES, LANGS, TEXTS, t

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("football-game")

db = DB(DB_PATH)
football_api = FootballAPI(API_FOOTBALL_KEY, BOT_TIMEZONE, DAYS_AHEAD, PROXY_URL)

ODDS_COLUMNS = {"1": "odds_1", "X": "odds_x", "2": "odds_2", "O": "odds_o",
                "U": "odds_u", "BTTS_Y": "odds_by", "BTTS_N": "odds_bn"}
MENU = [["today", "live", "schedule"], ["wallet", "dice", "bets"],
        ["top", "daily", "history"], ["points", "lang"], ["help", "support"]]
# Button text in any language -> action, so old keyboards keep working.
ROUTES = {label: key[2:] for key, row in TEXTS.items() if key.startswith("b_") for label in row
          if any(key[2:] in line for line in MENU)}
ROUTES.update({old: "dice" for old in ("🎲 بازی تاس", "🎲 Dice", "🎲 Würfelspiel", "🎲 لعبة النرد")})
# History entries written by the previous version were stored as Persian text.
OLD_REASONS = {"خوش‌آمدگویی": "signup", "جایزه روزانه": "daily", "اصلاح مدیر": "admin",
               "ثبت پیش‌بینی": "bet", "تسویه پیش‌بینی برنده": "win",
               "بازگشت پیش‌بینی مسابقه لغوشده": "refund"}


INTRO = Path(__file__).with_name("assets") / "intro.mp4"
# Telegram's built-in full-screen effects (private chats only).
EFFECTS = {"party": "5046509860389126442", "fire": "5104841245755180586"}
MENU_COLORS = {"today": "success", "live": "danger", "schedule": "primary"}
LEVELS = (0, 3, 10, 25, 50)  # won predictions needed for each level
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def points(value: int) -> str:
    return f"{int(value):,}"


def local_time(value: str) -> str:
    try:
        return datetime.fromisoformat(value).astimezone(ZoneInfo(BOT_TIMEZONE)).strftime("%Y/%m/%d  %H:%M")
    except ValueError:
        return value.replace("T", " ")


def today_key() -> str:
    return datetime.now(ZoneInfo(BOT_TIMEZONE)).date().isoformat()


def register(user) -> bool:
    return db.register(user.id, user.username or "", user.first_name or "", STARTING_POINTS)


def lang_of(uid: int) -> str:
    row = db.get_user(uid)
    return (row or {}).get("lang") or ""


def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == ADMIN_ID)


def inline(text: str, data: str, style: str = "") -> InlineKeyboardButton:
    # "style" colours the button (Bot API 9.4); older Telegram apps just ignore it.
    return InlineKeyboardButton(text, callback_data=data, api_kwargs={"style": style} if style else None)


def button(lang: str, key: str, data: str, style: str = "") -> InlineKeyboardButton:
    return inline(t(lang, key), data, style)


def main_keyboard(lang: str):
    rows = [[KeyboardButton(t(lang, f"b_{name}"),
                            api_kwargs={"style": MENU_COLORS[name]} if name in MENU_COLORS else None)
             for name in line] for line in MENU]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True,
                               input_field_placeholder=t(lang, "placeholder"))


def home_inline(lang: str):
    return InlineKeyboardMarkup([
        [button(lang, "b_matches", "nav:schedule", "success"), button(lang, "b_live", "nav:live", "danger")],
        [button(lang, "b_dice", "nav:dice", "primary"), button(lang, "b_daily", "nav:daily", "primary")],
        [button(lang, "b_wallet", "nav:wallet"), button(lang, "b_bets", "nav:bets")],
        [button(lang, "b_top", "nav:top"), button(lang, "b_help", "nav:help")],
    ])


def language_keyboard():
    buttons = [InlineKeyboardButton(LANG_NAMES[code], callback_data=f"lang:{code}") for code in LANGS]
    return InlineKeyboardMarkup([buttons[i:i + 2] for i in range(0, len(buttons), 2)])


async def ask_language(message):
    await message.reply_text(CHOOSE_LANGUAGE, reply_markup=language_keyboard())


async def player(update: Update):
    """Register the sender; return their language, or ask for it and return ''."""
    register(update.effective_user)
    lang = lang_of(update.effective_user.id)
    if not lang:
        await ask_language(update.effective_message)
    return lang


async def safe_edit(query, text: str, markup=None):
    if query.message is not None and not getattr(query.message, "text", None):
        # The intro animation keeps its caption and buttons; the screen comes as a new message.
        await query.get_bot().send_message(query.message.chat.id, text, reply_markup=markup)
        return
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as exc:
        # Pressing "refresh" when nothing changed is not an error.
        if "not modified" not in str(exc).lower():
            raise


async def send_effect(bot, chat_id: int, text: str, effect: str, **kwargs):
    try:
        return await bot.send_message(chat_id, text, message_effect_id=EFFECTS[effect], **kwargs)
    except BadRequest:  # effect not accepted: the message matters more
        return await bot.send_message(chat_id, text, **kwargs)


@lru_cache(maxsize=1)
def intro_key() -> str:
    # A different intro.mp4 gets a different key: replace the file and restart the bot.
    return "intro:" + hashlib.sha1(INTRO.read_bytes()).hexdigest()[:12]


async def send_intro(bot, chat_id: int, caption: str, markup):
    """The animation shown on /start, with the caption and buttons under it.

    The file is uploaded once and Telegram's file_id is reused afterwards.
    Without the file, or if Telegram refuses it, a plain message is sent.
    """
    if INTRO.exists():
        key = intro_key()
        cached = db.get_meta(key)
        for source in ([cached, INTRO] if cached else [INTRO]):
            try:
                sent = await bot.send_animation(chat_id, source, caption=caption, reply_markup=markup,
                                                read_timeout=90, write_timeout=90)
            except BadRequest as exc:  # e.g. a file_id from an older bot token
                log.warning("Intro animation refused: %s", exc)
                continue
            except NetworkError as exc:  # includes timeouts; the text message must still arrive
                log.warning("Intro upload failed: %s", exc)
                break
            if sent.animation:
                db.set_meta(key, sent.animation.file_id)
            return
    await bot.send_message(chat_id, caption, reply_markup=markup)


def welcome_text(user, lang: str, gifted: bool) -> str:
    parts = [t(lang, "welcome", name=escape(user.first_name or ""), pid=db.get_user(user.id)["public_id"])]
    if gifted:
        parts.append(t(lang, "gift", points=points(STARTING_POINTS)))
    parts.append(t(lang, "about"))
    return "\n\n".join(parts)


async def send_menu(bot, chat_id: int, lang: str, gifted: bool):
    """Attach the bottom keyboard (a message cannot carry both keyboard kinds)."""
    if gifted:
        await send_effect(bot, chat_id, t(lang, "pick_below"), "party", reply_markup=main_keyboard(lang))
    else:
        await bot.send_message(chat_id, t(lang, "pick_below"), reply_markup=main_keyboard(lang))


# ---------- screens: each returns (text, inline keyboard or None) ----------

def matches_screen(lang: str, mode: str):
    start = datetime.now(ZoneInfo(BOT_TIMEZONE)).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.list_matches(mode, 15, start.isoformat(), (start + timedelta(days=1)).isoformat())
    title = t(lang, "t_all" if mode == "upcoming" else f"t_{mode}")
    refresh = [button(lang, "b_refresh", f"nav:{'schedule' if mode == 'upcoming' else mode}", "primary"),
               button(lang, "b_home", "nav:home")]
    if not rows:
        return f"{title}\n\n{t(lang, 'no_matches')}", InlineKeyboardMarkup([refresh])
    blocks, buttons, league = [title], [], None
    for m in rows:
        block = ""
        if m["league_name"] != league:
            league = m["league_name"]
            if league:
                block = f"━━━━━━━━━━━━\n🏆 <b>{escape(league)}</b>\n"
        home, away = escape(m["home"]), escape(m["away"])
        if m["status"] == "LIVE":
            score = f"{m['home_goals']} - {m['away_goals']}" if m["home_goals"] is not None else "🆚"
            block += f"⚽ {home}  <b>{score}</b>  {away}\n{t(lang, 'live')}"
        else:
            block += f"⚽ <b>{home}</b> 🆚 <b>{away}</b>\n{t(lang, 'upcoming')} · {local_time(m['kickoff'])}"
        # Stop at a whole match: cutting the text could break an HTML tag.
        if sum(len(b) + 2 for b in blocks) + len(block) > 3800:
            break
        blocks.append(block)
        if m["status"] == "OPEN":
            mark = "🎯" if m["odds_1"] is not None else "👀"
            buttons.append([inline(f"{mark} {m['home']} - {m['away']}", f"match:{m['id']}")])
    buttons.append(refresh)
    return "\n\n".join(blocks), InlineKeyboardMarkup(buttons)


def match_screen(lang: str, match_id: int):
    m = db.get_match(match_id)
    if not m or m["status"] not in ("OPEN", "LIVE"):
        return t(lang, "unavailable"), home_inline(lang)
    started = m["status"] == "LIVE" or datetime.fromisoformat(m["kickoff"]) <= datetime.now(ZoneInfo(BOT_TIMEZONE))
    league = escape(m["league_name"]) if m["league_name"] else t(lang, "football_match")
    text = (f"⚽ <b>{escape(m['home'])}</b> 🆚 <b>{escape(m['away'])}</b>\n━━━━━━━━━━━━\n"
            f"🏆 {league}\n🗓 {local_time(m['kickoff'])}\n\n")
    if m["home_goals"] is not None and m["away_goals"] is not None:
        text += t(lang, "score", hg=m["home_goals"], ag=m["away_goals"]) + "\n\n"
    if started:
        return text + t(lang, "closed_started"), home_inline(lang)
    odds = [(k, float(m[col])) for k, col in ODDS_COLUMNS.items() if m[col] is not None and float(m[col]) > 1]
    if not odds:
        return text + t(lang, "no_odds_card"), home_inline(lang)
    buttons = [[inline(f"{t(lang, 'm_' + k)}  •  {odd:.2f}", f"pick:{match_id}:{k}")] for k, odd in odds]
    buttons.append([button(lang, "b_back_matches", "nav:schedule")])
    return text + t(lang, "open_markets"), InlineKeyboardMarkup(buttons)


def level_info(won: int):
    """Level number, progress bar and wins still needed (None at the top level)."""
    level = max(i for i, need in enumerate(LEVELS) if won >= need)
    if level == len(LEVELS) - 1:
        return level, "▰" * 10, None
    low, high = LEVELS[level], LEVELS[level + 1]
    filled = 10 * (won - low) // (high - low)
    return level, "▰" * filled + "▱" * (10 - filled), high - won


def wallet_screen(lang: str, uid: int):
    user, stats = db.get_user(uid), db.profile(uid)
    level, bar, needed = level_info(stats["won"])
    finished = stats["won"] + stats["lost"]
    text = t(lang, "wallet", balance=points(user["balance"]), pid=user["public_id"],
             bonus=points(DAILY_BONUS_POINTS), level=t(lang, f"lv{level}"), bar=bar,
             next=t(lang, "lv_max") if needed is None else t(lang, "lv_next", n=needed),
             rate=f"{round(100 * stats['won'] / finished)}%" if finished else "—", **stats)
    return text, InlineKeyboardMarkup([
        [button(lang, "b_claim", "nav:daily", "success")],
        [button(lang, "b_history", "nav:history"), button(lang, "b_points", "nav:points")],
        [button(lang, "b_home", "nav:home")]])


def bets_screen(lang: str, uid: int):
    rows = db.user_bets(uid, 10)
    if not rows:
        return t(lang, "no_bets"), None
    blocks = [t(lang, "bets_title")]
    for b in rows:
        score = f"  ({b['home_goals']}-{b['away_goals']})" if b["home_goals"] is not None else ""
        blocks.append(f"<b>#{b['id']}</b> ⚽ {escape(b['home'])} - {escape(b['away'])}{score}\n"
                      f"{t(lang, 'm_' + b['selection'])} · 🪙 {points(b['stake'])}\n"
                      f"{t(lang, 's_' + b['status'])}")
    return "\n\n".join(blocks), None


def history_screen(lang: str, uid: int):
    rows = db.transactions_for_user(uid)
    if not rows:
        return t(lang, "no_history"), None
    blocks = [t(lang, "history_title")]
    for r in rows:
        reason = OLD_REASONS.get(r["reason"], r["reason"])
        if reason.startswith(("dice", "بازی تاس")):
            reason = "dice"
        if reason.startswith("game:"):
            label = t(lang, "g_n_" + reason[5:])
        else:
            label = t(lang, f"r_{reason}") if f"r_{reason}" in TEXTS else escape(reason)
        mark, sign = ("🟢", "+") if r["delta"] > 0 else ("🔴", "") if r["delta"] < 0 else ("⚪️", "")
        blocks.append(f"{label} · {local_time(r['created_at'])}\n"
                      f"{mark} <b>{sign}{points(r['delta'])}</b> → {points(r['balance_after'])}")
    return "\n\n".join(blocks), None


def top_screen(lang: str, uid: int):
    lines = [t(lang, "top_title"), ""]
    for i, r in enumerate(db.leaderboard(), 1):
        name = escape(r["first_name"] or r["username"] or t(lang, "player"))
        you = f"  {t(lang, 'you')}" if r["user_id"] == uid else ""
        lines.append(f"{MEDALS.get(i, f'{i}.')} <b>{name}</b> <code>{r['public_id']}</code>\n"
                     f"      🪙 {points(r['balance'])}{you}")
    return "\n".join(lines), None


def daily_screen(lang: str, uid: int):
    try:
        balance = db.claim_daily_bonus(uid, today_key(), DAILY_BONUS_POINTS)
    except GameError as exc:
        return t(lang, exc.key), None
    return t(lang, "daily_ok", amount=points(DAILY_BONUS_POINTS), balance=points(balance)), None


def points_screen(lang: str):
    text = t(lang, "free_points")
    return text, None


def screen(action: str, lang: str, uid: int):
    if action in ("today", "live"):
        return matches_screen(lang, action)
    if action == "schedule":
        return matches_screen(lang, "upcoming")
    if action == "top":
        return top_screen(lang, uid)
    if action == "points":
        return points_screen(lang)
    return {"wallet": wallet_screen, "dice": lambda lang, uid: games.menu(db, lang, uid), "bets": bets_screen,
            "history": history_screen, "daily": daily_screen}[action](lang, uid)


async def run_action(action: str, update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str):
    """A menu button or command, answered with a new message."""
    message = update.effective_message
    if action == "lang":
        await ask_language(message)
    elif action == "help":
        text = t(lang, "help")
        if is_admin(update):
            text += "\n\n" + t(lang, "admin_help")
        await message.reply_text(text, reply_markup=main_keyboard(lang))
    elif action == "daily":
        text, _ = daily_screen(lang, update.effective_user.id)
        if text.startswith("🎁"):  # claimed just now
            await send_effect(context.bot, message.chat_id, text, "party", reply_markup=main_keyboard(lang))
        else:
            await message.reply_text(text, reply_markup=main_keyboard(lang))
    elif action == "support":
        if SUPPORT_USERNAME:
            await message.reply_text(f"{t(lang, 'support_link')} https://t.me/{SUPPORT_USERNAME.lstrip('@')}")
        else:
            context.user_data["support_message"] = True
            await message.reply_text(t(lang, "support_ask"))
    else:
        text, markup = screen(action, lang, update.effective_user.id)
        await message.reply_text(text, reply_markup=markup or main_keyboard(lang))


async def place_bet_text(lang: str, context, uid: int, mid: int, selection: str, amount: int) -> str:
    try:
        bet_id, balance, potential = db.place_bet(uid, mid, selection, amount)
    except GameError as exc:
        return t(lang, exc.key)
    context.user_data.pop("pending_bet", None)
    return t(lang, "bet_ok", id=bet_id, market=t(lang, "m_" + selection), stake=points(amount),
             potential=points(potential), balance=points(balance))


# ---------- player handlers ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    created = register(update.effective_user)
    context.user_data.pop("awaiting_amount", None)
    context.user_data.pop("support_message", None)
    lang = lang_of(update.effective_user.id)
    chat_id = update.effective_chat.id
    if not lang:
        context.user_data["gifted"] = context.user_data.get("gifted") or created
        await send_intro(context.bot, chat_id, CHOOSE_LANGUAGE, language_keyboard())
        return
    await send_intro(context.bot, chat_id, welcome_text(update.effective_user, lang, created), home_inline(lang))
    await send_menu(context.bot, chat_id, lang, created)


def command(action: str):
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        lang = await player(update)
        if lang:
            await run_action(action, update, context, lang)
    return handler


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:  # ignore edited messages
        return
    user = update.effective_user
    lang = await player(update)
    if not lang:
        return
    text = (update.message.text or "").strip()
    action = ROUTES.get(text)
    if action:  # a menu button cancels any pending question
        context.user_data.pop("support_message", None)
        context.user_data.pop("awaiting_amount", None)
        await run_action(action, update, context, lang)
        return
    if context.user_data.pop("support_message", None):
        try:
            pid = db.get_user(user.id)["public_id"]
            await context.bot.send_message(ADMIN_ID, f"📩 {escape(user.first_name or '')} | {pid} | {user.id}\n\n{escape(text[:3000])}")
            await update.message.reply_text(t(lang, "support_sent"))
        except TelegramError:
            await update.message.reply_text(t(lang, "support_fail"))
        return
    awaiting = context.user_data.get("awaiting_amount")
    if not awaiting:
        await update.message.reply_text(t(lang, "unknown"), reply_markup=main_keyboard(lang))
        return
    try:  # int() also accepts Persian and Arabic digits
        amount = int(text.replace(",", "").replace("٬", "").replace(".", "").replace(" ", ""))
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(t(lang, "bad_number"))
        return
    context.user_data.pop("awaiting_amount", None)
    if awaiting.startswith("game:"):
        await games.play(db, context, update.message, user.id, lang, awaiting[5:], amount)
    elif context.user_data.get("pending_bet"):
        mid, selection = context.user_data["pending_bet"]
        await update.message.reply_text(await place_bet_text(lang, context, user.id, mid, selection, amount))


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        await q.answer()
    except BadRequest:  # the button press is too old to acknowledge
        pass
    uid = q.from_user.id
    created = register(q.from_user)
    data = q.data or ""
    if data.startswith("lang:"):
        lang = data.split(":")[1]
        if lang not in LANGS:
            return
        first_time = not lang_of(uid)
        db.set_lang(uid, lang)
        gifted = bool(context.user_data.pop("gifted", created)) and first_time
        if getattr(q.message, "animation", None):
            try:
                await q.edit_message_caption(welcome_text(q.from_user, lang, gifted),
                                             reply_markup=home_inline(lang))
            except BadRequest as exc:
                if "not modified" not in str(exc).lower():
                    raise
        elif first_time:
            await safe_edit(q, welcome_text(q.from_user, lang, gifted), home_inline(lang))
        else:
            await safe_edit(q, t(lang, "lang_set"))
        await send_menu(context.bot, q.message.chat.id, lang, gifted)
        return
    lang = lang_of(uid)
    if not lang:
        await ask_language(q.message)
        return
    context.user_data.pop("awaiting_amount", None)
    context.user_data.pop("support_message", None)
    parts = data.split(":")
    if data == "nav:home":
        await safe_edit(q, t(lang, "home"), home_inline(lang))
    elif data.startswith("match:"):
        await safe_edit(q, *match_screen(lang, int(parts[1])))
    elif data.startswith("pick:"):
        mid, sel = int(parts[1]), parts[2]
        m = db.get_match(mid)
        col = ODDS_COLUMNS.get(sel)
        if not m or not col or m["status"] != "OPEN" or m[col] is None:
            await safe_edit(q, t(lang, "unavailable"), home_inline(lang))
            return
        context.user_data["pending_bet"] = (mid, sel)
        presets = [inline(f"🪙 {points(a)}", f"betpreset:{mid}:{sel}:{a}", "success")
                   for a in (1_000, 5_000, 10_000, 50_000)]
        buttons = [presets[:2], presets[2:], [button(lang, "b_custom", f"betcustom:{mid}:{sel}", "primary")]]
        buttons.append([button(lang, "b_back_match", f"match:{mid}")])
        await safe_edit(q, t(lang, "bet_screen", market=t(lang, "m_" + sel), home=escape(m["home"]), away=escape(m["away"]),
                             odd=f"{float(m[col]):.2f}", balance=points(db.balance(uid))),
                        InlineKeyboardMarkup(buttons))
    elif data.startswith("betpreset:"):
        # Remove the buttons first so a double tap cannot place the bet twice.
        await q.edit_message_reply_markup(reply_markup=None)
        text = await place_bet_text(lang, context, uid, int(parts[1]), parts[2], int(parts[3]))
        await safe_edit(q, text, home_inline(lang))
    elif data.startswith("betcustom:"):
        context.user_data["pending_bet"] = (int(parts[1]), parts[2])
        context.user_data["awaiting_amount"] = "bet"
        await safe_edit(q, t(lang, "send_amount"))
    elif data.startswith("nav:"):
        action = parts[1]
        if action in ("deposit", "withdraw", "convert"):  # buttons on very old messages
            action = "points"
        if action == "help":
            await safe_edit(q, t(lang, "help"), home_inline(lang))
        elif action in ("today", "live", "schedule", "wallet", "dice", "bets", "top", "daily", "points", "history"):
            text, markup = screen(action, lang, uid)
            await safe_edit(q, text, markup or home_inline(lang))


async def stake_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await player(update)
    if not lang:
        return
    pending = context.user_data.get("pending_bet")
    if not pending:
        await update.effective_message.reply_text(t(lang, "choose_market_first"))
        return
    try:
        amount = int(context.args[0].replace(",", ""))
    except (IndexError, ValueError):
        await update.effective_message.reply_text(t(lang, "usage", usage="/stake 25000"))
        return
    await update.effective_message.reply_text(
        await place_bet_text(lang, context, update.effective_user.id, *pending, amount))



async def diceapp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Open the secure dice Mini App in Telegram."""
    lang = await player(update)
    if not lang:
        return
    if not WEBAPP_URL.startswith("https://"):
        await update.effective_message.reply_text(
            "برای باز کردن بازی جدید، ابتدا آدرس HTTPS عمومی Mini App را در متغیر WEBAPP_URL تنظیم کن."
        )
        return
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("🎲 اجرای تاس سه‌بعدی", web_app=WebAppInfo(url=WEBAPP_URL))
    ]])
    await update.effective_message.reply_text(
        "🎲 بازی تاس سه‌بعدی آماده است. برای ورود روی دکمه زیر بزن:",
        reply_markup=keyboard,
    )

async def dice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await player(update)
    if not lang:
        return
    if not context.args:
        await run_action("dice", update, context, lang)
        return
    try:
        amount = int(context.args[0].replace(",", ""))
    except ValueError:
        await update.effective_message.reply_text(t(lang, "usage", usage="/dice 10000"))
        return
    await games.play(db, context, update.effective_message, update.effective_user.id, lang, "dice", amount)


async def on_game(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        await q.answer()
    except BadRequest:
        pass
    register(q.from_user)
    lang = lang_of(q.from_user.id)
    if not lang:
        await ask_language(q.message)
        return
    context.user_data.pop("awaiting_amount", None)
    context.user_data.pop("support_message", None)
    await games.on_button(db, context, q, q.from_user.id, lang)


async def code_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await player(update)
    if not lang:
        return
    if not context.args:
        await update.effective_message.reply_text(t(lang, "code_how"))
        return
    try:
        amount, balance = db.redeem_code(update.effective_user.id, context.args[0])
    except GameError as exc:
        await update.effective_message.reply_text(t(lang, exc.key))
        return
    await update.effective_message.reply_text(t(lang, "code_ok", amount=points(amount), balance=points(balance)))


# ---------- admin ----------

def admin_only(handler):
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if is_admin(update):
            register(update.effective_user)
            await handler(update, context, lang_of(ADMIN_ID) or "fa")
    return wrapped


async def reply_retry(message, text: str):
    # A timeout may occur after Telegram accepted the message.
    for attempt in range(3):
        try:
            return await message.reply_text(text)
        except (TimedOut, NetworkError) as exc:
            log.warning("Reply attempt %s failed: %s", attempt + 1, exc)
            await asyncio.sleep(2 ** attempt)


def api_reason(lang: str, exc: ApiError) -> str:
    return t(lang, exc.key) + (f"\n({escape(exc.detail[:300])})" if exc.detail else "")


@admin_only
async def sync_admin(update, context, lang):
    await reply_retry(update.effective_message, t(lang, "sync_start"))
    try:
        result = await football_api.sync(db)
    except ApiError as exc:
        log.warning("Admin sync failed: %s", exc)
        await reply_retry(update.effective_message, t(lang, "sync_fail", reason=api_reason(lang, exc)))
        return
    db.set_meta("last_full_sync", str(time.time()))
    await reply_retry(update.effective_message, t(lang, "sync_done", **{
        k: result[k] for k in ("imported", "updated", "settled", "voided", "odds_errors")}))
    await send_result_notifications(context.application, result["notifications"])


@admin_only
async def apitest_cmd(update, context, lang):
    try:
        info = await football_api.diagnose()
        text = t(lang, "api_ok", **{k: escape(str(v)) for k, v in info.items()})
    except ApiError as exc:
        text = "❗ " + api_reason(lang, exc)
    await reply_retry(update.effective_message, text)


@admin_only
async def stats_cmd(update, context, lang):
    s = db.stats()
    s["points"] = points(s["points"])
    await update.effective_message.reply_text(t(lang, "stats", **s))


@admin_only
async def users_cmd(update, context, lang):
    lines = [f"{r['public_id']} | {r['user_id']} | {escape(r['first_name'][:40])} | {points(r['balance'])}" for r in db.users(50)]
    lines.insert(0, t(lang, "users_title"))
    while len("\n".join(lines)) > 4000:  # drop whole lines so no HTML entity is cut
        lines.pop()
    await update.effective_message.reply_text("\n".join(lines))


@admin_only
async def addpoints_cmd(update, context, lang):
    try:
        target, amount = context.args[0], int(context.args[1])
    except (IndexError, ValueError):
        await update.effective_message.reply_text(t(lang, "usage", usage="/addpoints FC-XXXXXX 5000"))
        return
    uid = db.resolve_user_id(target)
    try:
        if uid is None:
            raise GameError("user_missing")
        balance = db.add_points(uid, amount)
    except GameError as exc:
        await update.effective_message.reply_text(t(lang, exc.key))
        return
    await update.effective_message.reply_text(f"{t(lang, 'admin_done')} {points(balance)}")
    try:
        await context.bot.send_message(uid, t(lang_of(uid), "balance_changed", balance=points(balance)))
    except TelegramError as exc:
        log.info("Could not notify user %s: %s", uid, exc)


@admin_only
async def setcode_cmd(update, context, lang):
    try:
        code, amount = context.args[0].upper(), int(context.args[1])
        if amount <= 0:
            raise ValueError
    except (IndexError, ValueError):
        await update.effective_message.reply_text(t(lang, "usage", usage="/setcode GOAL25 50000"))
        return
    db.set_gift_code(code, amount)
    await update.effective_message.reply_text(f"{t(lang, 'admin_done')} {escape(code)} = {points(amount)}")


async def close_match(update, context, lang, numbers: int, usage: str):
    try:
        values = [int(a.lstrip("#")) for a in context.args]
        if len(values) != numbers:
            raise ValueError
        db.settle(*values) if numbers == 3 else db.void(*values)
    except GameError as exc:
        await update.effective_message.reply_text(t(lang, exc.key))
        return
    except ValueError:
        await update.effective_message.reply_text(t(lang, "usage", usage=usage))
        return
    await update.effective_message.reply_text(t(lang, "admin_done"))
    await send_result_notifications(context.application, db.match_settlement_notices(values[0]))


@admin_only
async def settle_cmd(update, context, lang):
    await close_match(update, context, lang, 3, "/settle MATCH_ID 2 1")


@admin_only
async def void_cmd(update, context, lang):
    await close_match(update, context, lang, 1, "/void MATCH_ID")


# ---------- background sync ----------

async def send_result_notifications(app: Application, rows: list[dict]):
    for row in rows:
        lang = lang_of(row["user_id"]) or "fa"
        won = row["status"] == "WON"
        result = t(lang, f"n_{row['status'].lower()}", points=points(row["payout"] if won else row["stake"]))
        hg = "-" if row["home_goals"] is None else row["home_goals"]
        ag = "-" if row["away_goals"] is None else row["away_goals"]
        text = (f"{t(lang, 'n_title', id=row['bet_id'])}\n\n"
                f"⚽ {escape(row['home'])}  <b>{hg} - {ag}</b>  {escape(row['away'])}\n\n{result}")
        try:
            if won:
                await send_effect(app.bot, row["user_id"], text, "party")
            else:
                await app.bot.send_message(row["user_id"], text)
        except TelegramError as exc:
            log.info("Could not notify user %s: %s", row["user_id"], exc)


async def sync_worker(app: Application):
    """Full sync every few hours; cheap score refresh while bets are waiting.

    The last sync time is kept in the database, so restarting the bot does not
    spend the daily API quota again.
    """
    await asyncio.sleep(3)
    interval = max(3600, SYNC_INTERVAL_SECONDS)
    last_refresh = retry_after = 0.0
    while football_api.configured:
        now = time.time()
        try:
            result = None
            if now >= retry_after and now - float(db.get_meta("last_full_sync", "0")) >= interval:
                retry_after = now + 1800  # if it fails, do not hammer the API
                result = await football_api.sync(db)
                db.set_meta("last_full_sync", str(time.time()))
            elif (now - last_refresh >= 1800 and db.matches_needing_result()
                  and (football_api.daily_left is None or football_api.daily_left > 20)):
                last_refresh = now
                result = await football_api.refresh_results(db)
            if result:
                log.info("Football sync: %s", {k: v for k, v in result.items() if k != "notifications"})
                await send_result_notifications(app, result["notifications"])
        except ApiError as exc:
            log.warning("Automatic football sync failed: %s", exc)
        except Exception:
            log.exception("Automatic football sync failed")
        await asyncio.sleep(60)
    log.warning("API_FOOTBALL_KEY is not configured; automatic fixture import is disabled.")


async def set_profile(app: Application):
    """The description Telegram shows before "Start". Sent only when the text changes."""
    texts = [(lang, t(lang, "desc"), t(lang, "short_desc")) for lang in LANGS]
    version = hashlib.sha1(repr(texts).encode()).hexdigest()[:12]
    if db.get_meta("profile_version") == version:
        return
    for lang, desc, short in texts:
        for code in ((lang, None) if lang == "en" else (lang,)):
            await app.bot.set_my_description(desc, language_code=code)
            await app.bot.set_my_short_description(short, language_code=code)
    db.set_meta("profile_version", version)


async def post_init(app: Application):
    try:
        for lang in LANGS:
            commands = [BotCommand(name, t(lang, key)[:256]) for name, key in (
                ("start", "b_home"), ("matches", "b_matches"), ("today", "b_today"), ("live", "b_live"),
                ("wallet", "b_wallet"), ("games", "b_dice"), ("dice", "g_n_dice"), ("bets", "b_bets"),
                ("language", "b_lang"), ("help", "b_help"))]
            await app.bot.set_my_commands(commands, language_code=lang)
            if lang == "en":
                await app.bot.set_my_commands(commands)
        await set_profile(app)
    except TelegramError as exc:
        log.warning("Could not set the bot menu or description: %s", exc)
    app.bot_data["sync_task"] = asyncio.create_task(sync_worker(app), name="football-api-sync")


async def stop_sync_worker(app: Application):
    task = app.bot_data.pop("sync_task", None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled bot error", exc_info=context.error)
    if isinstance(context.error, NetworkError) and not isinstance(context.error, BadRequest):
        return  # replying over the same broken connection would fail too
    if isinstance(update, Update) and update.effective_message and update.effective_user:
        try:
            await update.effective_message.reply_text(t(lang_of(update.effective_user.id), "error"))
        except TelegramError:
            pass


def build_app():
    if not BOT_TOKEN or BOT_TOKEN.startswith("PASTE_"):
        raise SystemExit("Set BOT_TOKEN in local_config.py / توکن ربات را در local_config.py بگذار.")
    builder = (Application.builder().token(BOT_TOKEN)
               .defaults(Defaults(parse_mode=ParseMode.HTML))
               .connect_timeout(30).read_timeout(30).write_timeout(30).pool_timeout(30)
               .get_updates_connect_timeout(30).get_updates_read_timeout(40)
               .post_init(post_init).post_stop(stop_sync_worker))
    if PROXY_URL:
        builder = builder.proxy(PROXY_URL).get_updates_proxy(PROXY_URL)
    app = builder.build()
    private = filters.ChatType.PRIVATE
    handlers = {
        "start": start, "diceapp": diceapp_cmd, "help": command("help"), "language": command("lang"),
        "matches": command("schedule"), "today": command("today"), "live": command("live"),
        "wallet": command("wallet"), "bets": command("bets"), "stake": stake_cmd, "dice": dice_cmd,
        "code": code_cmd, "games": command("dice"), "addcoins": addpoints_cmd, "sync": sync_admin, "apitest": apitest_cmd, "stats": stats_cmd,
        "users": users_cmd, "addpoints": addpoints_cmd, "setcode": setcode_cmd,
        "settle": settle_cmd, "void": void_cmd,
    }
    for name, handler in handlers.items():
        app.add_handler(CommandHandler(name, handler, filters=private))
    app.add_handler(CallbackQueryHandler(on_game, pattern="^g:"))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & private, on_text))
    app.add_error_handler(error_handler)
    return app


def main():
    delay = 5
    while True:
        app = build_app()
        log.info("Football coin game bot starting")
        try:
            app.run_polling(allowed_updates=Update.ALL_TYPES, close_loop=False, bootstrap_retries=-1)
            break
        except (TimedOut, NetworkError) as exc:
            log.warning("Telegram connection failed (%s); retrying in %s seconds", type(exc).__name__, delay)
            time.sleep(delay)
            delay = min(delay * 2, 60)


if __name__ == "__main__":
    main()
