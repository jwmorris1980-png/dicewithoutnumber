"""Optional best-effort hooks; analytics must never stop a command."""
import logging


async def track_usage(bot, target, feature, outcome=None):
    try:
        getter = getattr(bot, 'get_cog', None)
        cog = getter('UsageCog') if getter else None
        if cog is not None and hasattr(cog, 'record'):
            await cog.record(target, feature, outcome)
    except Exception:
        logging.getLogger(__name__).warning('Usage collection unavailable; command continues.')
