"""Character action controls shared by the trial and play tools."""
import discord

def panel_actions(character):
    actions = []
    if (str(character.get('source_url', '')).rstrip('/') == 'https://heroic4e.com/c/5SwaJnFiEc3skYpcgErw'
            and character.get('level') == 2):
        import json
        from pathlib import Path
        data = json.loads((Path(__file__).resolve().parents[2] / 'data/tredanan_level2_actions.json').read_text())
        for attack in data['attacks']:
            title = attack['name']
            expression = f"1d20{attack['bonus']:+d} {title} vs {attack['defense']}"
            if attack.get('damage'):
                expression += f", {attack['damage']} {title} Damage on hit"
            actions.append((f'Attack: {title}', expression))
        return actions
    dnd = character.get("system") == "D&D 5e"
    for weapon in character.get("weapons", []):
        name = str(weapon.get("name", "Weapon"))
        if isinstance(weapon.get("to_hit"), int):
            if dnd and weapon.get("damage"):
                # One click rolls both, so applying it can check the NPC's AC (and double dice on a natural 20).
                plain = name.replace(",", "")
                actions.append((f"Attack: {name}", f"1d20{weapon['to_hit']:+d} {plain} Attack, {weapon['damage']} {plain} Damage"))
            else:
                actions.append((f"Attack: {name}", f"1d20{weapon['to_hit']:+d}"))
        if weapon.get("damage"):
            actions.append((f"Damage: {name}", str(weapon["damage"])))
    if dnd:
        actions.append(("Initiative", f"1d20{character.get('attributes', {}).get('dexterity', 0):+d}"))
        for key, prefix in (("skills", "Skill"), ("saves", "Save")):
            for name, value in character.get(key, {}).items():
                actions.append((f"{prefix}: {name}", f"1d20{int(value):+d}"))
        return actions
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
    def __init__(self, cog, user_id, names, selected=None, page=0, attribute=None):
        super().__init__(timeout=900)
        self.cog, self.user_id, self.names = cog, user_id, names
        self.selected, self.page, self.attribute = selected, page, attribute
        self.snapshot = cog.bot.db.get_character(user_id, selected) if selected else None
        self.actions = panel_actions(self.snapshot or {})
        if selected is None:
            chunk = names[page * 25:(page + 1) * 25]
            if chunk:
                menu = discord.ui.Select(placeholder="Choose your character", row=0, options=[
                    discord.SelectOption(label=name[:100], value=str(page * 25 + i))
                    for i, name in enumerate(chunk)])
                menu.callback = self.choose_character
                self.add_item(menu)
            count, size = len(names), 25
        else:
            # Ten direct action buttons, leaving rows for attribute and navigation controls.
            for i, (label, expression) in enumerate(self.actions[page * 10:(page + 1) * 10]):
                index = page * 10 + i
                display_label = label.replace("(no attribute)", f"({attribute})") if attribute else label
                button = discord.ui.Button(label=display_label[:80], row=i // 5,
                    style=discord.ButtonStyle.primary if label.startswith("Attack:") else discord.ButtonStyle.secondary)
                async def click(interaction, index=index):
                    await self.execute(interaction, index)
                button.callback = click
                self.add_item(button)
            attrs = [(name, value) for name, value in (self.snapshot or {}).get("attributes", {}).items()
                     if isinstance(value, int)][:24]
            if attrs and self.snapshot.get("system") != "D&D 5e":
                menu = discord.ui.Select(placeholder="Skill attribute (optional)", row=2, options=[
                    discord.SelectOption(label="No attribute modifier", value="none", default=attribute is None),
                    *[discord.SelectOption(label=f"{name.title()} ({value:+d})"[:100], value=name,
                                           default=attribute == name) for name, value in attrs]])
                menu.callback = self.choose_attribute
                self.add_item(menu)
            self.add_button("Change character", self.change_character)
            self.add_button("Refresh", self.refresh)
            count, size = len(self.actions), 10
        if page:
            self.add_button("Previous", self.previous)
        if (page + 1) * size < count:
            self.add_button("Next", self.next_page)

    def add_button(self, label, callback):
        button = discord.ui.Button(label=label, row=4)
        button.callback = callback
        self.add_item(button)

    def content(self):
        if not self.selected:
            return "Choose your character:"
        char = self.snapshot or {}
        text = (f"**{discord.utils.escape_markdown(self.selected)}** | HP {char.get('hp', '?')} | AC {char.get('ac', '?')}\n"
                f"Click an action to roll in this channel. Skill attribute: **{self.attribute or 'none'}**. "
                f"Page {self.page + 1}/{max(1, (len(self.actions) + 9) // 10)}.\n"
                f"Panel lasts 15 minutes; reopen with {getattr(self.cog, 'panel_command', '/panel')}. ")
        if not char.get("weapons"):
            text += "No weapon values imported. "
        return text + str(char.get("import_note", ""))[:500]

    async def interaction_check(self, interaction):
        if interaction.user.id == self.user_id:
            return True
        await interaction.response.send_message("Open your own panel with /panel.", ephemeral=True)
        return False

    async def replace(self, interaction, selected, page=0, attribute=None):
        names = self.cog.bot.db.get_user_characters(self.user_id)
        view = PanelView(self.cog, self.user_id, names, selected, page, attribute)
        await interaction.response.edit_message(content=view.content(), view=view,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def previous(self, interaction):
        await self.replace(interaction, self.selected, self.page - 1, self.attribute)

    async def next_page(self, interaction):
        await self.replace(interaction, self.selected, self.page + 1, self.attribute)

    async def choose_character(self, interaction):
        name = self.names[int(interaction.data["values"][0])]
        if not self.cog.bot.db.get_character(self.user_id, name):
            await interaction.response.send_message("Character removed. Reopen /panel.", ephemeral=True)
            return
        self.cog.bot.db.bind_character(self.user_id, interaction.channel_id, 'channel', name)
        await self.replace(interaction, name)

    async def choose_attribute(self, interaction):
        attribute = interaction.data["values"][0]
        await self.replace(interaction, self.selected, self.page, None if attribute == "none" else attribute)

    def is_dnd(self):
        return bool(self.snapshot) and self.snapshot.get("system") == "D&D 5e"

    async def change_character(self, interaction):
        await self.replace(interaction, None)

    async def refresh(self, interaction):
        await self.replace(interaction, self.selected, attribute=self.attribute)

    async def roll_action(self, interaction):
        await self.execute(interaction, int(interaction.data["values"][0]))

    async def execute(self, interaction, index):
        if not await self.interaction_check(interaction):
            return
        char = self.cog.bot.db.get_character(self.user_id, self.selected)
        if not char or char != self.snapshot or not 0 <= index < len(self.actions):
            await interaction.response.send_message("The sheet changed. Click Refresh or reopen /panel.", ephemeral=True)
            return
        label, expression = self.actions[index]
        if label.startswith("Skill:") and self.attribute:
            value = char.get("attributes", {}).get(self.attribute)
            if not isinstance(value, int):
                await interaction.response.send_message("Choose a valid attribute first.", ephemeral=True)
                return
            expression += f"{value:+d}"
            label = label.replace("(no attribute)", f"({self.attribute})")
        dice = self.cog.bot.get_cog("DiceCog")
        if not dice:
            await interaction.response.send_message("Dice service unavailable. Try again shortly.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        comment = f"{self.selected}: {label}"
        if self.is_dnd() and "," in expression:
            # Multi-part D&D sheet rolls (spell attack + damage) carry their own per-part labels.
            comment = None
        if label.startswith('Attack:') and ',' not in expression and getattr(self.cog, 'combine_weapon_damage', False):
            weapon_name = label.removeprefix('Attack: ')
            weapon = next((w for w in char.get('weapons', []) if w.get('name') == weapon_name), None)
            if weapon and weapon.get('damage'):
                # The roller supports separately labelled comma-separated rolls.
                title = f'{self.selected}: {weapon_name}'.replace(',', '')
                expression = f"{expression} {title} Attack, {weapon['damage']} {title} Damage"
                comment = None
        await dice._perform_roll(interaction, expression, comment, 1, targeting=label)


class OpenPanelView(discord.ui.View):
    def __init__(self, bot, user_id, character):
        super().__init__(timeout=900)
        self.bot, self.user_id, self.character = bot, user_id, character

    @discord.ui.button(label="Open action panel", style=discord.ButtonStyle.primary)
    async def open_panel(self, interaction, button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Open your own panel with /panel.", ephemeral=True)
            return
        cog = self.bot.get_cog("CharacterPanelTrialCog") or self.bot.get_cog("PlayToolsCog")
        if not cog:
            await interaction.response.send_message("Use /panel when the play tools are available.", ephemeral=True)
            return
        await cog.send_panel(interaction, self.character)

