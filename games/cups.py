"""گل زیر لیوان."""
import asyncio
import secrets

from i18n import t

from .common import Markup, after_game, button, check_stake, new_round, settle

CUP, FLOWER = "🥤", "🌸"
FRAMES = ("🌸 🥤 🥤", "🥤 🥤 🥤", "🔄 🥤 🥤", "🥤 🔄 🥤", "🥤 🥤 🔄", "🥤 🥤 🥤")


async def start(db, context, message, uid: int, lang: str, stake: int):
    check_stake(db, uid, stake)
    sent = await message.reply_text(t(lang, "g_shuffle") + "\n\n" + FRAMES[0])
    for frame in FRAMES[1:]:
        await asyncio.sleep(0.7)  # کمتر از این، تلگرام محدود می‌کند
        await sent.edit_text(t(lang, "g_shuffle") + "\n\n" + frame)
    round_ = new_round(context, "cups", stake, flower=secrets.randbelow(3))
    keys = [[button(f"{CUP} {i + 1}", f"g:act:{round_['id']}:{i}") for i in range(3)]]
    await sent.edit_text(t(lang, "g_pick_cup"), reply_markup=Markup(keys))


async def act(db, context, query, uid: int, lang: str, round_: dict, choice: str):
    context.user_data.pop("round", None)
    won = int(choice) == round_["flower"]
    cups = " ".join(FLOWER if i == round_["flower"] else CUP for i in range(3))
    text = settle(db, lang, uid, "cups", round_["stake"], 20 if won else -10,
                  f"{'🎉' if won else '🙈'}  {cups}")
    await query.edit_message_text(text, reply_markup=after_game(lang, "cups"))
