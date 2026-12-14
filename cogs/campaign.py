import discord
from discord import app_commands
from discord.ext import commands
import json
import os
from services.permissions import is_gm

class CampaignCog(commands.GroupCog, group_name="campaign", description="Track campaign name, GM, and player status."):
    def __init__(self, bot):
        self.bot = bot
        self.campaign_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'campaigns')
        os.makedirs(self.campaign_dir, exist_ok=True)
        
    def get_guild_campaign(self, guild_id: int):
        """Loads a guild's active campaign from the database."""
        data = self.bot.db.get_campaign(guild_id)
        if data:
            players = data.setdefault("players", {})
            normalized = {}
            for old_key, player in players.items():
                user_id = str(player.get("user_id") or str(old_key).split("::", 1)[0])
                char_name = player.get("char_name") or "Unknown Character"
                player["user_id"] = user_id
                normalized[self._player_key(user_id, char_name)] = player
            if normalized != players:
                data["players"] = normalized
                self.save_guild_campaign(guild_id, data)
            return data
        return {
            "name": "Unnamed Campaign",
            "gm_id": None,
            "players": {}
        }
        
    def save_guild_campaign(self, guild_id: int, data: dict):
        """Saves a guild's campaign to the database."""
        self.bot.db.save_campaign(guild_id, data)

    @staticmethod
    def _player_key(user_id, char_name):
        return f"{user_id}::{str(char_name).casefold()}"

    def _add_campaign_character(self, data, user_id, player_name, char_data):
        hp_max = char_data.get("max_hp", char_data.get("hp", 1))
        key = self._player_key(user_id, char_data["name"])
        is_new = key not in data["players"]
        data["players"][key] = {
            "user_id": str(user_id),
            "char_name": char_data["name"],
            "player_name": player_name,
            "max_hp": hp_max,
            "current_hp": hp_max,
            "ac": char_data.get("ac", 10),
        }
        return is_new

    @staticmethod
    def _user_campaign_characters(data, user_id):
        return {
            key: player
            for key, player in data.get("players", {}).items()
            if str(player.get("user_id") or str(key).split("::", 1)[0]) == str(user_id)
        }

    async def _get_campaign_character(self, ctx_or_int):
        """Use the same active character resolution as /sheet and rolls."""
        sheet_cog = self.bot.get_cog("CharacterSheetCog")
        if sheet_cog and hasattr(sheet_cog, "get_active_character_data"):
            return await sheet_cog.get_active_character_data(ctx_or_int, allow_none=True)

        is_int = isinstance(ctx_or_int, discord.Interaction)
        user_id = ctx_or_int.user.id if is_int else ctx_or_int.author.id
        channel = ctx_or_int.channel
        channel_id = str(channel.id)
        category_id = str(getattr(channel, "category_id", None)) if getattr(channel, "category_id", None) else None
        return self.bot.db.get_active_character(user_id, channel_id, category_id)

    @app_commands.command(name="start", description="Start a new campaign and become the GM.")
    @app_commands.describe(name="Name of your campaign")
    async def start(self, interaction: discord.Interaction, name: str):
        guild_id = interaction.guild_id or interaction.user.id
        data = self.get_guild_campaign(guild_id)
        
        # Check if campaign already has a GM and if current user is allowed to overwrite
        if data.get("gm_id") and data["gm_id"] != interaction.user.id:
            if not interaction.user.guild_permissions.administrator and not interaction.user.guild_permissions.manage_guild:
                # Check channel role too
                if not is_gm(interaction):
                    await interaction.response.send_message("❌ A campaign is already active. Only the current GM or a Server Admin can restart it.", ephemeral=True)
                    return

        data["name"] = name
        data["gm_id"] = interaction.user.id
        # Optional: clear players on a new start, or let them carry over?
        # Let's keep players for ease of use across arcs, unless manually cleared.
        
        self.save_guild_campaign(guild_id, data)
        await interaction.response.send_message(f"🎉 **{interaction.user.display_name}** has started the campaign: **{name}** as the GM!\nPlayers can now type `/campaign join`!")

    @app_commands.command(name="join", description="Join the active campaign using your active character sheet.")
    async def join(self, interaction: discord.Interaction):
        guild_id = interaction.guild_id or interaction.user.id
        data = self.get_guild_campaign(guild_id)
        
        if not data.get("name") or data["name"] == "Unnamed Campaign":
            await interaction.response.send_message("❌ There is no active campaign running on this server. A GM must `/campaign start` one!", ephemeral=True)
            return

        char_data = await self._get_campaign_character(interaction)

        if not char_data:
            await interaction.response.send_message("❌ Import a character, then use `/bind` if you have more than one, before joining the campaign.", ephemeral=True)
            return

        self._add_campaign_character(
            data, interaction.user.id, interaction.user.display_name, char_data
        )
        
        self.save_guild_campaign(guild_id, data)
        await interaction.response.send_message(f"✅ **{char_data['name']}** ({interaction.user.display_name}) has joined the campaign **{data['name']}**! Bind another saved character and run `/campaign join` again to add it too.")

    @app_commands.command(name="leave", description="Remove one of your characters from the active campaign.")
    @app_commands.describe(character="Character name; leave blank to remove your bound character")
    async def leave(self, interaction: discord.Interaction, character: str = None):
        guild_id = interaction.guild_id or interaction.user.id
        data = self.get_guild_campaign(guild_id)
        
        owned = self._user_campaign_characters(data, interaction.user.id)
        if owned:
            char_name = character
            if not char_name and len(owned) == 1:
                char_name = next(iter(owned.values()))["char_name"]
            if not char_name:
                active = await self._get_campaign_character(interaction)
                char_name = active.get("name") if active else None
            key = next((key for key, player in owned.items() if player["char_name"].casefold() == str(char_name or "").casefold()), None)
            if not key:
                names = ", ".join(f"**{player['char_name']}**" for player in owned.values())
                await interaction.response.send_message(f"Choose which character should leave. Your campaign characters are: {names}. Bind one first or provide its name.", ephemeral=True)
                return
            char_name = data["players"][key]["char_name"]
            del data["players"][key]
            self.save_guild_campaign(guild_id, data)
            await interaction.response.send_message(f"👋 **{char_name}** has left the campaign.")
        else:
            await interaction.response.send_message("❌ You are not currently in the campaign.", ephemeral=True)

    @app_commands.command(name="info", description="View the current campaign and player list.")
    async def info(self, interaction: discord.Interaction):
        guild_id = interaction.guild_id or interaction.user.id
        data = self.get_guild_campaign(guild_id)
        
        if not data.get("name") or data["name"] == "Unnamed Campaign":
            await interaction.response.send_message("📝 No active campaign running.", ephemeral=True)
            return
            
        gm_user = self.bot.get_user(data["gm_id"])
        gm_name = gm_user.display_name if gm_user else "Unknown GM"
        
        embed = discord.Embed(title=f"🗺️ Campaign: {data['name']}", color=discord.Color.brand_green())
        embed.description = f"**GM:** {gm_name}\n\n**Characters:**"
        
        if not data["players"]:
            embed.description += "\n*No players have joined yet.*"
        else:
            for uid, p in data["players"].items():
                embed.description += f"\n• **{p['char_name']}** ({p['player_name']}) - HP: {p['current_hp']}/{p['max_hp']}"
                
        await interaction.response.send_message(embed=embed)

    @commands.group(name="campaign", invoke_without_command=True, help="Manage the campaign. Subcommands: start, join, leave, info.")
    async def campaign_text(self, ctx):
        await ctx.send("Use `!campaign start <name>`, `!campaign join`, `!campaign leave`, or `!campaign info`.")

    @campaign_text.command(name="start", help="Start a new campaign.")
    async def c_start(self, ctx, *, name: str):
        guild_id = ctx.guild.id if ctx.guild else ctx.author.id
        data = self.get_guild_campaign(guild_id)
        data["name"] = name
        data["gm_id"] = ctx.author.id
        self.save_guild_campaign(guild_id, data)
        await ctx.send(f"🎉 **{ctx.author.display_name}** has started the campaign: **{name}** as the GM!\nPlayers can now type `!campaign join`!")

    @campaign_text.command(name="join", help="Join the campaign with your active sheet.")
    async def c_join(self, ctx):
        guild_id = ctx.guild.id if ctx.guild else ctx.author.id
        data = self.get_guild_campaign(guild_id)
        
        if not data.get("name") or data["name"] == "Unnamed Campaign":
            await ctx.send("❌ There is no active campaign running on this server. A GM must `!campaign start` one!")
            return

        char_data = await self._get_campaign_character(ctx)

        if not char_data:
            await ctx.send("❌ Import a character, then use `!bind` if you have more than one, before joining the campaign.")
            return

        self._add_campaign_character(data, ctx.author.id, ctx.author.display_name, char_data)
        self.save_guild_campaign(guild_id, data)
        await ctx.send(f"✅ **{char_data['name']}** ({ctx.author.display_name}) has joined the campaign **{data['name']}**! Bind another saved character and run `!campaign join` again to add it too.")

    @campaign_text.command(name="leave", help="Leave the campaign.")
    async def c_leave(self, ctx, *, character: str = None):
        guild_id = ctx.guild.id if ctx.guild else ctx.author.id
        data = self.get_guild_campaign(guild_id)
        owned = self._user_campaign_characters(data, ctx.author.id)
        if owned:
            char_name = character
            if not char_name and len(owned) == 1:
                char_name = next(iter(owned.values()))["char_name"]
            if not char_name:
                active = await self._get_campaign_character(ctx)
                char_name = active.get("name") if active else None
            key = next((key for key, player in owned.items() if player["char_name"].casefold() == str(char_name or "").casefold()), None)
            if not key:
                names = ", ".join(player["char_name"] for player in owned.values())
                await ctx.send(f"Choose which character should leave: {names}. Bind one first or type `!campaign leave <name>`.")
                return
            char_name = data["players"][key]["char_name"]
            del data["players"][key]
            self.save_guild_campaign(guild_id, data)
            await ctx.send(f"👋 **{char_name}** has left the campaign.")
        else:
            await ctx.send("❌ You are not currently in the campaign.")

    @campaign_text.command(name="info", help="View campaign details.")
    async def c_info(self, ctx):
        guild_id = ctx.guild.id if ctx.guild else ctx.author.id
        data = self.get_guild_campaign(guild_id)
        if not data.get("name") or data["name"] == "Unnamed Campaign":
            await ctx.send("📝 No active campaign running.")
            return
            
        gm_user = self.bot.get_user(data["gm_id"])
        gm_name = gm_user.display_name if gm_user else "Unknown GM"
        embed = discord.Embed(title=f"🗺️ Campaign: {data['name']}", color=discord.Color.brand_green())
        embed.description = f"**GM:** {gm_name}\n\n**Characters:**"
        if not data["players"]:
             embed.description += "\n*No players have joined yet.*"
        else:
             for uid, p in data["players"].items():
                 embed.description += f"\n• **{p['char_name']}** ({p['player_name']}) - HP: {p['current_hp']}/{p['max_hp']}"
        await ctx.send(embed=embed)

async def setup(bot):
    await bot.add_cog(CampaignCog(bot))
