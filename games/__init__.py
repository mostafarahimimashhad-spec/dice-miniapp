"""سالن بازی‌ها. برای بازی تازه: یک فایل با start و act بساز و اینجا ثبتش کن."""
from database import GameError
from i18n import TEXTS as ALL_TEXTS, t

from . import animated, cards, cups, treasure
from .common import PRESETS, Markup, button
from .texts import TEXTS

ALL_TEXTS.update(TEXTS)

BUTTON_GAMES = {"cups": cups, "cards": cards, "treasure": treasure}
ORDER = ("dice", "cups", "penalty", "basket", "darts", "cards", "treasure")


def menu(db, lang: str, uid: int):
    keys = [button(t(lang, "g_n_" + g), f"g:open:{g}") for g in ORDER]
    rows = [keys[i:i + 2] for i in range(0, len(keys), 2)]
    return t(lang, "g_menu", balance=f"{db.balance(uid):,}"), Markup(rows)


def stake_screen(db, lang: str, uid: int, game: str):
    keys = [button(f"🪙 {a:,}", f"g:bet:{game}:{a}") for a in PRESETS]
    rows = [keys[:3], keys[3:], [button(t(lang, "b_custom"), f"g:custom:{game}")],
            [button(t(lang, "g_back"), "g:menu")]]
    text = t(lang, "g_stake", name=t(lang, "g_n_" + game), how=t(lang, "g_h_" + game),
             balance=f"{db.balance(uid):,}")
    return text, Markup(rows)


async def play(db, context, message, uid: int, lang: str, game: str, stake: int):
    try:
        if game in BUTTON_GAMES:
            await BUTTON_GAMES[game].start(db, context, message, uid, lang, stake)
        else:
            await animated.play(db, context, message, uid, lang, game, stake)
    except GameError as exc:
        await message.reply_text(t(lang, exc.key))


async def on_button(db, context, query, uid: int, lang: str):
    parts = query.data.split(":")
    action = parts[1]
    if action == "noop":
        return
    if action == "menu":
        text, markup = menu(db, lang, uid)
        await query.message.reply_text(text, reply_markup=markup)
    elif action == "open" and parts[2] in ORDER:
        text, markup = stake_screen(db, lang, uid, parts[2])
        await query.message.reply_text(text, reply_markup=markup)
    elif action == "custom" and parts[2] in ORDER:
        context.user_data["awaiting_amount"] = "game:" + parts[2]
        await query.message.reply_text(t(lang, "send_amount"))
    elif action == "bet" and parts[2] in ORDER:
        await query.edit_message_reply_markup(reply_markup=None)  # جلوگیری از دوبار زدن
        await play(db, context, query.message, uid, lang, parts[2], int(parts[3]))
    elif action == "act":
        round_ = context.user_data.get("round")
        if not round_ or round_["id"] != parts[2]:
            await query.message.reply_text(t(lang, "g_expired"))
            return
        try:
            await BUTTON_GAMES[round_["game"]].act(db, context, query, uid, lang, round_, parts[3])
        except GameError as exc:
            await query.message.reply_text(t(lang, exc.key))
