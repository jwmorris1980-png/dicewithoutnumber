"""Apply a roll's damage or healing, or a spell's effect, to a character or NPC in this channel.

Damage can only target NPCs (enemies on the channel's combat tracker), so nobody hurts a player
character by accident. Attacks are checked against the NPC's AC (natural 20 always hits and is a
critical, natural 1 always misses). Save spells make the NPC roll the save: on a success it takes
half or no damage, as the spell says, and the same roll can be applied to several NPCs.
Healing and effects can target player characters or NPCs; player characters playing in the
channel but not yet on the tracker are added to it when first targeted.
"""
import random
import re

import discord

from services.panel_effects import game_players

SAVE_RE = re.compile(r'\(DC (\d+) (STR|DEX|CON|INT|WIS|CHA)(, half)?\)')


def classify(text):
    """'healing', 'damage' or None for the text that labels one roll."""
    text = str(text or '').lower()
    if re.search(r'\bheal', text):
        return 'healing'
    if re.search(r'\bdamage\b', text):
        return 'damage'
    return None


def _natural_d20(part):
    if not re.search(r'\bd20', part.get('dice', ''), re.I) and not re.match(r'\s*\d*d20', part.get('dice', ''), re.I):
        return None
    pool = re.search(r'\(([^()]*)\)', part.get('details', ''))
    if not pool:
        return None
    kept = [int(x) for x in re.findall(r'(?<!~)\b(\d+)\b(?!~)', pool.group(1))]
    return kept[0] if kept else None


def summarize(parts, panel_label=''):
    """From the rolled parts pick what a roll can apply, or None. panel_label is the button that
    was clicked, e.g. 'Spell: Fireball (DC 13 DEX, half)', which carries a spell's save.
    Returns {'kind', 'amount', 'source', 'attack': (total, natural) or None,
             'crit_dice': '1d8+…' or '', 'save': (dc, 'DEX', half?) or None}."""
    found, attack, crit = {}, None, []
    match = SAVE_RE.search(str(panel_label or ''))
    save = (int(match[1]), match[2], bool(match[3])) if match else None
    for part in parts:
        text, total = part['text'], part['total']
        kind = classify(text)
        if kind and isinstance(total, int) and total > 0:
            amount, source = found.get(kind, (0, None))
            found[kind] = (amount + total, source or _source(part['label']))
            if kind == 'damage':
                crit += [f'{n or 1}d{s}' for n, s in re.findall(r'(\d*)d(\d+)', part.get('dice', ''))]
        elif re.search(r'\battack\b', text, re.I) and attack is None:
            attack = (total, _natural_d20(part))
    for kind in ('damage', 'healing'):
        if kind in found:
            amount, source = found[kind]
            return {'kind': kind, 'amount': amount, 'source': source,
                    'attack': attack if kind == 'damage' else None,
                    'crit_dice': '+'.join(crit), 'save': save if kind == 'damage' else None}
    return None


def _source(text):
    text = str(text or '').strip()
    head = text.split(': ', 1)
    if len(head) == 2 and len(head[0]) < 60:
        text = head[1]
    text = re.sub(r'^(Damage|Spell|Action|Attack):\s*', '', text)
    text = re.sub(r'\s*\(DC \d+ [A-Z]{3}[^)]*\)', '', text)
    text = re.sub(r'(?i)\s+(?:\w+\s+)?damage$', '', text)  # 'Divine Smite Radiant Damage' -> 'Divine Smite'
    return text[:80] or 'Roll'


def _tracker(bot):
    return bot.get_cog('TrackerCog')


def _key(option):
    return option.get('id') or option.get('player')


