"""Global character panels with explicitly opted-in server chat following."""
import asyncio
import json
import logging
import discord
from cogs.ui.channel_roll_trial import ChannelRollTrial, MovingCharacterView, CHANNEL_ID
from services.charwn_share import fetch_share as fetch_charwn_share, share_id as charwn_share_id
from services.heroic4e_share import fetch_share as fetch_heroic4e_share, share_id as heroic4e_share_id

log = logging.getLogger(__name__)


def shared_character_id(url):
    return charwn_share_id(url) or heroic4e_share_id(url)


async def fetch_share(url):
    if charwn_share_id(url):
        return await fetch_charwn_share(url)
    if heroic4e_share_id(url):
        return await fetch_heroic4e_share(url)
    raise ValueError('Use a public Characters Without Number or Heroic4e /c/ share link.')


async def sync_heroic(db, user_id, name, url):
    with db._get_connection() as conn:
        row = conn.execute('SELECT data FROM characters WHERE user_id=? AND character_name=? AND source_url=?',
                           (str(user_id), name, url)).fetchone()
    if not row:
        return ''
    old = json.loads(row[0])
    try:
        fresh = await fetch_heroic4e_share(url, known_revision=old.get('heroic_revision') if old.get('sheet_cards') else None)
    except (ValueError, asyncio.TimeoutError):
        log.warning('Automatic Heroic4e refresh unavailable for %s', name, exc_info=True)
        return 'Heroic4e is unavailable. Showing your last saved sheet.'
    if fresh:
        with db._get_connection() as conn:
            conn.execute('UPDATE characters SET data=? WHERE user_id=? AND character_name=? AND source_url=? AND data=?',
                         (json.dumps({**old, **fresh}), str(user_id), name, url, row[0]))
    return ''


