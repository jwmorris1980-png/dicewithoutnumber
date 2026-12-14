import random
from typing import Optional

import discord
from discord.ext import commands

MAP_W, MAP_H = 10, 8
VIEW_W, VIEW_H = 5, 4
TIMEOUT = 3 * 60 * 60

TERRAIN = {"plains": "🌾", "forest": "🌲", "hills": "⛰️", "water": "🌊", "ruins": "🏚️", "town": "🏘️"}
WEIGHTS = [("plains", 40), ("forest", 25), ("hills", 15), ("water", 12), ("ruins", 5), ("town", 3)]


def make_terrain(seed: int):
    rng = random.Random(seed)
    names = [n for n, _ in WEIGHTS]
    weights = [w for _, w in WEIGHTS]
    return [[rng.choices(names, weights)[0] for _ in range(MAP_W)] for _ in range(MAP_H)]


def coord(x: int, y: int) -> str:
    return f"{chr(65 + x)}{y + 1}"


def initials(name: str) -> str:
    parts = [p for p in name.replace("_", " ").split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return (name[:2] or "??").upper()


class GridMapView(discord.ui.View):
    def __init__(self, seed: int):
        super().__init__(timeout=TIMEOUT)
        self.seed = seed
        self.terrain = make_terrain(seed)
        self.tokens = {}  # user_id -> (x, y, initials, name)
        self.ox, self.oy = 0, 0
        self.message: Optional[discord.Message] = None
        self.rebuild()

    # ---- state helpers ----
    def occupant(self, x, y):
        for uid, (tx, ty, ini, name) in self.tokens.items():
            if (tx, ty) == (x, y):
                return uid, ini
        return None, None

    def try_move(self, user, x, y):
        if not (0 <= x < MAP_W and 0 <= y < MAP_H):
            return "That tile is off the map."
        if self.terrain[y][x] == "water":
            return "🌊 Water blocks movement."
        uid, _ = self.occupant(x, y)
        if uid is not None and uid != user.id:
            return "Someone is already on that tile."
        name = getattr(user, "display_name", None) or user.name
        self.tokens[user.id] = (x, y, initials(name), name)
        return None

    def content(self):
        x2, y2 = self.ox + VIEW_W - 1, self.oy + VIEW_H - 1
        lines = [f"**Grid Map** (seed {self.seed}) · view {coord(self.ox, self.oy)}–{coord(x2, y2)} of A1–{coord(MAP_W - 1, MAP_H - 1)}",
                 "🌾 plains · 🌲 forest · ⛰️ hills · 🌊 water (blocked) · 🏚️ ruins · 🏘️ town"]
        if self.tokens:
            lines.append("**Players:**")
            for tx, ty, ini, name in self.tokens.values():
                lines.append(f"`{ini}` {name} — {coord(tx, ty)}")
        else:
            lines.append("_Click a tile to place your token._")
        return "\n".join(lines)

    # ---- UI ----
    def rebuild(self):
        self.clear_items()
        for row in range(VIEW_H):
            for col in range(VIEW_W):
                x, y = self.ox + col, self.oy + row
                uid, ini = self.occupant(x, y)
                emoji = TERRAIN[self.terrain[y][x]]
                if uid is not None:
                    btn = discord.ui.Button(label=ini, emoji=emoji, style=discord.ButtonStyle.success, row=row)
                else:
                    btn = discord.ui.Button(emoji=emoji, style=discord.ButtonStyle.secondary, row=row)
                btn.callback = self._tile_cb(x, y)
                self.add_item(btn)
        for emoji, dx, dy in (("⬅️", -1, 0), ("⬆️", 0, -1), ("⬇️", 0, 1), ("➡️", 1, 0)):
            btn = discord.ui.Button(emoji=emoji, style=discord.ButtonStyle.primary, row=4)
            btn.callback = self._scroll_cb(dx, dy)
            self.add_item(btn)
        btn = discord.ui.Button(emoji="🎯", style=discord.ButtonStyle.primary, row=4)
        btn.callback = self._center_cb
        self.add_item(btn)

    async def refresh(self, interaction):
        self.rebuild()
        await interaction.response.edit_message(content=self.content(), view=self)

    def _tile_cb(self, x, y):
        async def cb(interaction: discord.Interaction):
            err = self.try_move(interaction.user, x, y)
            if err:
                await interaction.response.send_message(err, ephemeral=True)
                return
            await self.refresh(interaction)
        return cb

    def _scroll_cb(self, dx, dy):
        async def cb(interaction: discord.Interaction):
            self.ox = max(0, min(MAP_W - VIEW_W, self.ox + dx))
            self.oy = max(0, min(MAP_H - VIEW_H, self.oy + dy))
            await self.refresh(interaction)
        return cb

    async def _center_cb(self, interaction: discord.Interaction):
        tok = self.tokens.get(interaction.user.id)
        if not tok:
            await interaction.response.send_message("You don't have a token yet — click a tile first.", ephemeral=True)
            return
        x, y = tok[0], tok[1]
        self.ox = max(0, min(MAP_W - VIEW_W, x - VIEW_W // 2))
        self.oy = max(0, min(MAP_H - VIEW_H, y - VIEW_H // 2))
        await self.refresh(interaction)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(content=self.content() + "\n_Map expired — run `/gridmap` again._", view=None)
            except discord.HTTPException:
                pass


class GridMap(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="gridmap", description="Post a clickable 10x8 terrain map players can move tokens on.")
    async def gridmap(self, ctx: commands.Context, seed: Optional[int] = None):
        if seed is None:
            seed = random.randint(1, 99999)
        view = GridMapView(seed)
        view.message = await ctx.send(view.content(), view=view)


async def setup(bot):
    await bot.add_cog(GridMap(bot))
