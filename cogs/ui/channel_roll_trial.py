"""Shared click-to-roll launcher, restricted to the owner's trial channel."""
import asyncio
import logging
import re

import discord
from services.panel_effects import EffectTargets, active_effects, ally_effect, effect_scope
from cogs.ui.action_panel import panel_actions, PanelView
import json
from types import SimpleNamespace

GUILD_ID = 1437247431560400928
CHANNEL_ID = 1478175946317103355
CONTENT = "**Quick rolls â€” trial**\nClick below to use your own character or saved rolls. No command needed."
TARGET = f"channel:{CHANNEL_ID}"
KEY = "quick_roll_trial_message"
CHARACTER_KEY = 'quick_roll_trial_character'
HIDDEN_KEY = 'character_panel_hidden'
MARKER = '**Character sheet**\n'
LEGACY_MARKER = '**Character buttons â€” trial**\n'
CHARACTER_LIST_MARKER = '**Your characters**'
log = logging.getLogger(__name__)
WWN_SKILLS = 'administer connect convince craft exert heal know lead magic notice perform pray punch ride sail shoot sneak stab survive trade work'.split()


class ImplementPowers(discord.ui.View):
    def __init__(self, panel, choices, page=0):
        super().__init__(timeout=180)
        for index, name in choices[page*20:page*20+20]:
            button = discord.ui.Button(label=name[:80])
            async def use(interaction, index=index):
                await panel.execute(interaction, index)
            button.callback = use
            self.add_item(button)
        for label, destination in [('Previous', page-1), ('Next', page+1)]:
            if 0 <= destination*20 < len(choices):
                button = discord.ui.Button(label=label, row=4)
                async def navigate(interaction, destination=destination):
                    if await panel.interaction_check(interaction):
                        await interaction.response.edit_message(view=ImplementPowers(panel, choices, destination))
                button.callback = navigate
                self.add_item(button)


