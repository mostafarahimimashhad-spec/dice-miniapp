"""بازی‌ها با انیمیشن رسمی تلگرام؛ بدون فایل GIF یا MP4 محلی."""
import asyncio

from database import GameError
from i18n import t

from .common import after_game, check_stake, settle


# نام بازی: (ایموجی رسمی تلگرام، جدول درصد سود/زیان، مکث تا پایان انیمیشن)
GAMES = {
    "dice": ("🎲", {1: -10, 2: -5, 3: 0, 4: 5, 5: 7, 6: 10}, 3.5),
    "penalty": ("⚽", {1: -12, 2: -12, 3: 8, 4: 8, 5: 8}, 4),
    "basket": ("🏀", {1: -12, 2: -10, 3: -5, 4: 12, 5: 15}, 4.5),
    "darts": ("🎯", {1: -12, 2: -8, 3: -3, 4: 3, 5: 8, 6: 12}, 3),
}


async def play(db, context, message, uid: int, lang: str, game: str, stake: int):
    """اجرای بازی با انیمیشن داخلی تلگرام و ثبت نتیجه."""
    check_stake(db, uid, stake)

    emoji, table, pause = GAMES[game]

    # تلگرام انیمیشن را خودش در چت اجرا می‌کند؛ فایل جداگانه‌ای ارسال نمی‌شود.
    sent = await context.bot.send_dice(
        chat_id=message.chat.id,
        emoji=emoji,
    )
    value = sent.dice.value

    try:
        # نتیجه بلافاصله ثبت می‌شود تا با قطع ربات از بین نرود.
        result_text = settle(
            db,
            lang,
            uid,
            game,
            stake,
            table[value],
            f"{t(lang, 'g_n_' + game)}: <b>{value}</b>",
        )
    except GameError as exc:
        result_text = t(lang, exc.key)

    async def reveal():
        await asyncio.sleep(pause)
        await context.bot.send_message(
            chat_id=message.chat.id,
            text=result_text,
            reply_markup=after_game(lang, game),
        )

    context.application.create_task(reveal())
