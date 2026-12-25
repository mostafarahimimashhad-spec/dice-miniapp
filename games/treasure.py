"""شکار گنج: ۹ خانه و ۲ بمب، با امکان برداشت در هر مرحله."""
import secrets

from i18n import t

from .common import Markup, after_game, button, check_stake, new_round, settle

TILES, BOMBS = 9, 2


def prize(found: int) -> int:
    survive = 1.0
    for i in range(found):
        survive *= (TILES - BOMBS - i) / (TILES - i)
    return round(10 * (1 / survive - 1))


def board(lang: str, round_: dict, reveal: bool = False) -> Markup:
    keys = []
    for i in range(TILES):
        if reveal and i in round_["bombs"]:
            face = "💣"
        else:
            face = "💎" if i in round_["open"] else "⬜️"
        keys.append(button(face, "g:noop" if reveal or i in round_["open"] else f"g:act:{round_['id']}:{i}"))
    rows = [keys[i:i + 3] for i in range(0, TILES, 3)]
    if round_["open"] and not reveal:
        rows.append([button(t(lang, "g_collect"), f"g:act:{round_['id']}:c")])
    return Markup(rows)


async def start(db, context, message, uid: int, lang: str, stake: int):
    check_stake(db, uid, stake)
    bombs = set(secrets.SystemRandom().sample(range(TILES), BOMBS))
    round_ = new_round(context, "treasure", stake, bombs=bombs, open=set())
    await message.reply_text(t(lang, "g_field", found=0, percent=0), reply_markup=board(lang, round_))


async def act(db, context, query, uid: int, lang: str, round_: dict, choice: str):
    opened, percent = round_["open"], None
    if choice == "c":
        if not opened:
            return
        percent, title = prize(len(opened)), "💰"
    elif int(choice) in round_["bombs"]:
        percent, title = -10, "💥"
    else:
        opened.add(int(choice))
        if len(opened) == TILES - BOMBS:
            percent, title = prize(len(opened)), "🏆"
    if percent is None:
        await query.edit_message_text(t(lang, "g_field", found=len(opened), percent=prize(len(opened))),
                                      reply_markup=board(lang, round_))
        return
    context.user_data.pop("round", None)
    text = settle(db, lang, uid, "treasure", round_["stake"], percent, f"{title} 💎 × {len(opened)}")
    await query.edit_message_text(text, reply_markup=board(lang, round_, reveal=True))
    await query.message.reply_text(t(lang, "g_n_treasure"), reply_markup=after_game(lang, "treasure"))