class SheetAttackRoll(discord.ui.Modal, title='Use 4e weapon or power'):
    bonus = discord.ui.TextInput(label='Attack bonus (blank for effect only)', required=False, max_length=4)

    def __init__(self, panel, label):
        super().__init__()
        self.panel, self.label = panel, label

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        title = f'{self.panel.selected} uses {self.label}'
        value = str(self.bonus).strip()
        if not value:
            await interaction.response.send_message(title, allowed_mentions=discord.AllowedMentions.none())
            return
        try:
            modifier = int(value)
        except ValueError:
            await interaction.response.send_message('Enter a signed whole number from the sheet.', ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        await self.panel.trial.bot.get_cog('DiceCog')._perform_roll(interaction, f'1d20{modifier:+d}', title, 1)


class MovingCharacterView(PanelView):
    def __init__(self, trial, user_id, selected, page=0, attribute=None, section='combat', map_open=False):
        self.trial = trial
        self.section = section
        self.map_open = map_open
        if attribute is None and selected:
            remembered = trial.bot.db.get_setting(f'user:{user_id}', f'panel_attribute:{selected}', 'none')
            char = trial.bot.db.get_character(user_id, selected) or {}
            attribute = remembered if remembered in char.get('attributes', {}) else None
        super().__init__(SimpleNamespace(bot=trial.bot, combine_weapon_damage=True, panel_command='/' + (selected or 'characterpanel').lower().replace(' ', '-')),
            user_id, trial.bot.db.get_user_characters(user_id), selected, page, attribute)
        self.timeout = None if getattr(trial, 'public', True) else 12 * 60 * 60
        if selected:
            self.clear_items()
            char = self.snapshot or {}
            heroic = char.get('source') == 'heroic4e'
            self.bear_key = 'heroic4e:5SwaJnFiEc3skYpcgErw:bear_strength' if heroic and str(char.get('source_url','')).rstrip('/') == 'https://heroic4e.com/c/5SwaJnFiEc3skYpcgErw' and char.get('level') == 2 else None
            self.bear_active = self.bear_key and trial.bot.db.get_setting(f'user:{user_id}', self.bear_key) == 'on'
            self.effects = active_effects(trial.bot.db, trial.channel_id, user_id, selected) if heroic and getattr(trial, 'channel_id', None) else {}
            self.bear_active = bool(self.bear_active or "Bear's Strength" in self.effects)
            if heroic:
                self.attribute = attribute = None
            ranks = dict(char.get('skills', {}))
            if char.get('system', '').upper() == 'WWN':
                ranks = {**dict.fromkeys(WWN_SKILLS, -1), **ranks}
            if heroic and section == 'skills':
                rolls = dict(char.get('rolls', {}))
                if self.bear_key:
                    rolls['Strength check'] = 5  # Level 2: +4 Strength modifier and +1 half level.
                if self.bear_active:
                    for name in ('Athletics', 'Strength check'):
                        if name in rolls:
                            rolls[name] += 2
                self.actions = [(name, f'1d20{value:+d}') for name,value in sorted(rolls.items()) if isinstance(value,int)]
            elif heroic and section == 'powers':
                effects = {"Wild Shape":"Change between humanoid and beast form once per round. When returning to humanoid form you can shift 1 square.", "Second Wind":"Spend a surge to regain 7 HP and gain +2 to all defenses until the start of your next turn.", "Distracting Attack":"With your minion within 5 squares, gain combat advantage against one enemy in close burst 5 until the end of your turn.", "Bear's Strength":"You or an adjacent ally gains +2 power bonus to Strength-based damage rolls, Athletics and Strength checks, and +4 Strength for carrying capacity until the next extended rest.", "Opportunity Attack":"Make a melee basic attack against the triggering adjacent enemy.", "Raven: Snatch and Scoot":"Within 10 squares, spend a standard action to command the raven to perform sleight of hand at +3."}
                self.actions = list(effects.items())
                if self.bear_active:
                    self.actions.append(('Extended rest', 'End Bearâ€™s Strength.'))
            elif char.get('system') == 'D&D 5e':
                self.attribute = attribute = None
                if section == 'beyond':
                    self.actions = [(label, card.get('roll')) for label, card in char.get('beyond_cards', {}).items()]
                else:
                    self.actions = [(label, expr) for label, expr in panel_actions(char)
                                    if label.startswith('Skill:') == (section == 'skills')]
            elif section == 'skills':
                self.actions = [(f'Skill: {name} (no attribute)', f'2d6{int(rank):+d}') for name, rank in sorted(ranks.items())]
            else:
                self.actions = [(label, expr) for label, expr in panel_actions(char)
                                if label.startswith(('Attack:', 'Save:'))]
                if self.bear_active:
                    self.actions = [(label, expr.replace('1d8+4', '1d8+6') if label == 'Attack: Melee Basic Attack' else expr)
                                    for label, expr in self.actions]
            tabs = [('Combat', 'combat'), ('Skills', 'skills')]
            if char.get('beyond_cards'):
                tabs.append(('Sheet', 'beyond'))
            if heroic:
                if section == 'combat':
                    cards = char.get('sheet_cards', {})
                    if cards:
                        self.actions = []
                        for name, card in cards.items():
                            label = name
                            if name == 'Melee Basic Attack' and char.get('main_weapon'):
                                label = f"{char['main_weapon']} (Melee Basic Attack)"
                            expression = None
                            if 'bonus' in card:
                                expression = f"1d20{card['bonus']:+d} vs {card['defense']}"
                                if card.get('damage'):
                                    damage = card['damage']
                                    if self.bear_active and re.search(r'Attack:\s*Str\s*\(', card.get('details',''), re.I):
                                        match = re.fullmatch(r'(\d+d\d+)([+-]\d+)?', damage)
                                        if match:
                                            damage = f"{match[1]}{int(match[2] or 0)+2:+d}"
                                    expression += f", {damage} Damage on hit"
                            self.actions.append((f'Attack: {label}' if expression else f'Power: {label}', expression))
                    weapons = dict.fromkeys(char.get('combat_equipment', []))
                    for weapon in char.get('weapons', []):
                        if weapon.get('name'):
                            weapons.setdefault(weapon['name'], None)
                    stored = dict(panel_actions(char)) if cards else dict(self.actions)
                    for weapon in weapons:
                        label = f'Attack: {weapon}'
                        basic = f'Attack: {weapon} (Melee Basic Attack)'
                        expression = dict(self.actions).get(basic) or stored.get(label)
                        weapons[weapon] = (basic if dict(self.actions).get(basic) else label if expression else f'Weapon: {weapon}', expression)
                    weapon_labels = {label for label, _ in weapons.values()}
                    if char.get('main_weapon') in weapons:
                        weapon_labels.add(f"Attack: {char['main_weapon']} (Melee Basic Attack)")
                    self.actions = list(weapons.values()) + [
                        action for action in self.actions if action[0] not in weapon_labels]
                    existing = {label.removeprefix('Attack: ') for label, _ in self.actions}
                    for prefix, names in [('Power', [p['name'] for p in char.get('powers', []) if isinstance(p, dict) and p.get('name')])]:
                        for name in names:
                            if name not in existing and name not in cards:
                                self.actions.append((f'{prefix}: {name}', None))
                                existing.add(name)
                    self.actions += [('Saving throw (10+)', '1d20' + f"{char.get('saving_throw_bonus',0):+d}")]
                if str(char.get('source_url','')).rstrip('/').endswith('/5SwaJnFiEc3skYpcgErw') and char.get('level') == 2:
                    tabs.append(('Other powers','powers'))
            for title, destination in tabs:
                tab = discord.ui.Button(label=title, row=0, style=discord.ButtonStyle.primary if section == destination else discord.ButtonStyle.secondary)
                async def switch(interaction, destination=destination):
                    await self.replace(interaction, self.selected, attribute=self.attribute, section=destination)
                tab.callback = switch
                self.add_item(tab)
            if char.get('system', '').upper() == 'WWN' and (char.get('wwnTraditionId') or char.get('charwn_source', {}).get('wwnTraditionId')):
                magic = discord.ui.Button(label='Magic', row=0)
                magic.callback = self.magic
                self.add_item(magic)
            self.page = min(page, max(0, (len(self.actions)-1)//10))
            for offset, (label, expression) in enumerate(self.actions[self.page*10:self.page*10+10]):
                index = self.page*10+offset
                title = label
                if heroic and section == 'skills':
                    title = f'{label} {expression[4:]}'
                elif section == 'skills':
                    name = label[len('Skill: '):].removesuffix(' (no attribute)')
                    value = char.get('attributes', {}).get(attribute, 0) if attribute else 0
                    title = f'{name.title()} {int(ranks[name]):+d}' + (f' | {attribute[:3].upper()} {value:+d}' if attribute else '')
                button = discord.ui.Button(label=title[:80], row=1+offset//5,
                    style=discord.ButtonStyle.primary if label.startswith('Attack:') else discord.ButtonStyle.secondary)
                async def click(interaction, index=index):
                    await self.execute(interaction, index)
                button.callback=click
                self.add_item(button)
            if section == 'skills' and not heroic and char.get('system') != 'D&D 5e':
                attrs=[(n,v) for n,v in char.get('attributes',{}).items() if isinstance(v,int)][:24]
                menu=discord.ui.Select(placeholder='Skill attribute', row=3, options=[
                    discord.SelectOption(label='No attribute modifier',value='none',default=attribute is None),
                    *[discord.SelectOption(label=f'{n.title()} ({v:+d})',value=n,default=attribute==n) for n,v in attrs]])
                menu.callback=self.choose_attribute
                self.add_item(menu)
            self.add_button('Characters',self.change_character)
            self.add_button('Manage',self.manage)
            if trial.guild_id and section == 'combat':
                map_button = discord.ui.Button(label='Refresh map' if map_open else 'Map', row=3, style=discord.ButtonStyle.primary)
                map_button.callback = self.open_map
                self.add_item(map_button)
                if map_open:
                    for text, callback in [('Move my token', self.move_token), ('Add enemy', self.add_enemy)]:
                        button = discord.ui.Button(label=text, row=3)
                        button.callback = callback
                        self.add_item(button)
            if not trial.public and trial.guild_id:
                follow = discord.ui.Button(label='Keep rolls at bottom', row=0)
                follow.callback = self.follow_chat
                self.add_item(follow)
            if self.page:self.add_button('Previous',self.previous)
            if (self.page+1)*10<len(self.actions):self.add_button('Next',self.next_page)
        self.collapsed = trial.bot.db.get_setting(f'user:{user_id}', HIDDEN_KEY, 'off') == 'on'
        if self.collapsed:
            self.clear_items()
            self.add_button('Characters', self.change_character)
        button = discord.ui.Button(label='Show' if self.collapsed else 'Hide', row=4)
        button.callback = self.toggle_hidden
        self.add_item(button)
        from services.public_panels import shared_character_id
        if selected and shared_character_id(str((self.snapshot or {}).get('source_url') or '')):
            refresh = discord.ui.Button(label='Refresh', row=0)
            refresh.callback = self.refresh_link
            self.add_item(refresh)
        elif selected and not self.collapsed and 'docs.google.com/spreadsheets' in str((self.snapshot or {}).get('source_url') or ''):
            used = [item.row for item in self.children]
            row = next((r for r in (0, 4, 3, 2) if used.count(r) < 5 and not (r in (2, 3) and any(isinstance(i, discord.ui.Select) and i.row == r for i in self.children))), 4)
            update = discord.ui.Button(label='Update', row=row)
            update.callback = self.update_from_sheet
            self.add_item(update)

        if map_open and section == 'combat' and not self.collapsed:
            self.organize_map_controls()

    def organize_map_controls(self):
        tools = []
        action_count = 0
        for button in list(self.children):
            label = button.label
            if (button.row == 4 or label in {'Move my token', 'Add enemy', 'Refresh map', 'Refresh', 'Keep rolls at bottom'}
                    or label.startswith('Save:')):
                self.remove_item(button)
                tools.append(button)
            elif button.row in (1, 2):
                self.remove_item(button)
                button.row = 1 + action_count // 5
                self.add_item(button)
                action_count += 1
        for arrow, step in [('â†', (-1, 0)), ('â†‘', (0, -1)), ('â†“', (0, 1)), ('â†’', (1, 0))]:
            button = discord.ui.Button(label=arrow, row=3, style=discord.ButtonStyle.primary)
            async def move(interaction, step=step):
                from cogs.ui.panel_board import position
                tracker = self.trial.bot.get_cog('TrackerCog')
                try:
                    position(tracker, self, step=step)
                except ValueError as exc:
                    await interaction.response.send_message(str(exc), ephemeral=True)
                    return
                await self.show_board(interaction)
            button.callback = move
            self.add_item(button)
        squares = discord.ui.Button(label='Click squares', row=3, style=discord.ButtonStyle.success)
        async def open_grid(interaction):
            from cogs.ui.panel_board import SquareGrid
            grid = SquareGrid(self)
            await grid.display(interaction, grid.left, grid.top)
        squares.callback = open_grid
        self.add_item(squares)
        menu = discord.ui.Select(placeholder='Saves, token placement & panel options', row=4,
            options=[discord.SelectOption(label='Move to square' if b.label == 'Move my token' else b.label,
                                          value=str(i)) for i,b in enumerate(tools)])
        async def choose(interaction):
            await tools[int(interaction.data['values'][0])].callback(interaction)
        menu.callback = choose
        self.add_item(menu)

    async def refresh_link(self, interaction):
        from services.public_panels import PanelManage
        await PanelManage(self.trial, self.user_id, self.selected).refresh(interaction, panel=self)

    async def update_from_sheet(self, interaction):
        if not await self.interaction_check(interaction):
            return
        await interaction.response.defer()
        sheets = next((cog for cog in self.trial.bot.cogs.values() if hasattr(cog, '_refresh_linked_character')), None)
        char = dict(self.snapshot or {})
        error = 'Sheet import is not loaded.' if not sheets else None
        if sheets:
            _, error = await sheets.fetch_and_parse_sheet(char.get('source_url'))
        if error:
            await interaction.followup.send(f'Could not update from the sheet: {error}', ephemeral=True)
            return
        updated = await sheets._refresh_linked_character(self.user_id, char)
        selected = (updated or {}).get('name') or self.selected
        view = MovingCharacterView(self.trial, self.user_id, selected, self.page, None, self.section, map_open=self.map_open)
        self.trial.character_view = view
        await interaction.edit_original_response(content=view.content(), view=view, allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(f'Updated **{discord.utils.escape_markdown(selected)}** from the sheet.', ephemeral=True)

    async def choose_attribute(self, interaction):
        if not await self.interaction_check(interaction):
            return
        attribute = interaction.data['values'][0]
        if attribute != 'none' and attribute not in (self.snapshot or {}).get('attributes', {}):
            return
        self.trial.bot.db.set_setting(f'user:{self.user_id}', f'panel_attribute:{self.selected}', attribute)
        await self.replace(interaction, self.selected, self.page, None if attribute == 'none' else attribute)

    async def execute(self, interaction, index):
        if interaction.user.id == self.user_id:
            from services.panel_diagnostics import mirror
            await mirror(self.trial.bot, interaction, self.content(), self)
        if getattr(self, 'effects', {}) != (active_effects(self.trial.bot.db, self.trial.channel_id, self.user_id, self.selected)
                if (self.snapshot or {}).get('source') == 'heroic4e' else {}):
            await self.replace(interaction, self.selected, self.page, section=self.section)
            return
        label, value = self.actions[index]
        if self.section == 'beyond':
            if value:
                return await super().execute(interaction, index)
            if await self.interaction_check(interaction):
                card = self.snapshot['beyond_cards'][label]
                details = card['details']
                extra = {}
                if card.get('pool') and interaction.guild_id:
                    # Lay on Hands: no dice, the paladin chooses how many HP from the pool to give.
                    from services.spell_targets import PoolHealButton
                    view = discord.ui.View(timeout=1800)
                    view.add_item(PoolHealButton(self.trial.bot, interaction.user.id, interaction.guild_id,
                                                 interaction.channel_id, label.removeprefix('Action: '), card['pool']))
                    extra['view'] = view
                elif label.startswith('Spell: ') and interaction.guild_id:
                    # Spells without dice (Bless, Bane...) can still be put on a player character or NPC.
                    from services.spell_targets import apply_view
                    spell = re.sub(r'\s*\(DC \d+ [A-Z]{3}\)$', '', label.removeprefix('Spell: '))
                    extra['view'] = apply_view(self.trial.bot, interaction.user.id, interaction.guild_id,
                                               interaction.channel_id, {'kind': 'effect', 'source': spell})
                if len(details) > 1900:
                    from io import BytesIO
                    await interaction.response.send_message(label[:100], file=discord.File(BytesIO(details.encode()), filename='sheet-entry.txt'),
                                                            allowed_mentions=discord.AllowedMentions.none(), **extra)
                else:
                    await interaction.response.send_message(details, allowed_mentions=discord.AllowedMentions.none(), **extra)
            return
        name = label.removeprefix('Power: ')
        card = (self.snapshot or {}).get('sheet_cards', {}).get(name, {})
        details = card.get('details') or (value if self.section == 'powers' else '') or ''
        if self.trial.guild_id and (value is None or self.section == 'powers') and self.section in ('combat', 'powers') and ally_effect(name, details):
            if await self.interaction_check(interaction):
                targets = EffectTargets(self, name, details)
                await interaction.response.send_message(
                    f'Choose a player for **{discord.utils.escape_markdown(name)}**.' if targets.children else
                    'Players appear here after selecting their character in this channel.',
                    view=targets, ephemeral=True)
            return
        if self.section == 'combat' and self.actions[index][1] is None:
            if await self.interaction_check(interaction):
                if label.startswith('Weapon: ') and (label[8:] in self.snapshot.get('implements', []) or 'implement' in label.lower()):
                    choices = [(i, action.removeprefix('Attack: ')) for i, (action, roll) in enumerate(self.actions)
                               if roll and action.startswith('Attack: ') and re.search(r'\bImplement\b',
                                   (self.snapshot.get('sheet_cards', {}).get(action[8:], {}).get('details') or ''), re.I)]
                    if choices:
                        picker = ImplementPowers(self, choices)
                        await interaction.response.send_message('Choose an implement power.', view=picker, ephemeral=True)
                        return
                name = self.actions[index][0].removeprefix('Power: ')
                card = (self.snapshot or {}).get('sheet_cards', {}).get(name)
                if card:
                    await interaction.response.send_message(card['details'][:2000], allowed_mentions=discord.AllowedMentions.none())
                    return
                await interaction.response.send_modal(SheetAttackRoll(self, self.actions[index][0]))
            return
        if self.bear_key and "Bear's Strength" not in self.effects and self.bear_active !=  (self.trial.bot.db.get_setting(f'user:{self.user_id}', self.bear_key) == 'on'):
            if await self.interaction_check(interaction):
                await self.replace(interaction, self.selected, self.page, section=self.section)
            return
        if self.section == 'powers':
            if await self.interaction_check(interaction):
                label, effect = self.actions[index]
                if self.bear_key and label in ("Bear's Strength", 'Extended rest'):
                    if label == 'Extended rest':
                        self.trial.bot.db.delete_setting(effect_scope(self.trial.channel_id, self.user_id, self.selected), "Bear's Strength")
                    self.trial.bot.db.set_setting(f'user:{self.user_id}', self.bear_key, 'on' if label == "Bear's Strength" else 'off')
                    await self.replace(interaction, self.selected, section=self.section)
                    return
                await interaction.response.send_message(f'**{label}** â€” {effect}')
            return
        await super().execute(interaction, index)

    async def change_character(self, interaction):
        if not await self.interaction_check(interaction):
            return
        from services.public_panels import CharacterButtons
        view = CharacterButtons(self.trial, self.user_id, self.trial.bot.db.get_user_characters(self.user_id))
        await interaction.response.edit_message(content='**Your characters**\nClick a character to open its buttons.', embed=None, attachments=[], view=view)

    async def follow_chat(self, interaction):
        if await self.interaction_check(interaction):
            panels = self.trial.bot.get_cog('PlayToolsCog').public_panels
            await panels.open(interaction, character=self.selected, follow_chat=True)

    async def on_error(self, interaction, error, item):
        from services.panel_diagnostics import report_failure
        await report_failure(self.trial.bot, interaction, getattr(item, 'label', None) or 'Character panel', error)

    async def open_map(self, interaction):
        if not await self.interaction_check(interaction):
            return
        tracker = self.trial.bot.get_cog('TrackerCog')
        if tracker is None:
            await interaction.response.send_message("The combat tracker is unavailable.", ephemeral=True)
            return
        from cogs.ui.panel_board import position
        try:
            position(tracker, self)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await self.show_board(interaction)

    async def show_board(self, interaction):
        from cogs.ui.panel_board import SquareGrid
        view = MovingCharacterView(self.trial, self.user_id, self.selected, self.page,
                                   self.attribute, self.section, map_open=True)
        grid = SquareGrid(view)
        await grid.display(interaction, grid.left, grid.top)

    async def move_token(self, interaction):
        from cogs.ui.panel_board import TokenPosition
        await interaction.response.send_modal(TokenPosition(self))

    async def add_enemy(self, interaction):
        from services.permissions import is_gm
        from cogs.ui.panel_board import TokenPosition
        if not is_gm(interaction):
            await interaction.response.send_message('Only the GM can place enemy tokens.', ephemeral=True)
            return
        await interaction.response.send_modal(TokenPosition(self, enemy=True))

    async def manage(self, interaction):
        if not await self.interaction_check(interaction):
            return
        from services.public_panels import PanelManage
        await interaction.response.send_message('**Manage character**',
            view=PanelManage(self.trial, self.user_id, self.selected), ephemeral=True)

    async def magic(self, interaction):
        if not await self.interaction_check(interaction):
            return
        from cogs.ui.magic_panel import MagicPanel
        try:
            view = MagicPanel(self.trial, self.user_id, self.selected)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(view.content(), view=view, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    async def toggle_hidden(self, interaction):
        if not await self.interaction_check(interaction):
            return
        self.trial.bot.db.set_setting(f'user:{self.user_id}', HIDDEN_KEY, 'off' if self.collapsed else 'on')
        await self.replace(interaction, self.selected, self.page, self.attribute)

    def content(self):
        if self.collapsed:
            return MARKER + f"**{discord.utils.escape_markdown(self.selected or 'Character')} â–¸**"
        char = self.snapshot or {}
        if char.get('system') == 'D&D 5e':
            title = 'Sheet' if self.section == 'beyond' else self.section.title()
            return MARKER + f"**{discord.utils.escape_markdown(self.selected)}** Â· D&D 5e Â· {title} Â· Page {self.page+1}/{max(1,(len(self.actions)+9)//10)}"
        if char.get('source') == 'heroic4e':
            status = " Â· Bearâ€™s Strength active on self" if self.bear_active else ""
            if self.effects:
                status = (' Â· Effects: ' + ', '.join(discord.utils.escape_markdown(n) for n in self.effects))[:500]
            return MARKER + f"**{discord.utils.escape_markdown(self.selected)}** | HP {char.get('hp')} | AC {char.get('ac')}\n**{self.section.title()}** Â· Page {self.page+1}/{max(1,(len(self.actions)+9)//10)} Â· D&D 4e{status}"
        return (MARKER + f"**{discord.utils.escape_markdown(self.selected or 'Choose character')}** | HP {char.get('hp', '?')} | AC {char.get('ac', '?')}\n"
            + (f"**Skills** Â· Page {self.page+1}/{max(1,(len(self.actions)+9)//10)} Â· Untrained âˆ’1. Buttons show rank and selected attribute bonus."
               if self.section == 'skills' else '**Combat** Â· Attacks include damage. Saving throws below.'))

    async def interaction_check(self, interaction):
        if not await self.trial.allowed(interaction):
            return False
        if interaction.user.id != self.user_id:
            await interaction.response.send_message('These are another playerâ€™s character buttons. Use your character command to open yours.', ephemeral=True)
            return False
        if self.selected and not self.trial.bot.db.get_character(self.user_id, self.selected):
            await interaction.response.send_message('This sheet is no longer saved. Open /panel to choose a character.', ephemeral=True)
            return False
        return True

    async def replace(self, interaction, selected, page=0, attribute=None, section=None):
        view = MovingCharacterView(self.trial, self.user_id, selected, page, attribute, section or self.section, map_open=self.map_open and selected == self.selected)
        self.trial.character_view = view
        if selected:
            self.trial.select_character(self.user_id, selected)
        await interaction.response.edit_message(content=view.content(), view=view, allowed_mentions=discord.AllowedMentions.none())
        from services.panel_diagnostics import record
        record(self.trial.bot, interaction, f'Showing {selected} Â· {view.section} Â· page {view.page+1}', view.children)
        from services.panel_diagnostics import mirror
        await mirror(self.trial.bot, interaction, view.content(), view)


class ChoiceView(discord.ui.View):
    def __init__(self, trial, user_id, category, character, choices, characters=False, page=0):
        super().__init__(timeout=900)
        self.trial, self.user_id = trial, user_id
        self.category, self.character = category, character
        self.choices, self.characters, self.page = choices, characters, page
        menu = discord.ui.Select(placeholder="Choose your character" if characters else "Choose your roll",
            options=[discord.SelectOption(label=label[:100], value=str(i))
                     for i, label in enumerate(choices) if page * 25 <= i < (page + 1) * 25])
        menu.callback = self.choose
        self.add_item(menu)
        for label, dest in (("Previous", page - 1), ("Next", page + 1)):
            if 0 <= dest and dest * 25 < len(choices):
                button = discord.ui.Button(label=label)
                async def navigate(interaction, dest=dest):
                    await interaction.response.edit_message(view=ChoiceView(
                        trial, user_id, category, character, choices, characters, dest))
                button.callback = navigate
                self.add_item(button)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.defer()
            return False
        return await self.trial.allowed(interaction)

    async def choose(self, interaction):
        if not await self.interaction_check(interaction):
            return
        index = int(interaction.data["values"][0])
        if not 0 <= index < len(self.choices):
            return
        label = self.choices[index]
        if self.characters:
            if label not in self.trial.bot.db.get_user_characters(self.user_id):
                await interaction.response.send_message("Character removed. Click the channel panel again.", ephemeral=True)
                return
            self.trial.bot.db.bind_character(self.user_id, self.trial.channel_id, "channel", label)
            await self.trial.open(interaction, self.category, label)
        else:
            await self.trial.execute(interaction, self.category, self.character, label)


class ChannelRollTrial(discord.ui.View):
    def __init__(self, bot, guild_id=GUILD_ID, channel_id=CHANNEL_ID):
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id, self.channel_id = guild_id, channel_id
        self.target = f'channel:{channel_id}'
        self.public = True
        self.lock = asyncio.Lock()
        self.bump_task = None
        self.latest_message_id = 0
        self.character_view = None
        for category in ("Attack", "Damage", "Skills", "Saved Rolls"):
            button = discord.ui.Button(label=category, custom_id=f"dice:trial:{category}",
                style=discord.ButtonStyle.primary if category == "Attack" else discord.ButtonStyle.secondary)
            async def click(interaction, category=category):
                await self.open(interaction, category)
            button.callback = click
            self.add_item(button)

    async def allowed(self, interaction):
        valid = interaction.guild_id == self.guild_id and interaction.channel_id == self.channel_id
        opted_out = self.bot.db.get_setting(f"user:{interaction.user.id}", "feature:bot_interactions") == "off"
        if not valid or opted_out:
            # Acknowledge silently; opted-out users receive no message or DM.
            await interaction.response.defer()
            return False
        return True

    async def interaction_check(self, interaction):
        return await self.allowed(interaction)

    def actions(self, user_id, category, character):
        if category == "Saved Rolls":
            return self.bot.get_cog("DiceCog")._saved_rolls(user_id)
        char = self.bot.db.get_character(user_id, character) if character else None
        prefix = {"Attack": "Attack:", "Damage": "Damage:", "Skills": "Skill:"}[category]
        return {label: expression for label, expression in panel_actions(char or {}) if label.startswith(prefix)}

    async def open(self, interaction, category, character=None):
        if not await self.allowed(interaction):
            return
        if category != "Saved Rolls":
            names = self.bot.db.get_user_characters(interaction.user.id)
            if not names:
                await interaction.response.send_message("Import your character once with /characterpanel, then these buttons can use it.", ephemeral=True)
                return
            if character is None:
                active = self.bot.db.get_active_character(interaction.user.id, self.channel_id,
                    getattr(interaction.channel, "category_id", None))
                character = active.get("name") if active else None
                if character not in names:
                    character = names[0] if len(names) == 1 else None
            if character is None:
                await interaction.response.send_message("Choose your character:", ephemeral=True,
                    view=ChoiceView(self, interaction.user.id, category, None, list(names), characters=True))
                return
        choices = list(self.actions(interaction.user.id, category, character))
        if not choices:
            await interaction.response.send_message("No saved rolls yet. Save one with /saveroll." if category == "Saved Rolls"
                else "Your character has no imported values for this action. Update your character sheet first.", ephemeral=True)
        elif len(choices) == 1:
            await self.execute(interaction, category, character, choices[0])
        else:
            await interaction.response.send_message("Choose your roll:" + (" Skills use no attribute modifier." if category == "Skills" else ""),
                ephemeral=True, view=ChoiceView(self, interaction.user.id, category, character, choices))

    async def execute(self, interaction, category, character, label):
        if not await self.allowed(interaction):
            return
        expression = self.actions(interaction.user.id, category, character).get(label)
        if expression is None:
            await interaction.response.send_message("That action changed. Click the channel panel again.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        await self.bot.get_cog("DiceCog")._perform_roll(interaction, expression,
            f"{character}: {label}" if character else label, 1, targeting=label)
        try:
            await self.ensure_panel(move=True)
        except discord.HTTPException:
            log.exception("Could not move trial roll panel")

    async def on_message(self, message):
        if message.channel.id != self.channel_id or getattr(message.guild, "id", None) != self.guild_id:
            return
        if message.author.id == self.bot.user.id and (message.content == CONTENT or message.content.startswith((MARKER, LEGACY_MARKER))):
            return
        # A component response belongs to the panel that was clicked. Only the
        # current public panel's responses should move it below a roll.
        metadata = getattr(message, 'interaction_metadata', None)
        if metadata or getattr(message, 'webhook_id', None):
            origin = getattr(metadata, 'interacted_message_id', None)
            if not origin or str(origin) != self.bot.db.get_setting(self.target, KEY):
                return
        if self.bot.db.get_setting(f"user:{message.author.id}", "feature:bot_interactions") == "off":
            return
        self.latest_message_id = max(self.latest_message_id, message.id)
        if self.bump_task is None or self.bump_task.done():
            self.bump_task = asyncio.create_task(self._bump_after_chat())

    async def _bump_after_chat(self):
        # Group chat bursts into one move and let command replies arrive first.
        while True:
            await asyncio.sleep(2)
            after_id = self.latest_message_id
            try:
                await self.ensure_panel(move=True, after_id=after_id)
            except discord.HTTPException:
                log.exception("Could not move trial panel below chat")
                return
            if self.latest_message_id == after_id:
                return

    def select_character(self, user_id, name):
        if self.public:
            self.bot.db.set_setting(self.target, CHARACTER_KEY, json.dumps({'user_id': user_id, 'name': name}))
        if self.character_view and (self.character_view.user_id != user_id or self.character_view.selected != name):
            self.character_view = None

    async def ensure_panel(self, move=False, after_id=None):
        async with self.lock:
            channel = self.bot.get_channel(self.channel_id) or await self.bot.fetch_channel(self.channel_id)
            if channel.guild.id != self.guild_id:
                raise RuntimeError("Trial channel guild mismatch")
            previous = None
            stored = self.bot.db.get_setting(self.target, KEY)
            if stored:
                try:
                    previous = await channel.fetch_message(int(stored))
                except discord.NotFound:
                    pass
            # The panel's own "Characters" button turns it into the character list, so that is ours too.
            if previous and (previous.author.id != self.bot.user.id or not (previous.content == CONTENT or previous.content.startswith((MARKER, LEGACY_MARKER, CHARACTER_LIST_MARKER)))):
                raise RuntimeError("Refusing to replace an unrelated message")
            if previous and (not move or (after_id is not None and previous.id > after_id)):
                return previous
            selection = json.loads(self.bot.db.get_setting(self.target, CHARACTER_KEY, 'null'))
            view = self
            content = CONTENT
            if selection and not self.bot.db.get_character(selection['user_id'], selection['name']):
                self.bot.db.set_setting(self.target, CHARACTER_KEY, 'null')
                self.character_view = None
                selection = None
            if selection:
                uid, name = selection['user_id'], selection['name']
                if self.bot.db.get_setting(f'user:{uid}', 'feature:bot_interactions') == 'off':
                    return previous
                old_view = self.character_view
                view = MovingCharacterView(self, uid, name,
                    old_view.page if old_view else 0, old_view.attribute if old_view else None,
                    old_view.section if old_view else 'combat', map_open=bool(old_view and old_view.map_open))
                content = view.content()
            extras = {}
            message_view = view
            window = getattr(self.character_view, 'tile_window', None)
            if window and view is not self:
                from cogs.ui.panel_board import SquareGrid
                view.tile_window = window
                message_view = SquareGrid(view, *window)
                content = message_view.caption()
            elif getattr(view, 'map_open', False):
                from cogs.ui.panel_board import board
                extras['embed'], extras['file'] = board(view)
            new = await channel.send(content, view=message_view, allowed_mentions=discord.AllowedMentions.none(), **extras)
            if previous:
                try:
                    await previous.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    await new.delete()
                    raise
            self.bot.db.set_setting(self.target, KEY, str(new.id))
            if view is not self:
                if self.character_view:
                    self.character_view.stop()
                self.character_view = view
                if view.map_open and not window:
                    from cogs.ui.panel_board import seed_arrows
                    await seed_arrows(new)
            return new