def targets(bot, guild_id, channel_id, kind, exclude=()):
    """Options for the picker: list of dicts with a display label and how to find the target."""
    tracker = _tracker(bot)
    data = tracker.get_guild_tracker(guild_id, channel_id) if tracker else {'combatants': []}
    combatants = data.get('combatants', [])
    on_tracker = {str(c.get('name', '')).casefold() for c in combatants}
    npcs = [c for c in combatants if c.get('is_enemy')]
    allies = [c for c in combatants if not c.get('is_enemy')]
    options = []
    if kind == 'damage':
        options = [{'label': f"NPC: {c['name']}", 'id': c['id']} for c in npcs if (c.get('current_hp') or 0) > 0]
    else:
        options += [{'label': f"{c['name']}" + _hp(c), 'id': c['id']} for c in allies]
        for user_id, name in game_players(bot.db, channel_id):
            if name.casefold() not in on_tracker:
                options.append({'label': f'{name}', 'player': (str(user_id), name)})
                on_tracker.add(name.casefold())
        options += [{'label': f"NPC: {c['name']}", 'id': c['id']} for c in npcs]
    return [o for o in options if _key(o) not in exclude]


def _hp(c):
    return f" (HP {c.get('current_hp', 0)}/{c['max_hp']})" if c.get('max_hp') else ''


def _add_player(bot, data, user_id, name):
    char = bot.db.get_character(int(user_id), name) or {}
    try:
        hp = max(1, int(char.get('hp') or 0))
    except (TypeError, ValueError):
        hp = 1
    combatant = {'id': max([c['id'] for c in data['combatants']] or [0]) + 1, 'name': name,
                 'max_hp': hp, 'current_hp': hp, 'ac': char.get('ac', 10), 'hidden': False,
                 'conditions': [], 'distance': '', 'is_enemy': False, 'x': None, 'y': None}
    data['combatants'].append(combatant)
    return combatant


def _roll(expression):
    from services.dice_service import DiceService
    total, details, error, _, _ = DiceService().parse_and_roll(expression)
    return (0, '') if error else (total, details)


def _damage(tracker, c, info, name):
    """Resolve an attack / save against one NPC. Returns (damage dealt, description)."""
    amount, hidden = info['amount'], c.get('hidden')
    ac = c.get('ac') or 10
    notes = []
    attack = info.get('attack')
    if attack:
        total, natural = attack
        versus = '' if hidden else f' ({total} vs AC {ac})'
        if natural == 1:
            return 0, f"**misses** **{name}** — natural 1."
        if natural == 20:
            extra, _ = _roll(info.get('crit_dice') or '')
            amount += extra
            notes.append(f'**critical hit!** (+{extra} from extra dice)' if extra else '**critical hit!**')
        elif total < ac:
            return 0, f"**misses** **{name}**{versus}."
        else:
            notes.append(f'hits{versus}')
    save = info.get('save')
    if save:
        dc, ability, half = save
        bonus = int((c.get('saves') or {}).get(ability.lower(), 0) or 0)
        roll = random.randint(1, 20)
        result = roll + bonus
        shown = f'{result}' if not bonus else f'{roll}{bonus:+d} = {result}'
        if result >= dc:
            amount = amount // 2 if half else 0
            notes.append(f"{name} {ability} save {shown} vs DC {dc}: **saves**" + (', takes half' if half else ', no damage'))
        else:
            notes.append(f"{name} {ability} save {shown} vs DC {dc}: **fails**")
    return amount, '; '.join(notes)


