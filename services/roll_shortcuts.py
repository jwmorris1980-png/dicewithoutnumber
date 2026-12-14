"""Personal shortcuts reuse the normal roller without calling AI per roll."""
import re
from services.usage_hooks import track_usage


def valid_shortcut(value):
    return isinstance(value, str) and (value == "" or re.fullmatch(r"[$%&+=~]{1,3}", value) is not None)


async def handle_roll_shortcut(bot, message):
    if message.author.bot or getattr(message, "webhook_id", None):
        return False
    prefix = bot.db.get_setting(f"user:{message.author.id}", "roll_shortcut", "")
    if not prefix or not valid_shortcut(prefix) or not message.content.startswith(prefix):
        return False
    expression = message.content[len(prefix):].strip()
    # Do not respond to currency, ordinary prose, or an empty shortcut.
    if not re.match(r"\d*d\d+", expression, re.I):
        return False
    cog = bot.get_cog("DiceCog")
    if cog is None:
        return False
    ctx = await bot.get_context(message)
    await track_usage(bot, message, 'roll shortcut')
    try:
        await cog._perform_roll(ctx, expression, None, 1)
    except Exception:
        await track_usage(bot, message, 'roll shortcut', 'failed')
        raise
    await track_usage(bot, message, 'roll shortcut', 'returned')
    return True
