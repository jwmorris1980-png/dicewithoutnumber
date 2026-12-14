"""Token placement and compact map rendering for the Discord character panel."""
import json
import re
from functools import lru_cache
from pathlib import Path

import discord
from services.compact_map import compact_map
from services.permissions import is_gm


def position(tracker, panel, square=None, enemy=None, step=None):
    data = tracker.get_guild_tracker(panel.trial.guild_id, panel.trial.channel_id)
    tokens = data['combatants']
    own = next((t for t in tokens if t.get('panel_owner') == panel.user_id
                and t.get('panel_character') == panel.selected), None) if enemy is None else None
    if step is not None:
        if not own or own.get('x') is None or own.get('y') is None:
            raise ValueError('Open the map to place your token first.')
        x, y = own['x'] + step[0], own['y'] + step[1]
        if not (0 <= x < 10 and 0 <= y < 10):
            raise ValueError('That move is outside the grid.')
        square = f'{chr(65+x)}{y+1}'
    if square is None and own and own.get('x') is not None and own.get('y') is not None:
        return data
    occupied = {(t.get('x'), t.get('y')) for t in tokens if t is not own}
    if square is None:
        spot = next(((x, y) for y in range(10) for x in range(10) if (x, y) not in occupied), None)
        if spot is None:
            raise ValueError('The board is full.')
    else:
        match = re.fullmatch(r'([A-J])(10|[1-9])', square.strip().upper())
        if not match:
            raise ValueError('Enter a square from A1 to J10.')
        spot = ord(match[1]) - ord('A'), int(match[2]) - 1
        if spot in occupied:
            raise ValueError('That square already has a token.')
    if own is None:
        sheet = {} if enemy else panel.snapshot
        name = enemy or panel.selected
        existing = {t['name'].casefold() for t in tokens}
        label = name
        number = 1
        while label.casefold() in existing:
            number += 1
            label = f'{name} {number}'
        hp = sheet.get('hp', 1)
        own = dict(id=max((int(t['id']) for t in tokens), default=0)+1, name=label,
                   current_hp=hp, max_hp=hp, ac=sheet.get('ac', 10), conditions=[],
                   distance='', hidden=False, is_enemy=bool(enemy))
        if not enemy:
            own.update(panel_owner=panel.user_id, panel_character=panel.selected)
        tokens.append(own)
    own['x'], own['y'] = spot
    tracker.save_guild_tracker(panel.trial.guild_id, data, panel.trial.channel_id)
    return data


def board(panel):
    tracker = panel.trial.bot.get_cog('TrackerCog')
    data = tracker.get_guild_tracker(panel.trial.guild_id, panel.trial.channel_id)
    rendered = tracker.map_renderer.render_map(data['combatants'], theme_name=data.get('theme', 'default'),
        background_path=tracker._get_background_path(data), drawings=data.get('drawings') or [],
        grid_type=data.get('grid_type', 'square'))
    stream = compact_map(rendered, data['combatants'])
    embed = discord.Embed(colour=discord.Colour.blue())
    embed.set_image(url='attachment://board.png')
    return embed, discord.File(stream, filename='board.png')


class TokenPosition(discord.ui.Modal):
    def __init__(self, panel, enemy=False):
        super().__init__(title='Place enemy token' if enemy else 'Move character token')
        self.panel = panel
        self.enemy = enemy
        if enemy:
            self.name_field = discord.ui.TextInput(label='Enemy name', max_length=60)
            self.add_item(self.name_field)
        self.square = discord.ui.TextInput(label='Map square', placeholder='B3', max_length=3)
        self.add_item(self.square)

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        if self.enemy and not is_gm(interaction):
            await interaction.response.send_message('Only the GM can place enemy tokens.', ephemeral=True)
            return
        tracker = self.panel.trial.bot.get_cog('TrackerCog')
        try:
            enemy = self.name_field.value.strip() if self.enemy else None
            if self.enemy and not enemy:
                raise ValueError('Enter an enemy name.')
            position(tracker, self.panel, self.square.value, enemy)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await self.panel.show_board(interaction)

    async def on_error(self, interaction, error):
        from services.panel_diagnostics import report_failure
        await report_failure(self.panel.trial.bot, interaction, 'Token placement', error)

REACTION_STEPS = {'⬅': (-1, 0), '⬆': (0, -1), '⬇': (0, 1), '➡': (1, 0)}


async def seed_arrows(message):
    for arrow in REACTION_STEPS:
        try:
            await message.add_reaction(arrow + '️')
        except (discord.NotFound, discord.Forbidden):
            break


