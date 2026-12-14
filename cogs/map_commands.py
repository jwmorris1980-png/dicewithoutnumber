import discord
from discord import app_commands
from discord.ext import commands

class MapCommands(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="map", description="Get the link to the tactical map for this server.")
    async def map_slash(self, interaction: discord.Interaction):
        if interaction.guild_id and interaction.channel_id:
            tracker = self.bot.db.get_tracker(interaction.guild_id, str(interaction.channel_id)) or {}
            session = tracker.get("quick_map_editor") or {}
            image = session.get("image_url") or "/assets/map_forest_new.png"
            self.bot.web_service.queue_map_editor(interaction.guild_id, interaction.channel_id, image)
            active = self.bot.db.get_active_character(interaction.user.id, interaction.channel_id,
                getattr(interaction.channel, "category_id", None)) or {}
            name = active.get("name")
            if name:
                sheet = self.bot.db.get_character(interaction.user.id, name) or {}
                weapons = [{"name": w["name"], "bonus": w["to_hit"], "damage": w.get("damage", "")}
                           for w in sheet.get("weapons", []) if isinstance(w, dict)
                           and isinstance(w.get("name"), str) and isinstance(w.get("to_hit"), int)]
                data = self.bot.db.get_tracker(interaction.guild_id, str(interaction.channel_id))
                data["quick_map_editor"].setdefault("characters", {})[f"{interaction.user.id}:{name}"] = {
                    "name": name, "weapons": weapons}
                self.bot.db.save_tracker(interaction.guild_id, data, str(interaction.channel_id))
        await interaction.response.launch_activity()

    @commands.command(name="map", help="Get the link to the tactical map for this server.")
    async def map_prefix(self, ctx):
        """Prefix command to get the map link."""
        if not ctx.guild:
            await ctx.send("This command can only be used in a server.")
            return
            
        base_url = "https://dicewithoutnumber.duckdns.org/map"
        full_url = f"{base_url}?guild_id={ctx.guild.id}"
        
        embed = discord.Embed(
            title="🗺️ Tactical Map Link",
            description=f"Click the button below to open the tactical grid for **{ctx.guild.name}**.",
            color=discord.Color.blue()
        )
        
        view = discord.ui.View()
        button = discord.ui.Button(label="Open Map", url=full_url, style=discord.ButtonStyle.link)
        view.add_item(button)
        
        await ctx.send(embed=embed, view=view)

async def setup(bot):
    await bot.add_cog(MapCommands(bot))
