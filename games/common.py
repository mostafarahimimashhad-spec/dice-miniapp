"""ابزار مشترک همه بازی‌ها."""
from __future__ import annotations

import secrets

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup

from database import GameError
from i18n import t

MIN_STAKE, MAX_STAKE = 10, 10_000_000
PRESETS = (1_000, 5_000, 10_000, 50_000, 100_000)


def button(text: str, data: str) -> Btn:
    return Btn(text, callback_data=data)


def after_game(lang: str, game: str) -> Markup:
    return Markup([[button(t(lang, "g_again"), f"g:open:{game}"),
                    button(t(lang, "g_back"), "g:menu")]])


def check_stake(db, uid: int, stake: int):
    if not MIN_STAKE <= stake <= MAX_STAKE:
        raise GameError("dice_limits")
    if stake > db.balance(uid):
        raise GameError("not_enough")


def new_round(context, game: str, stake: int, **state) -> dict:
    """فقط یک دور باز برای هر کاربر؛ دکمه‌های دور قبلی از کار می‌افتند."""
    round_ = {"game": game, "stake": stake, "id": secrets.token_hex(3), **state}
    context.user_data["round"] = round_
    return round_


def settle(db, lang: str, uid: int, game: str, stake: int, percent: int, title: str) -> str:
    result = db.play_game(uid, game, stake, percent)
    delta = result["delta"]
    return t(lang, "g_result", title=title, stake=f"{stake:,}", percent=f"{percent:+d}",
             arrow="📈" if delta > 0 else "📉" if delta < 0 else "➖",
             delta=f"{delta:+,}", balance=f"{result['balance']:,}")