async def reaction_move(controller, payload):
    from cogs.ui.channel_roll_trial import KEY
    step = REACTION_STEPS.get(str(payload.emoji).replace('️', ''))
    if not step or payload.user_id == controller.bot.user.id:
        return
    async with controller.lock:
        view = controller.character_view
        if (not view or not view.map_open or view.user_id != payload.user_id
                or str(payload.message_id) != controller.bot.db.get_setting(controller.target, KEY)
                or controller.bot.db.get_setting(f'user:{payload.user_id}', 'feature:bot_interactions') == 'off'):
            return
        channel = controller.bot.get_channel(payload.channel_id)
        if not channel or channel.guild.id != payload.guild_id:
            return
        message = await channel.fetch_message(payload.message_id)
        try:
            position(controller.bot.get_cog('TrackerCog'), view, step=step)
        except ValueError as exc:
            embed, file = board(view)
            embed.set_footer(text=str(exc))
        else:
            embed, file = board(view)
        window = getattr(view, 'tile_window', None)
        if window:
            grid = SquareGrid(view, *window)
            await message.edit(content=grid.caption(), embed=None, attachments=[], view=grid)
        else:
            await message.edit(embed=embed, attachments=[file])
@lru_cache(maxsize=1)
def sunfall_tiles():
    path = Path(__file__).resolve().parents[2] / 'data' / 'encounter_art' / 'sunfall-emoji.json'
    return json.loads(path.read_text(encoding='utf8'))


class SquareGrid(discord.ui.View):
    """A movable window onto the encounter's 10 by 10 board."""
    def __init__(self, panel, left=None, top=None):
        super().__init__(timeout=900)
        self.panel = panel
        self.tracker = panel.trial.bot.get_cog('TrackerCog')
        data = self.tracker.get_guild_tracker(panel.trial.guild_id, panel.trial.channel_id)
        tokens = data['combatants']
        terrain = {'forest': '🌿', 'cave': '🪨', 'desert': '🏜️'}.get(data.get('theme'), '▫️')
        painted = data.get('theme', 'default') in {'desert', 'default'} and not data.get('background_url')
        tiles = sunfall_tiles() if painted else {}
        self.map_title = 'Sunfall Crossing' if painted else 'Encounter map'
        self.legend = []
        placed = {(t['x'], t['y']): t for t in tokens if t.get('x') is not None and t.get('y') is not None}
        own = next((xy for xy, t in placed.items() if t.get('panel_owner') == panel.user_id
                    and t.get('panel_character') == panel.selected), (0, 0))
        self.left = (5 if own[0] >= 5 else 0) if left is None else left
        self.top = min(6, own[1] // 4 * 4) if top is None else top
        for row in range(4):
            for column in range(5):
                x, y = self.left + column, self.top + row
                square = f'{chr(65+x)}{y+1}'
                token = placed.get((x, y))
                style = discord.ButtonStyle.secondary
                if token:
                    style = discord.ButtonStyle.danger if token.get('is_enemy') else discord.ButtonStyle.primary
                icon = terrain
                if token:
                    icon = '👹' if token.get('is_enemy') else '🛡️'
                    self.legend.append(f"{icon} {discord.utils.escape_markdown(token['name'])} · {square}")
                if square in tiles:
                    icon = discord.PartialEmoji(name=f'dwn_sunfall_v1_{square.lower()}', id=tiles[square])
                btn = discord.ui.Button(label=None if square in tiles else square, emoji=icon, style=style, row=row)
                async def click(interaction, square=square):
                    try:
                        position(self.tracker, self.panel, square=square)
                    except ValueError as exc:
                        await interaction.response.send_message(str(exc), ephemeral=True)
                        return
                    await self.display(interaction, self.left, self.top)
                btn.callback = click
                self.add_item(btn)
        for label, x, y in [('←', 0, self.top), ('→', 5, self.top),
                            ('↑', self.left, max(0, self.top-4) if self.top != 6 else 4),
                            ('↓', self.left, min(6, self.top+4))]:
            btn = discord.ui.Button(label=label, row=4, disabled=(x,y)==(self.left,self.top))
            async def pan(interaction, x=x, y=y):
                await self.display(interaction, x, y)
            btn.callback = pan
            self.add_item(btn)
        back = discord.ui.Button(label='Character', row=4)
        back.callback = self.back
        self.add_item(back)

    async def interaction_check(self, interaction):
        return await self.panel.interaction_check(interaction)

    async def display(self, interaction, left, top):
        await interaction.response.defer()
        view = SquareGrid(self.panel, left, top)
        await interaction.edit_original_response(content=view.caption(), embed=None, attachments=[], view=view)
        self.panel.tile_window = (view.left, view.top)
        self.panel.trial.character_view = self.panel

    def caption(self):
        from cogs.ui.channel_roll_trial import MARKER
        area = f'{chr(65+self.left)}{self.top+1}–{chr(69+self.left)}{self.top+4}'
        return MARKER + f'**{self.map_title} · {area}**  |  Select a tile to move **{discord.utils.escape_markdown(self.panel.selected)}**.\n' + '   '.join(self.legend)[:1200]

    async def back(self, interaction):
        self.panel.tile_window = None
        self.panel.trial.character_view = self.panel
        await interaction.response.edit_message(content=self.panel.content(), embed=None, attachments=[], view=self.panel)

    async def on_error(self, interaction, error, item):
        from services.panel_diagnostics import report_failure
        await report_failure(self.panel.trial.bot, interaction, 'Square selection', error)
