"""Personal play shortcuts and explicitly submitted session highlights."""
import json
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

WELCOME = (
    "**Welcome to DICEwithoutNumber!** Here's how to play:\n"
    "**1. Roll dice:** `/roll 1d20+5` or `/roll 2d6+3`. Add `adv` or `dis` for advantage/disadvantage: "
    "`/roll 1d20+5 adv`. Press **Roll Again** to repeat.\n"
    "**2. Add your character:** paste your sheet link in the channel (D&D Beyond, CharWN or Heroic4e), "
    "or use `/import`. Then press **Open panel**, or type `/panel` anytime.\n"
    "**3. Play from the panel:** click attacks, skills, saves and spells to roll them. "
    "After a damage or healing roll, press **Apply…** and choose who it hits: "
    "attacks are checked against the NPC's AC, and save spells make the NPC roll its save.\n"
    "**GMs:** add enemies with `/tracker add`, add the party with `/tracker party`, and see everyone with `/tracker list`.\n"
    "Save favorite rolls with `/saveroll`, turn the rolling dice off (or small) with `/rollanimation`, "
    "type `/help` to see every command, and use `/ticket` if you need a person.\n"
    "**Prefer another dice bot?** `/dicebot off` makes DICE ignore you; `/dicebot on` brings it back."
)

JOIN_GUIDE = (
    "Welcome, {mention}! 🎲 Here's how to use DICE:\n"
    "**Roll dice:** type `/roll 1d20+5` or `/roll 2d6+3`. Add `adv` or `dis` for advantage/disadvantage "
    "(`/roll 1d20+5 adv`). Press **Roll Again** to repeat a roll.\n"
    "**Play your character:** paste your D&D Beyond, CharWN or Heroic4e sheet link here and press **Open panel**. "
    "Click attacks, skills, saves and spells on the panel to roll them. `/panel` brings it back anytime.\n"
    "**Need help?** `/help` shows every command, and `/ticket` reaches a person.\n"
    "**Don't like the rolling dice?** `/rollanimation` makes them small or turns them off.\n"
    "**Don't want to use DICE?** `/dicebot off` makes it ignore you (or type `dicebot off`). "
    "`/dicebot on` brings it back."
)


def panel_actions(character):
    actions = []
    for weapon in character.get("weapons", []):
        name = str(weapon.get("name", "Weapon"))
        if isinstance(weapon.get("to_hit"), int):
            actions.append((f"Attack: {name}", f"1d20{weapon['to_hit']:+d}"))
        if weapon.get("damage"):
            actions.append((f"Damage: {name}", str(weapon["damage"])))
    for name, value in character.get("skills", {}).items():
        try:
            actions.append((f"Skill: {name} (no attribute)", f"2d6{int(value):+d}"))
        except (ValueError, TypeError):
            continue
    for name, value in character.get("saves", {}).items():
        try:
            actions.append((f"Save: {name}", f"1d20 target {int(value)}"))
        except (ValueError, TypeError):
            continue
    return actions


class PanelView(discord.ui.View):
    def __init__(self, cog, user_id, names, selected=None, page=0):
        super().__init__(timeout=900)
        self.cog, self.user_id, self.names = cog, user_id, names
        self.selected, self.page = selected, page
        if selected is None:
            chunk = names[page * 25:(page + 1) * 25]
            menu = discord.ui.Select(placeholder="Choose your character", options=[
                discord.SelectOption(label=name[:100], value=str(page * 25 + i)) for i, name in enumerate(chunk)
            ])
            menu.callback = self.choose_character
        else:
            char = cog.bot.db.get_character(user_id, selected)
            actions = panel_actions(char or {})
            self.actions = actions
            chunk = actions[page * 25:(page + 1) * 25]
            menu = discord.ui.Select(placeholder="Choose an action", options=[
                discord.SelectOption(label=label[:100], value=str(page * 25 + i), description=expr[:100])
                for i, (label, expr) in enumerate(chunk)
            ]) if chunk else None
            if menu:
                menu.callback = self.roll_action
        if menu:
            self.add_item(menu)
        count = len(names) if selected is None else len(actions)
        if page:
            back = discord.ui.Button(label="Previous")
            back.callback = self.previous
            self.add_item(back)
        if (page + 1) * 25 < count:
            forward = discord.ui.Button(label="Next")
            forward.callback = self.next_page
            self.add_item(forward)

    async def interaction_check(self, interaction):
        if interaction.user.id == self.user_id:
            return True
        await interaction.response.send_message("Open your own panel with /panel.", ephemeral=True)
        return False

    async def previous(self, interaction):
        await interaction.response.edit_message(view=PanelView(self.cog, self.user_id, self.names, self.selected, self.page - 1))

    async def next_page(self, interaction):
        await interaction.response.edit_message(view=PanelView(self.cog, self.user_id, self.names, self.selected, self.page + 1))

    async def choose_character(self, interaction):
        name = self.names[int(interaction.data["values"][0])]
        await interaction.response.edit_message(
            content=f"**{discord.utils.escape_markdown(name)}** — choose an action. Skills omit attribute modifiers; use /skill to add one. Missing sheet values are not guessed. Results appear in this channel. Open /panel to change character.",
            view=PanelView(self.cog, self.user_id, self.names, name), allowed_mentions=discord.AllowedMentions.none())

    async def roll_action(self, interaction):
        char = self.cog.bot.db.get_character(self.user_id, self.selected)
        actions = panel_actions(char or {})
        index = int(interaction.data["values"][0])
        if index >= len(actions) or actions != self.actions:
            await interaction.response.send_message("The sheet changed. Please reopen /panel.", ephemeral=True)
            return
        label, expression = actions[index]
        await interaction.response.defer(thinking=True)
        await self.cog.bot.get_cog("DiceCog")._perform_roll(interaction, expression, f"{self.selected}: {label}", 1)


class PlayToolsCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        from services.public_panels import PublicPanels
        self.public_panels = PublicPanels(bot)

    @commands.Cog.listener()
    async def on_ready(self):
        await self.public_panels.restore()

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        from services.panel_diagnostics import check_expired_control
        await check_expired_control(self.bot, interaction)

    @commands.Cog.listener('on_raw_reaction_add')
    async def map_arrow_added(self, payload):
        await self.move_by_reaction(payload)

    @commands.Cog.listener('on_raw_reaction_remove')
    async def map_arrow_removed(self, payload):
        await self.move_by_reaction(payload)

    async def move_by_reaction(self, payload):
        from cogs.ui.channel_roll_trial import CHANNEL_ID
        from cogs.ui.panel_board import REACTION_STEPS, reaction_move
        if not payload.guild_id or str(payload.emoji).replace('️', '') not in REACTION_STEPS:
            return
        controller = self.public_panels.following.get(payload.channel_id)
        if payload.channel_id == CHANNEL_ID:
            trial = self.bot.get_cog('CharacterPanelTrialCog')
            controller = trial.channel_trial if trial else None
        if controller:
            await reaction_move(controller, payload)

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.type == discord.MessageType.new_member and message.guild:
            await self.greet_member(message)
            return
        await self.public_panels.on_message(message)

    async def greet_member(self, message):
        """Reply to Discord's own "X joined the server" message with how to use the bot, once per person per
        server. (This needs no Server Members intent: the join message is an ordinary channel message.)"""
        if self.bot.db.get_setting(f"guild:{message.guild.id}", "join_guide", "on") == "off":
            return
        if self.bot.db.get_setting(f"user:{message.author.id}", "feature:bot_interactions") == "off":
            return  # they turned DICE off for themselves (/dicebot off)
        key = f"user:{message.author.id}"
        seen = f"join_guide_{message.guild.id}"
        if self.bot.db.get_setting(key, seen, "no") == "yes":
            return
        self.bot.db.set_setting(key, seen, "yes")
        try:
            await message.reply(JOIN_GUIDE.format(mention=message.author.mention), mention_author=False,
                                allowed_mentions=discord.AllowedMentions(users=[message.author]))
        except discord.HTTPException:
            self.bot.db.set_setting(key, seen, "no")

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        """When the bot is added to a server, post the how-to where people will see it."""
        me = guild.me
        channels = [guild.system_channel] + sorted(guild.text_channels, key=lambda c: c.position)
        for channel in channels:
            if channel and channel.permissions_for(me).send_messages:
                try:
                    await channel.send(WELCOME, allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    continue
                return

    @commands.Cog.listener()
    async def on_command_completion(self, ctx):
        """Text commands (!roll ...) get the same one-time private-ish guide as slash commands, sent by DM."""
        key = f"user:{ctx.author.id}"
        if self.bot.db.get_setting(key, "quick_start_seen", "no") == "yes":
            return
        self.bot.db.set_setting(key, "quick_start_seen", "yes")
        try:
            await ctx.author.send(WELCOME)
        except discord.Forbidden:
            pass  # DMs closed: don't keep trying on every command
        except discord.HTTPException:
            self.bot.db.set_setting(key, "quick_start_seen", "no")

    def cog_unload(self):
        self.public_panels.close()

    @app_commands.command(name="panel", description="Choose your character and roll attacks, damage, skills or saves.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def panel(self, interaction: discord.Interaction):
        await self.public_panels.open(interaction)

    async def character_autocomplete(self, interaction, current):
        return [app_commands.Choice(name=name[:100], value=name) for name in self.bot.db.get_user_characters(interaction.user.id)
                if current.casefold() in name.casefold() and len(name)<=100][:25]

    @app_commands.command(name="rollflavor", description="Turn short playful comments on your dice rolls on or off.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def rollflavor(self, interaction: discord.Interaction, enabled: bool):
        self.bot.db.set_setting(f"user:{interaction.user.id}", "roll_flavor", "on" if enabled else "off")
        await interaction.response.send_message(f"Roll flavor {'enabled' if enabled else 'disabled'} for you.", ephemeral=True)

    @app_commands.command(name="rollanimation", description="Choose how your rolls look: 3D rolling dice, a small die, or text only.")
    @app_commands.describe(style="3D dice (default), a small die in the corner, or no animation")
    @app_commands.choices(style=[
        app_commands.Choice(name="3D rolling dice", value="on"),
        app_commands.Choice(name="Small die", value="small"),
        app_commands.Choice(name="Off (text only)", value="off"),
    ])
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def rollanimation(self, interaction: discord.Interaction, style: app_commands.Choice[str]):
        # Read by cogs/dice.py for every roll this user makes, in any server.
        self.bot.db.set_setting(f"user:{interaction.user.id}", "roll_animation", style.value)
        text = {"on": "Your rolls will show 3D rolling dice.",
                "small": "Your rolls will show a small rolling die.",
                "off": "Dice animation is off for you; rolls show text only."}[style.value]
        await interaction.response.send_message(text + " Change it any time with /rollanimation.", ephemeral=True)

    @staticmethod
    def recap_scope(interaction):
        # Channel scope prevents a recap exposing another channel's highlights.
        return f"recap:{interaction.guild_id or 'private'}:{interaction.channel_id}:{interaction.user.id if not interaction.guild_id else 'shared'}"

    @app_commands.command(name="highlight", description="Add your approved session highlight to this channel's recap.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def highlight(self, interaction: discord.Interaction, text: app_commands.Range[str, 1, 300]):
        key = self.recap_scope(interaction)
        notes = json.loads(self.bot.db.get_setting(key, "highlights", "[]"))
        notes.append({"user": str(interaction.user.id), "text": text, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")})
        self.bot.db.set_setting(key, "highlights", json.dumps(notes[-20:]))
        await interaction.response.send_message("Added to this channel's recap (latest 20 highlights). Use /recap to read it or /unhighlight to remove your latest entry.", ephemeral=True)

    @app_commands.command(name="recap", description="Read this channel's player-submitted highlights, latest five by default.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def recap(self, interaction: discord.Interaction, page: app_commands.Range[int, 1, 4] = 1):
        notes = json.loads(self.bot.db.get_setting(self.recap_scope(interaction), "highlights", "[]"))
        notes = list(reversed(notes))[(page-1)*5:page*5]
        content = "**Session highlights (newest first)**\n" + "\n".join(f"• {n['date']}: {discord.utils.escape_markdown(n['text'])[:340]}" for n in notes)
        await interaction.response.send_message(content if notes else "No highlights here yet. Add one with /highlight.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="unhighlight", description="Remove your most recent highlight from this channel's recap.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def unhighlight(self, interaction: discord.Interaction):
        key = self.recap_scope(interaction)
        notes = json.loads(self.bot.db.get_setting(key, "highlights", "[]"))
        for i in range(len(notes)-1, -1, -1):
            if notes[i]["user"] == str(interaction.user.id):
                notes.pop(i)
                self.bot.db.set_setting(key, "highlights", json.dumps(notes))
                await interaction.response.send_message("Your latest highlight was removed.", ephemeral=True)
                return
        await interaction.response.send_message("You have no highlights here.", ephemeral=True)

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction, command):
        key = f"user:{interaction.user.id}"
        if self.bot.db.get_setting(key, "quick_start_seen", "no") == "yes":
            return
        # Mark before awaiting to avoid duplicate welcomes from concurrent commands.
        self.bot.db.set_setting(key, "quick_start_seen", "yes")
        try:
            await interaction.followup.send(WELCOME, ephemeral=True)
        except discord.HTTPException:
            self.bot.db.set_setting(key, "quick_start_seen", "no")
