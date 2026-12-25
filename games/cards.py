"""بالا یا پایین. درصد برد طوری است که هیچ کارتی مزیت آماری ندارد."""
import secrets

from i18n import t

from .common import Markup, after_game, button, check_stake, new_round, settle

NAMES = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")


def win_percent(card: int, guess: str) -> int:
    winners = 12 - card if guess == "h" else card  # card: 0..12
    return round(10 * (12 - winners) / winners)


async def start(db, context, message, uid: int, lang: str, stake: int):
    check_stake(db, uid, stake)
    card = 1 + secrets.randbelow(11)  # بدون A و K تا هر دو دکمه معنا داشته باشند
    round_ = new_round(context, "cards", stake, card=card)
    keys = [[button(f"{t(lang, key)}  +{win_percent(card, g)}%", f"g:act:{round_['id']}:{g}")
             for g, key in (("h", "g_high"), ("l", "g_low"))]]
    await message.reply_text(t(lang, "g_card", card=NAMES[card]), reply_markup=Markup(keys))


async def act(db, context, query, uid: int, lang: str, round_: dict, guess: str):
    context.user_data.pop("round", None)
    card, drawn = round_["card"], secrets.randbelow(13)
    if drawn == card:
        percent = 0
    elif (drawn > card) == (guess == "h"):
        percent = win_percent(card, guess)
    else:
        percent = -10
    text = settle(db, lang, uid, "cards", round_["stake"], percent,
                  f"🃏 {NAMES[card]} ➜ <b>{NAMES[drawn]}</b>")
    await query.edit_message_text(text, reply_markup=after_game(lang, "cards"))
