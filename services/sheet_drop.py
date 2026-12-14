"""Automatic character handoff: a standalone sheet link or file loads the character in any server."""
import re

from services.dnd_beyond import beyond_url


async def handle_sheet_drop(bot, message):
    if getattr(message, 'guild', None) is None:
        return False
    if getattr(message.author, 'bot', False) or getattr(message, 'webhook_id', None):
        return False
    features = bot.get_cog('FeaturesCog')
    if features and not features.is_enabled('sheets', message):
        return False
    content = str(message.content or '').strip()
    url = content.strip('<>')
    is_sheet = re.fullmatch(r'https://docs\.google\.com/spreadsheets/d/[A-Za-z0-9_-]+(?:[/?#][^\s<>]*)?', url)
    is_sheet = is_sheet or beyond_url(url)
    attachments = [a for a in message.attachments if (a.filename or '').lower().endswith(('.json', '.csv', '.txt'))]
    # Only a standalone sheet link or a bare attachment is a load request.
    if not is_sheet and (content or len(attachments) != 1):
        return False
    sheets = bot.get_cog('CharacterSheetCog')
    if not sheets:
        return False
    char, error, source = await sheets._load_sheet_source(url=url if is_sheet else None,
                                                        attachment=None if is_sheet else attachments[0])
    if error:
        await sheets._send_target(message, sheets._sheet_import_error(error))
        return True
    await sheets._save_imported_character(message, char, source_url=source, source_name='character sheet', show_panel=False)
    return True