def apply(bot, guild_id, channel_id, option, info):
    """Change the tracker and return the public message describing it."""
    tracker = _tracker(bot)
    if not tracker:
        raise ValueError('The combat tracker is not available right now.')
    kind, source = info['kind'], info['source']
    data = tracker.get_guild_tracker(guild_id, channel_id)
    if 'player' in option:
        user_id, name = option['player']
        c = next((c for c in data['combatants'] if c['name'].casefold() == name.casefold()), None)
        c = c or _add_player(bot, data, user_id, name)
    else:
        c = next((c for c in data['combatants'] if c['id'] == option['id']), None)
    if not c:
        raise ValueError('That target is no longer on the tracker. Choose again.')
    if kind == 'damage' and not c.get('is_enemy'):
        raise ValueError('Damage can only be applied to NPCs.')
    name = discord.utils.escape_markdown(c['name'])
    if kind == 'damage':
        dealt, notes = _damage(tracker, c, info, name)
        if dealt <= 0 and notes.startswith('**misses**'):
            return f"⚔️ {source} {notes}"
        if dealt <= 0:
            return f"⚔️ {source}: {notes}."
        c['current_hp'] = max(0, (c.get('current_hp') or 0) - dealt)
        status = tracker._get_status(c['current_hp'], c['max_hp'] or 1)
        message = f"⚔️ {source}: " + (f"{notes} — " if notes else '') + f"**{dealt}** damage to **{name}**. {status}"
    elif kind == 'healing':
        healed = info['amount']
        c['current_hp'] = (min(c['max_hp'], (c.get('current_hp') or 0) + healed) if c.get('max_hp')
                           else (c.get('current_hp') or 0) + healed)
        shown = tracker._get_status(c['current_hp'], c['max_hp'] or 1) if c.get('is_enemy') else f"HP {c['current_hp']}/{c['max_hp']}"
        message = f"🩹 **{name}** healed **{healed}** from {source}. {shown}"
    else:
        conditions = c.setdefault('conditions', [])
        if source not in conditions:
            conditions.append(source)
        message = f"✨ **{source}** applied to **{name}**. (Remove with /tracker condition.)"
    tracker.save_guild_tracker(guild_id, data, channel_id)
    return message


class TargetPicker(discord.ui.View):
    def __init__(self, origin, options):
        super().__init__(timeout=180)
        self.origin, self.options = origin, options[:25]
        menu = discord.ui.Select(placeholder='Choose who it affects', options=[
            discord.SelectOption(label=o['label'][:100], value=str(i)) for i, o in enumerate(self.options)])
        menu.callback = self.choose
        self.add_item(menu)

    async def choose(self, interaction):
        origin = self.origin
        option = self.options[int(interaction.data['values'][0])]
        if interaction.user.id != origin.roller_id or origin.finished or _key(option) in origin.done:
            await interaction.response.edit_message(content='This roll has already been applied there.', view=None)
            return
        try:
            message = apply(origin.bot, origin.guild_id, origin.channel_id, option, origin.info)
        except ValueError as exc:
            await interaction.response.edit_message(content=str(exc), view=None)
            return
        origin.done.add(_key(option))
        if getattr(origin, 'on_applied', None):
            origin.on_applied()
        # Save spells (Fireball…) can hit several NPCs, each rolling its own save; everything else is one use.
        origin.finished = not origin.info.get('save')
        await interaction.response.edit_message(content='Done.', view=None)
        await interaction.followup.send(message, allowed_mentions=discord.AllowedMentions.none())
        if origin.finished:
            origin.disabled = True
            origin.label = 'Applied'
            try:
                await origin.message.edit(view=origin.host)
            except (discord.HTTPException, AttributeError):
                pass
        self.stop()


class ApplyButton(discord.ui.Button):
    """'Apply N damage to…' / 'Apply N healing to…' / 'Apply to…', usable by whoever rolled."""
    def __init__(self, bot, roller_id, guild_id, channel_id, info, row=None):
        kind, amount = info['kind'], info.get('amount', 0)
        label = {'damage': f'Apply {amount} damage to…', 'healing': f'Apply {amount} healing to…'}.get(kind, 'Apply to…')
        super().__init__(label=label[:80], style=discord.ButtonStyle.danger if kind == 'damage' else discord.ButtonStyle.success, row=row)
        self.bot, self.roller_id, self.guild_id, self.channel_id, self.info = bot, roller_id, guild_id, channel_id, info
        self.finished, self.done, self.host, self.message = False, set(), None, None

    async def callback(self, interaction):
        if interaction.user.id != self.roller_id:
            await interaction.response.send_message('Only the person who rolled can apply this.', ephemeral=True)
            return
        if self.finished:
            await interaction.response.send_message('This roll has already been applied.', ephemeral=True)
            return
        self.host, self.message = self.view, interaction.message
        options = targets(self.bot, self.guild_id, self.channel_id, self.info['kind'], exclude=self.done)
        if not options:
            if self.done:
                hint = 'Every NPC here has already been hit by this roll.'
            elif self.info['kind'] == 'damage':
                hint = "No NPCs are on this channel's combat tracker. The GM can add them with /tracker add."
            else:
                hint = 'Nobody is in this channel yet. Players appear after choosing their character here; NPCs after /tracker add.'
            await interaction.response.send_message(hint, ephemeral=True)
            return
        note = ' Each NPC rolls its own save; you can apply this to several.' if self.info.get('save') else ''
        await interaction.response.send_message(f'**{self.label}**{note}', view=TargetPicker(self, options), ephemeral=True)