class OpenCharacterPanel(discord.ui.View):
    """Posted after a pasted sheet is saved: opens that character's /panel buttons."""
    def __init__(self, bot, user_id, name):
        super().__init__(timeout=3600)
        self.bot, self.user_id, self.name = bot, user_id, name

    @discord.ui.button(label='Open panel', style=discord.ButtonStyle.primary)
    async def open_panel(self, interaction, button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message('Paste your own sheet link, or use /panel.', ephemeral=True)
            return
        panels = getattr(self.bot.get_cog('PlayToolsCog'), 'public_panels', None)
        if not panels:
            await interaction.response.send_message('Use /panel to open your character.', ephemeral=True)
            return
        await panels.open(interaction, character=self.name)


class ImportCharacter(discord.ui.Modal, title='Import character'):
    link = discord.ui.TextInput(label='Public CharWN or Heroic4e share link', max_length=300)

    def __init__(self, controller, user_id):
        super().__init__()
        self.controller, self.user_id = controller, user_id

    async def on_submit(self, interaction):
        if interaction.user.id != self.user_id or not await self.controller.allowed(interaction):
            return
        await PublicPanels(self.controller.bot).open(interaction, link=str(self.link))


class ConfirmDeletion(discord.ui.View):
    def __init__(self, manage):
        super().__init__(timeout=120)
        self.manage = manage

    @discord.ui.button(label='Confirm deletion', style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if not await self.manage.interaction_check(interaction):
            return
        owner = str(interaction.user.id)
        name = self.manage.selected
        db = self.manage.controller.bot.db
        with db._get_connection() as connection:
            args = (owner, name)
            deleted = connection.execute(
                'DELETE FROM characters WHERE user_id = ? AND character_name = ?', args).rowcount
            connection.execute('DELETE FROM character_bindings WHERE user_id = ? AND character_name = ?', args)
            connection.execute('DELETE FROM server_characters WHERE user_id = ? AND character_name = ?', args)
        self.stop()
        result = 'Deleted' if deleted else 'Already deleted'
        await interaction.response.edit_message(
            content=f'{result}: **{discord.utils.escape_markdown(name)}**. Open /panel to choose a character.',
            view=None, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label='Cancel')
    async def cancel(self, interaction, button):
        if await self.manage.interaction_check(interaction):
            self.stop()
            await interaction.response.edit_message(content='Deletion canceled.', view=None)


class PanelManage(discord.ui.View):
    def __init__(self, controller, user_id, selected=None):
        super().__init__(timeout=12 * 60 * 60)
        self.controller, self.user_id, self.selected = controller, user_id, selected
        for label, callback in [('Import character', self.import_character),
                                ('Refresh', self.refresh), ('Follow chat', self.follow), ('Delete character', self.delete)]:
            if selected is None and label not in ('Import character', 'Delete character'):
                continue
            if selected is None and label == 'Delete character' and not controller.bot.db.get_user_characters(user_id):
                continue
            button = discord.ui.Button(label=label)
            button.callback = callback
            self.add_item(button)

        sheet = controller.bot.db.get_character(user_id, selected) if selected else {}
        from services.panel_effects import active_effects, effect_scope
        if selected:
            effects = active_effects(controller.bot.db, controller.channel_id, user_id, selected)
            if effects:
                scope = effect_scope(controller.channel_id, user_id, selected)
                menu = discord.ui.Select(placeholder='End an active effect', options=[
                    discord.SelectOption(label=name[:100], value=str(i)) for i,name in enumerate(list(effects)[:25])])
                async def end_effect(interaction):
                    if await self.interaction_check(interaction):
                        name = list(effects)[int(menu.values[0])]
                        controller.bot.db.delete_setting(scope, name)
                        await interaction.response.edit_message(content='Effect ended.', view=PanelManage(controller,user_id,selected))
                menu.callback = end_effect
                self.add_item(menu)
        url = (sheet or {}).get('source_url')
        if url and shared_character_id(url):
            self.add_item(discord.ui.Button(label='Full character sheet', url=url))

    async def interaction_check(self, interaction):
        return interaction.user.id == self.user_id and await self.controller.allowed(interaction)

    async def delete(self, interaction):
        if await self.interaction_check(interaction):
            if self.selected is None:
                names = self.controller.bot.db.get_user_characters(self.user_id)
                await interaction.response.send_message('Choose your character to delete.',
                    view=CharacterButtons(self.controller, self.user_id, names, deleting=True), ephemeral=True)
                return
            await interaction.response.send_message(
                f'Delete your saved DICE character **{discord.utils.escape_markdown(self.selected)}**?',
                view=ConfirmDeletion(self), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def import_character(self, interaction):
        if await self.interaction_check(interaction):
            await interaction.response.send_modal(ImportCharacter(self.controller, self.user_id))

    async def refresh(self, interaction, panel=None):
        if await self.interaction_check(interaction):
            character = self.controller.bot.db.get_character(self.user_id, self.selected)
            source_url = character.get('source_url') if character else None
            if not shared_character_id(str(source_url or '')):
                await interaction.response.send_message(
                    'This character was not imported from a public CharWN or Heroic4e share link.',
                    ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            try:
                data = await fetch_share(source_url)
                sheets = self.controller.bot.get_cog('CharacterSheetCog')
                name, _ = sheets.save_character(self.user_id, data, source_url=source_url)
                self.controller.bot.db.bind_character(self.user_id, interaction.channel_id, 'channel', name)
                self.controller.select_character(self.user_id, name)
                view = MovingCharacterView(self.controller, self.user_id, name,
                    page=panel.page if panel else 0, section=panel.section if panel else 'combat')
                await interaction.edit_original_response(
                    content=view.content() if panel else f'**{discord.utils.escape_markdown(name)}** refreshed.\n{view.content()}',
                    view=view, allowed_mentions=discord.AllowedMentions.none())
                if panel:
                    self.controller.character_view = view
                    from services.panel_diagnostics import mirror
                    await mirror(self.controller.bot, interaction, view.content(), view)
            except ValueError as exc:
                await interaction.followup.send(str(exc), ephemeral=True)

    async def follow(self, interaction):
        if await self.interaction_check(interaction):
            cog = self.controller.bot.get_cog('PlayToolsCog')
            await cog.public_panels.open(interaction, character=self.selected, follow_chat=True)


class CharacterButtons(discord.ui.View):
    """Private, paginated character launcher; never exposes another user's sheets."""
    def __init__(self, controller, user_id, names, page=0, deleting=False):
        super().__init__(timeout=12 * 60 * 60)
        self.controller, self.user_id = controller, user_id
        self.names, self.page = names, page
        for index, name in enumerate(names[page*20:page*20+20]):
            button = discord.ui.Button(label=name[:80], row=index//5,
                                       style=discord.ButtonStyle.primary)
            async def choose(interaction, name=name):
                if not await self.interaction_check(interaction):
                    return
                if name not in controller.bot.db.get_user_characters(user_id):
                    await interaction.response.send_message('That character was removed. Use /panel again.', ephemeral=True)
                    return
                if deleting:
                    await PanelManage(controller, user_id, name).delete(interaction)
                    return
                saved = controller.bot.db.get_character(user_id, name)
                url = (saved or {}).get('source_url') or ''
                edit = interaction.response.edit_message
                notice = ''
                if heroic4e_share_id(url):
                    await interaction.response.defer()
                    edit = interaction.edit_original_response
                    notice = await sync_heroic(controller.bot.db, user_id, name, url)
                    if not controller.bot.db.get_character(user_id, name):
                        await edit(content='This character was removed.', view=None)
                        return
                controller.bot.db.bind_character(user_id, interaction.channel_id, 'channel', name)
                controller.bot.db.register_server_character(interaction.guild_id, user_id, name)
                controller.select_character(user_id, name)
                view = MovingCharacterView(controller, user_id, name)
                controller.character_view = view
                await edit(content=view.content() + ('\n' + notice if notice else ''), view=view,
                    allowed_mentions=discord.AllowedMentions.none())
                from services.panel_diagnostics import record
                record(controller.bot, interaction, f'Opened {name} · {view.section}', view.children)
                from services.panel_diagnostics import mirror
                await mirror(controller.bot, interaction, view.content(), view)
                self.stop()
            button.callback = choose
            self.add_item(button)
        for label, destination in [('Previous', page-1), ('Next', page+1)]:
            if destination >= 0 and destination*20 < len(names):
                button = discord.ui.Button(label=label, row=4)
                async def navigate(interaction, destination=destination):
                    if not await self.interaction_check(interaction):
                        return
                    await interaction.response.edit_message(view=CharacterButtons(controller, user_id, names, destination, deleting))
                    self.stop()
                button.callback = navigate
                self.add_item(button)
        if deleting:
            return
        manage = discord.ui.Button(label='Manage', row=4)
        async def open_manage(interaction):
            if await self.interaction_check(interaction):
                await interaction.response.send_message('**Manage characters**',
                    view=PanelManage(controller, user_id), ephemeral=True)
        manage.callback = open_manage
        self.add_item(manage)

    async def interaction_check(self, interaction):
        if not await self.controller.allowed(interaction):
            return False
        if interaction.user.id != self.user_id:
            await interaction.response.send_message('Use /panel to see your own characters.', ephemeral=True)
            return False
        return True


class PublicPanels:
    def __init__(self, bot):
        self.bot = bot
        self.following = {}

    def enabled(self, user_id):
        return self.bot.db.get_setting(f'user:{user_id}', 'feature:bot_interactions') != 'off'

    def controller(self, guild_id, channel_id, public=False):
        if public:
            if channel_id == CHANNEL_ID:
                trial = self.bot.get_cog('CharacterPanelTrialCog')
                if trial:
                    return trial.channel_trial
            if channel_id not in self.following:
                self.following[channel_id] = ChannelRollTrial(self.bot, guild_id, channel_id)
            return self.following[channel_id]
        result = ChannelRollTrial(self.bot, guild_id, channel_id)
        result.public = False
        return result

    async def open(self, interaction, character=None, link=None, follow_chat=False):
        if not self.enabled(interaction.user.id):
            await interaction.response.defer(ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        send = interaction.followup.send
        if link:
            try:
                data = await fetch_share(link.strip().strip('<>'))
                sheets = self.bot.get_cog('CharacterSheetCog')
                character, _ = sheets.save_character(interaction.user.id, data, source_url=link)
            except ValueError as exc:
                await send(str(exc), ephemeral=True)
                return
        names = self.bot.db.get_user_characters(interaction.user.id)
        if not names:
            await send('**Your characters**\nChoose Manage to import your first character.', ephemeral=True,
                view=CharacterButtons(self.controller(interaction.guild_id, interaction.channel_id), interaction.user.id, []))
            return
        if character and character not in names:
            await send('Choose one of your saved characters.', ephemeral=True)
            return
        if not character and not follow_chat:
            controller = self.controller(interaction.guild_id, interaction.channel_id)
            await send('**Your characters**\nClick a character to open its buttons.',
                view=CharacterButtons(controller, interaction.user.id, names), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        if not character:
            active = self.bot.db.get_active_character(interaction.user.id, interaction.channel_id,
                getattr(interaction.channel, 'category_id', None))
            candidate = active.get('name') if active else None
            character = candidate if candidate in names else names[0] if len(names)==1 else None
        if follow_chat:
            guild = self.bot.get_guild(interaction.guild_id) if interaction.guild_id else None
            channel = self.bot.get_channel(interaction.channel_id)
            if not guild or not guild.me or not channel:
                await send('Following chat requires DICE installed in this server. Use /panel without follow_chat for your personal panel.', ephemeral=True)
                return
            permissions = channel.permissions_for(guild.me)
            if not (permissions.view_channel and permissions.send_messages and permissions.read_message_history):
                await send('DICE needs View Channel, Send Messages, and Read Message History here. Your private /panel still works.', ephemeral=True)
                return
            if not character:
                await send('Choose character: on /panel before enabling follow_chat.', ephemeral=True)
                return
        if character and not link:
            saved = self.bot.db.get_character(interaction.user.id, character)
            url = (saved or {}).get('source_url') or ''
            if heroic4e_share_id(url):
                notice = await sync_heroic(self.bot.db, interaction.user.id, character, url)
                if notice:
                    await send(notice, ephemeral=True)
                if not self.bot.db.get_character(interaction.user.id, character):
                    await send('This character was removed.', ephemeral=True)
                    return
        if character:
            self.bot.db.bind_character(interaction.user.id, interaction.channel_id, 'channel', character)
            self.bot.db.register_server_character(interaction.guild_id, interaction.user.id, character)
        controller = self.controller(interaction.guild_id, interaction.channel_id, follow_chat)
        if follow_chat:
            controller.select_character(interaction.user.id, character)
            try:
                await controller.ensure_panel(move=True)
            except discord.HTTPException:
                await send('Discord could not post the panel here. Check channel permissions or use a private /panel.', ephemeral=True)
                return
            self.bot.db.set_setting(f'channel:{interaction.channel_id}', 'public_panel_enabled', 'on')
            if controller.character_view:
                from services.panel_diagnostics import mirror
                await mirror(self.bot, interaction, controller.character_view.content(), controller.character_view)
            await send(f'{character}’s panel is visible in this channel and will follow chat. Only you can roll with it.', ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
        else:
            view = MovingCharacterView(controller, interaction.user.id, character)
            await send(view.content(), view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

            from services.panel_diagnostics import mirror
            await mirror(self.bot, interaction, view.content(), view)

    async def restore(self):
        with self.bot.db._get_connection() as connection:
            targets = connection.execute("SELECT target_id FROM settings WHERE setting_key='public_panel_enabled' AND setting_value='on'").fetchall()
        for (target,) in targets:
            if not target.startswith('channel:'):
                continue
            channel = self.bot.get_channel(int(target.split(':')[1]))
            if not channel or not getattr(channel, 'guild', None) or channel.id == CHANNEL_ID:
                continue
            try:
                await self.controller(channel.guild.id, channel.id, True).ensure_panel(move=True)
            except (discord.HTTPException, RuntimeError) as exc:
                # One bad channel must not stop the others from being restored.
                log.warning('Cannot restore public character panel in channel %s: %s', channel.id, exc)

    async def on_message(self, message):
        if message.channel.id == CHANNEL_ID:
            return  # Existing owner trial handles this channel.
        controller = self.following.get(message.channel.id)
        if controller:
            await controller.on_message(message)
        if message.author.bot or getattr(message, 'webhook_id', None) or not self.enabled(message.author.id):
            return
        url = str(message.content or '').strip().strip('<>')
        if not shared_character_id(url):
            return
        features = self.bot.get_cog('FeaturesCog')
        if features and not features.is_enabled('sheets', message):
            return
        try:
            data = await fetch_share(url)
            name, _ = self.bot.get_cog('CharacterSheetCog').save_character(message.author.id, data, source_url=url)
            self.bot.db.bind_character(message.author.id, message.channel.id, 'channel', name)
            self.bot.db.register_server_character(getattr(message.guild, 'id', None), message.author.id, name)
            await message.channel.send(f'Saved **{discord.utils.escape_markdown(name)}**. Click below, or use /panel anytime.',
                view=OpenCharacterPanel(self.bot, message.author.id, name),
                allowed_mentions=discord.AllowedMentions.none())
        except ValueError as exc:
            await message.channel.send(str(exc), allowed_mentions=discord.AllowedMentions.none())

    def close(self):
        for controller in self.following.values():
            if controller.bump_task:
                controller.bump_task.cancel()
            if controller.character_view:
                controller.character_view.stop()
            controller.stop()
