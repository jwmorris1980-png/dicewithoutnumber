"""Owner-review trial: registered only in Games Without Number."""
import discord
from discord import app_commands
from discord.ext import commands
from cogs.ui.action_panel import PanelView
from services.charwn_import import convert_charwn

TEST_GUILD = 1437247431560400928


class CharacterPanelTrialCog(commands.Cog):
    panel_command = "/characterpanel"
    def __init__(self, bot):
        self.bot = bot
        from cogs.ui.channel_roll_trial import ChannelRollTrial
        self.channel_trial = ChannelRollTrial(bot)
        from services.character_commands import CharacterCommands
        self.character_commands = CharacterCommands(self)

    @commands.Cog.listener()
    async def on_ready(self):
        await self.character_commands.restore()
        await self.channel_trial.ensure_panel(move=True)

    @commands.Cog.listener()
    async def on_message(self, message):
        await self.channel_trial.on_message(message)
        from cogs.ui.channel_roll_trial import CHANNEL_ID
        from services.charwn_share import share_id, fetch_share
        if message.channel.id != CHANNEL_ID or getattr(message.guild, 'id', None) != TEST_GUILD:
            return
        if message.author.bot or getattr(message, 'webhook_id', None):
            return
        url = str(message.content or '').strip().strip('<>')
        if self.bot.db.get_setting(f'user:{message.author.id}', 'feature:bot_interactions') == 'off':
            return
        features = self.bot.get_cog('FeaturesCog')
        if features and not features.is_enabled('sheets', message):
            return
        if not share_id(url):
            from urllib.parse import urlsplit
            parsed = urlsplit(url)
            if parsed.scheme == 'https' and parsed.netloc == 'characterswithoutnumber.app' and parsed.path.startswith('/character/'):
                await message.channel.send(
                    'That is the character editor link; it does not expose the character to DICE. '
                    'Copy the website Share link (contains /c/) and paste it here once. '
                    'I will save the character to your account, then /character-name will reopen it without pasting again.',
                    allowed_mentions=discord.AllowedMentions.none())
            return
        sheets = self.bot.get_cog('CharacterSheetCog')
        if not sheets:
            return
        try:
            char = await fetch_share(url)
            name, _ = sheets.save_character(message.author.id, char, source_url=url)
            self.bot.db.bind_character(message.author.id, message.channel.id, 'channel', name)
            self.channel_trial.select_character(message.author.id, name)
            try:
                shortcut = await self.character_commands.register(name)
                shortcut_hint = f"Use /{shortcut} to select this character. "
            except (ValueError, discord.HTTPException) as exc:
                shortcut_hint = 'Character saved; name shortcut unavailable. Use /characterpanel. '
            await message.channel.send(
                f"Imported **{discord.utils.escape_markdown(name)}** ({char['system']}). "
                f"HP {char['hp']} · AC {char['ac']} · {len(char['skills'])} skills · {len(char['weapons'])} weapons. "
                + shortcut_hint + "Use the buttons below. " + char['import_note'],
                allowed_mentions=discord.AllowedMentions.none())
        except ValueError as exc:
            await message.channel.send(str(exc), allowed_mentions=discord.AllowedMentions.none())

    def cog_unload(self):
        self.character_commands.unload()
        if self.channel_trial.bump_task:
            self.channel_trial.bump_task.cancel()
        self.channel_trial.stop()

    @app_commands.command(name="characterpanel", description="Try character action buttons; optionally import Characters Without Number JSON.")
    @app_commands.guilds(discord.Object(id=TEST_GUILD))
    @app_commands.describe(file="Characters Without Number: Export > Foundry VTT .json", character="Your imported character")
    async def characterpanel(self, interaction: discord.Interaction, character: str = None, file: discord.Attachment = None):
        if interaction.guild_id != TEST_GUILD:
            await interaction.response.send_message("This trial is available in Games Without Number only.", ephemeral=True)
            return
        if file:
            await interaction.response.defer(ephemeral=True)
            sheets = self.bot.get_cog("CharacterSheetCog")
            text, error = await sheets._read_attachment_text(file)
            if not error:
                import json
                try:
                    raw = json.loads(text)
                    if not isinstance(raw, dict):
                        raise ValueError("Expected a character object")
                    char = convert_charwn(raw)
                    character, _ = sheets.save_character(interaction.user.id, char)
                except (ValueError, TypeError, KeyError) as exc:
                    error = f"Could not import this character: {exc}"
            if error:
                await interaction.followup.send(error, ephemeral=True)
                return
        await self.send_panel(interaction, character)

    @characterpanel.autocomplete("character")
    async def character_autocomplete(self, interaction, current):
        return [app_commands.Choice(name=n[:100], value=n) for n in
                self.bot.db.get_user_characters(interaction.user.id)
                if current.casefold() in n.casefold() and len(n) <= 100][:25]

    async def send_panel(self, interaction, character=None):
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        names = self.bot.db.get_user_characters(interaction.user.id)
        if not names:
            from cogs.sheets import CharactersWithoutNumberView
            await send(
                "Build a character below, then Export > Foundry VTT .json and attach it to /characterpanel. "
                "Your action panel opens immediately after import.", view=CharactersWithoutNumberView(), ephemeral=True)
            return
        if character is not None and character not in names:
            await send("Choose one of your imported characters.", ephemeral=True)
            return
        if character is None:
            category = getattr(getattr(interaction, "channel", None), "category_id", None)
            active = self.bot.db.get_active_character(interaction.user.id, interaction.channel_id, category)
            character = active.get("name") if active else names[0] if len(names) == 1 else None
        if character:
            self.bot.db.bind_character(interaction.user.id, interaction.channel_id, "channel", character)
        view = PanelView(self, interaction.user.id, names, character)
        await send(view.content(), view=view, ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())



async def setup(bot):
    cog = CharacterPanelTrialCog(bot)
    bot.add_view(cog.channel_trial)
    await bot.add_cog(cog)
    # Upsert just this test command; never bulk overwrite global or guild commands.
    await bot.http.upsert_guild_command(bot.application_id, TEST_GUILD, cog.characterpanel.to_dict(bot.tree))