def _pool_scope(user_id, name):
    return f'heal-pool:{user_id}:{name}'


def pool_left(bot, user_id, name, size):
    try:
        return max(0, min(size, int(bot.db.get_setting(_pool_scope(user_id, name), 'left', size))))
    except (TypeError, ValueError):
        return size


class PoolAmount(discord.ui.Modal):
    def __init__(self, button, left):
        super().__init__(title=button.source[:45])
        self.button = button
        self.amount = discord.ui.TextInput(label=f'HP to give ({left} of {button.size} left)', max_length=3,
                                           placeholder=str(left))
        self.add_item(self.amount)

    async def on_submit(self, interaction):
        b = self.button
        left = pool_left(b.bot, b.roller_id, b.source, b.size)
        try:
            amount = int(str(self.amount.value).strip())
        except ValueError:
            amount = 0
        if not 1 <= amount <= left:
            await interaction.response.send_message(f'Choose a number from 1 to {left}.', ephemeral=True)
            return
        info = {'kind': 'healing', 'amount': amount, 'source': b.source, 'attack': None, 'save': None, 'crit_dice': ''}
        origin = ApplyButton(b.bot, b.roller_id, b.guild_id, b.channel_id, info)
        origin.host, origin.message = None, None
        origin.on_applied = lambda: b.bot.db.set_setting(_pool_scope(b.roller_id, b.source), 'left', left - amount)
        options = targets(b.bot, b.guild_id, b.channel_id, 'healing')
        if not options:
            await interaction.response.send_message('Nobody is in this channel yet.', ephemeral=True)
            return
        await interaction.response.send_message(f'**Give {amount} HP with {b.source} to…**',
                                                view=TargetPicker(origin, options), ephemeral=True)


class PoolHealButton(discord.ui.Button):
    """Lay on Hands-style healing pool: choose how many HP, then who gets them. Refills on a long rest."""
    def __init__(self, bot, roller_id, guild_id, channel_id, source, size):
        left = pool_left(bot, roller_id, source, size)
        super().__init__(label=f'Heal with {source} ({left}/{size} left)'[:80], style=discord.ButtonStyle.success)
        self.bot, self.roller_id, self.guild_id, self.channel_id = bot, roller_id, guild_id, channel_id
        self.source, self.size = source, size

    async def callback(self, interaction):
        if interaction.user.id != self.roller_id:
            await interaction.response.send_message('Only the person who opened this can use it.', ephemeral=True)
            return
        left = pool_left(self.bot, self.roller_id, self.source, self.size)
        if left <= 0:
            view = discord.ui.View(timeout=300)
            view.add_item(PoolRefill(self))
            await interaction.response.send_message(f'{self.source} is used up until a long rest.', view=view, ephemeral=True)
            return
        await interaction.response.send_modal(PoolAmount(self, left))


class PoolRefill(discord.ui.Button):
    def __init__(self, pool):
        super().__init__(label='Long rest: refill', style=discord.ButtonStyle.secondary)
        self.pool = pool

    async def callback(self, interaction):
        p = self.pool
        p.bot.db.set_setting(_pool_scope(p.roller_id, p.source), 'left', p.size)
        await interaction.response.edit_message(content=f'{p.source} refilled to {p.size} HP.', view=None)


def apply_view(bot, roller_id, guild_id, channel_id, info, view=None):
    """Add an Apply button to an existing view (or a new one).
    info: from summarize(), or {'kind': 'effect', 'source': name} / {'kind': 'healing', 'amount': n, 'source': name}."""
    info = {'amount': 0, 'attack': None, 'save': None, 'crit_dice': '', **info}
    view = view or discord.ui.View(timeout=1800)
    view.add_item(ApplyButton(bot, roller_id, guild_id, channel_id, info))
    return view
