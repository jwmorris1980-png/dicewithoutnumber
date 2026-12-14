"""Temporary, bounded server-panel diagnostics visible through owner-only /admin."""
import json
import logging
import traceback
from collections import deque
from datetime import datetime, timezone

events = deque(maxlen=40)
SETTING = 'panel_diagnostics'
watchers = {}


async def mirror(bot, interaction, content, source):
    key = (interaction.guild_id, interaction.channel_id)
    owner = watchers.get(key)
    if not owner or owner.user.id == interaction.user.id:
        return
    if owner.is_expired() or bot.db.get_setting('application', SETTING) == 'off':
        watchers.pop(key, None)
        return
    import discord
    from types import SimpleNamespace
    rows = [discord.components._component_factory(row) for row in source.to_components()]
    preview = discord.ui.View.from_message(SimpleNamespace(components=rows))
    for item in preview.children:
        item.disabled = True
    try:
        await owner.edit_original_response(content=f'Private mirror · <@{interaction.user.id}>\n{content}'[:2000],
            view=preview, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        watchers.pop(key, None)


def record(bot, interaction, action, controls):
    if not interaction.guild_id or bot.db.get_setting('application', SETTING) == 'off':
        return
    labels = [str(getattr(item, 'label', None) or getattr(item, 'placeholder', None) or 'menu')[:80]
              + (' (disabled)' if getattr(item, 'disabled', False) else '') for item in controls]
    events.append(f"<t:{int(datetime.now(timezone.utc).timestamp())}:T> · <@{interaction.user.id}> · <#{interaction.channel_id}>\n"
                  + f"{action}\n" + ' · '.join(labels))

FAILURES = 'recent_button_failures'


def failures(bot, guild_id):
    return json.loads(bot.db.get_setting(f'guild:{guild_id}', FAILURES, '[]'))


async def report_failure(bot, interaction, action, error=None, *, deferred_map=False):
    import discord
    ref = str(interaction.id)
    reason = 'Expired control'
    if error is not None:
        frames = traceback.extract_tb(error.__traceback__)
        reason = type(error).__name__
        if frames:
            reason += f' in {frames[-1].name}:{frames[-1].lineno}'
        logging.getLogger(__name__).error('Button failure %s (%s)', ref, action, exc_info=error)
    entry = f'<t:{int(interaction.created_at.timestamp())}:T> · <#{interaction.channel_id}> · {action} · {reason} · ID {ref}'
    try:
        history = failures(bot, interaction.guild_id)
        bot.db.set_setting(f'guild:{interaction.guild_id}', FAILURES, json.dumps((history + [entry])[-20:]))
    except Exception:
        logging.getLogger(__name__).exception('Cannot save button failure %s', ref)
    text = (f'This {action} control has expired.' if error is None else f'{action} failed.') + f' Open /panel for fresh controls. Error ID {ref}.'
    try:
        if deferred_map:
            await interaction.edit_original_response(content=text, attachments=[], embed=None, view=None)
        elif interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException:
        logging.getLogger(__name__).exception('Cannot deliver button failure %s', ref)


async def check_expired_control(bot, interaction):
    import discord
    if interaction.type != discord.InteractionType.component or not interaction.message:
        return
    msg = interaction.message
    if msg.author.id != bot.user.id:
        return
    panel = 'Character sheet' in (msg.content or '')[:45]
    tactical = any('tactical map' in (embed.title or '').lower() for embed in msg.embeds)
    if not (panel or tactical):
        return
    # discord.py silently discards a component without a registered callback.
    data = interaction.data
    key = (data['component_type'], data['custom_id'])
    registry = bot._connection._view_store._views
    if any(key in registry.get(scope, {}) for scope in (msg.id, None)):
        return
    if not interaction.response.is_done():
        await report_failure(bot, interaction, 'Map' if tactical else 'character panel')
