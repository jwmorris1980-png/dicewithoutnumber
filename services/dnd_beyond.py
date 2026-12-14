"""Convert public D&D Beyond character data into Discord roll controls."""
import re
from html import unescape

STATS = ('strength', 'dexterity', 'constitution', 'intelligence', 'wisdom', 'charisma')
SKILLS = ('Athletics', 'Acrobatics,Sleight of Hand,Stealth', '',
          'Arcana,History,Investigation,Nature,Religion',
          'Animal Handling,Insight,Medicine,Perception,Survival',
          'Deception,Intimidation,Performance,Persuasion')


def beyond_url(url):
    match = re.fullmatch(r'https://(?:www\.)?dndbeyond\.com/characters/(\d+)/?(?:[?#][^\s]*)?', url)
    if match:
        return 'https://character-service.dndbeyond.com/character/v5/character/' + match[1]


ABBR = ('STR', 'DEX', 'CON', 'INT', 'WIS', 'CHA')


def _dice(text):
    """Normalise a D&D Beyond dice string ('d8' -> '1d8'); None if it has no dice."""
    text = str(text or '').replace(' ', '')
    if not re.fullmatch(r'\d*d\d+([+-]\d+)?', text):
        return None
    return '1' + text if text.startswith('d') else text


def _cantrip_dice(modifier, level):
    dice = (modifier.get('die') or {}).get('diceString')
    higher = (modifier.get('atHigherLevels') or {}).get('higherLevelDefinitions') or []
    for step in sorted(higher, key=lambda h: h.get('level') or 0):
        scaled = (step.get('dice') or {}).get('diceString')
        if scaled and (step.get('level') or 0) <= level:
            dice = scaled
    return dice


def spell_roll(spell, attributes, pb, level):
    """(label suffix, roll expression) for a spell with dice, or (suffix, None)."""
    d = spell.get('definition') or {}
    stat_id = spell.get('spellCastingAbilityId')
    cast_mod = attributes[STATS[stat_id - 1]] if stat_id else 0
    suffix = ''
    if d.get('requiresSavingThrow') and d.get('saveDcAbilityId'):
        # The Apply button reads this label: the NPC rolls the save, and takes half on a success if marked.
        # (It can't go in the roll text: the dice reader adds any number that follows the words.)
        half = 'half as much damage' in str(d.get('description') or '').lower()
        suffix = f" (DC {8 + pb + cast_mod} {ABBR[d['saveDcAbilityId'] - 1]}{', half' if half else ''})"
    rolls = []
    for m in d.get('modifiers') or []:
        if m.get('type') not in ('damage', 'bonus') or not (m.get('die') or {}).get('diceString'):
            continue
        if m.get('type') == 'bonus' and m.get('subType') != 'hit-points':
            continue
        dice = _dice(_cantrip_dice(m, level) if d.get('level') == 0 else m['die']['diceString'])
        if not dice:
            continue
        if m.get('usePrimaryStat') and cast_mod:
            dice += f'{cast_mod:+d}'
        kind = 'Healing' if m.get('type') == 'bonus' else (str(m.get('subType') or 'damage').title() + ' Damage')
        rolls.append(f'{dice} {kind}')
    if not rolls:
        return suffix, None
    name = str(d.get('name') or 'Spell').replace(',', '')
    expression = ', '.join(f'{r.split(" ", 1)[0]} {name} {r.split(" ", 1)[1]}' for r in rolls[:4])
    if d.get('requiresAttackRoll'):
        expression = f'1d20{pb + cast_mod:+d} {name} Attack, ' + expression
    return suffix, expression


def action_roll(action, attributes, pb):
    dice = _dice((action.get('dice') or {}).get('diceString'))
    stat = action.get('abilityModifierStatId')
    suffix = ''
    if action.get('saveStatId'):
        suffix = f" ({ABBR[action['saveStatId'] - 1]} save)"
    if not dice:
        return suffix, None
    if stat and attributes[STATS[stat - 1]]:
        dice += f'{attributes[STATS[stat - 1]]:+d}'
    return suffix, dice


def lay_on_hands_pool(sheet, name):
    """Lay on Hands has no dice: it is a pool of 5 x paladin level HP. Only the healing action gets it."""
    lowered = name.lower()
    if 'lay on hands' not in lowered or any(w in lowered for w in ('pool', 'purify', 'poison', 'cure')):
        return None
    paladin = sum(c.get('level') or 0 for c in sheet.get('classes') or []
                  if str((c.get('definition') or {}).get('name')).lower() == 'paladin')
    return 5 * paladin or None


def sheet_cards(sheet, skills, attributes=None, pb=2, level=1):
    cards = {}
    def add(kind, record, suffix='', roll=None):
        entry = record.get('definition') or record
        name = entry.get('name')
        if not name:
            return
        body = entry.get('description') or entry.get('snippet') or name
        body = unescape(re.sub('<[^>]+>', '', body.replace('</p>', '\n'))).strip()
        card = cards[f'{kind}: {name}{suffix}'] = {'details': body}
        if roll:
            card['roll'] = roll
        if kind == 'Action' and not roll:
            pool = lay_on_hands_pool(sheet, name)
            if pool:
                card['pool'] = pool

    def rolled(fn, *args):
        if attributes is None:
            return '', None
        try:
            return fn(*args)
        except (KeyError, IndexError, TypeError, ValueError):
            return '', None

    for group in sheet.get('spells', {}).values():
        for spell in group or []:
            add('Spell', spell, *rolled(spell_roll, spell, attributes, pb, level))
    for group in sheet.get('classSpells') or []:
        for spell in group.get('spells') or []:
            add('Spell', spell, *rolled(spell_roll, spell, attributes, pb, level))
    for group in sheet.get('actions', {}).values():
        for action in group or []:
            add('Action', action, *rolled(action_roll, action, attributes, pb))
    for cls in sheet['classes']:
        for feature in cls.get('classFeatures') or []:
            if (feature['definition'].get('requiredLevel') or 0) <= cls['level']:
                add('Feature', feature)
    for trait in (sheet.get('race') or {}).get('racialTraits') or []:
        if (trait['definition'].get('requiredLevel') or 0) <= sum(c['level'] for c in sheet['classes']):
            add('Trait', trait)
    for feat in sheet.get('feats') or []:
        add('Feat', feat)
    for item in sheet['inventory']:
        add('Gear', item)
    for group in sheet['modifiers'].values():
        for m in group or []:
            condition = m.get('restriction')
            if not condition:
                continue
            skill = m['subType'].replace('-', ' ').title()
            kind = m['type']
            label = f'{skill} {kind}: {condition}'
            card = cards[label] = {'details': f'{skill} — {kind} {m.get("value") or ""} {condition}'}
            if skill in skills and kind in ('advantage', 'disadvantage'):
                keep = 'kh1' if kind == 'advantage' else 'kl1'
                card['roll'] = f'2d20{keep}{skills[skill]:+d}'
    return cards


def armor_class(sheet, attributes, mods):
    """AC from equipped armor and shield, Dexterity, unarmored defense and flat AC bonuses."""
    dex = attributes['dexterity']
    armor = shield = 0
    body = None
    for item in sheet.get('inventory') or []:
        d = item.get('definition') or {}
        if not item.get('equipped') or not d.get('armorClass'):
            continue
        if d.get('armorTypeId') == 4:
            shield = max(shield, d['armorClass'])
        elif d.get('armorTypeId') in (1, 2, 3) and (body is None or d['armorClass'] > body['armorClass']):
            body = d
    if body:
        kind = body['armorTypeId']
        armor = body['armorClass'] + (dex if kind == 1 else min(dex, 2) if kind == 2 else 0)
    else:
        armor = 10 + dex
        unarmored = [m for m in mods if m['type'] == 'set' and m['subType'] == 'unarmored-armor-class']
        for m in unarmored:
            stat = STATS[m['statId'] - 1] if m.get('statId') else None
            armor = max(armor, 10 + dex + (attributes[stat] if stat else 0) + (m.get('value') or 0))
    bonus = sum(m.get('value') or 0 for m in mods if m['type'] == 'bonus' and m['subType'] == 'armor-class')
    if body:
        bonus += sum(m.get('value') or 0 for m in mods if m['type'] == 'bonus' and m['subType'] == 'armored-armor-class')
    for item in sheet.get('inventory') or []:
        d = item.get('definition') or {}
        if item.get('equipped') and (not d.get('canAttune') or item.get('isAttuned')):
            bonus += sum(m.get('value') or 0 for m in d.get('grantedModifiers') or []
                         if m.get('type') == 'bonus' and m.get('subType') == 'armor-class')
    return armor + shield + bonus


def convert_beyond(sheet):
    level = sum(c['level'] for c in sheet['classes'])
    pb = 2 + (level - 1) // 4
    mods = [m for group in sheet['modifiers'].values() for m in group or []
            if not m.get('restriction')]
    def values(key):
        return {s['id']: s['value'] for s in sheet.get(key, [])}
    base, bonus, override = map(values, ('stats', 'bonusStats', 'overrideStats'))
    attributes = {}
    for i, stat in enumerate(STATS, 1):
        score = base[i] + (bonus.get(i) or 0) + sum(m.get('value') or 0 for m in mods
            if m['type'] == 'bonus' and m['subType'] == stat + '-score')
        attributes[stat] = ((override.get(i) or score) - 10) // 2

    def check(stat, key):
        matching = [m for m in mods if m['subType'] == key]
        ranks = {'expertise': 2, 'proficiency': 1}
        return attributes[stat] + pb * max((ranks.get(m['type'], 0) for m in matching), default=0) + sum(
            m.get('value') or 0 for m in matching if m['type'] == 'bonus')

    skills = {name: check(stat, name.lower().replace(' ', '-')) for stat, group in zip(STATS, SKILLS)
              for name in group.split(',') if name}
    saves = {s.title(): check(s, s + '-saving-throws') for s in STATS}
    weapons = []
    profs = {m['subType'] for m in mods if m['type'] == 'proficiency'}
    for item in sheet['inventory']:
        w = item['definition']
        damage = (w.get('damage') or {}).get('diceString')
        if w.get('filterType') != 'Weapon' or not damage:
            continue
        props = {p['name'] for p in w.get('properties') or []}
        mod = attributes['dexterity' if w.get('attackType') == 2 else 'strength']
        if 'Finesse' in props:
            mod = max(mod, attributes['dexterity'], attributes['strength'])
        category = {1:'simple-weapons', 2:'martial-weapons'}.get(w.get('categoryId'))
        proficient = category in profs or w['type'].lower().replace(' ', '-') in profs
        weapons.append(dict(name=w['name'], damage=f'{damage}{mod:+d}', to_hit=mod + pb * proficient))
    try:
        ac = armor_class(sheet, attributes, mods)
    except (KeyError, TypeError, ValueError, IndexError):
        ac = 10 + attributes['dexterity']
    return dict(name=sheet['name'], system='D&D 5e', level=level, attributes=attributes, ac=ac,
                skills=skills, saves=saves, weapons=weapons, **{'class': '/'.join(c['definition']['name'] for c in sheet['classes'])},
                hp=(sheet.get('overrideHitPoints') or (sheet['baseHitPoints'] + level * attributes['constitution']
                    + (sheet.get('bonusHitPoints') or 0))) - (sheet.get('removedHitPoints') or 0),
                beyond_cards=sheet_cards(sheet, skills, attributes, pb, level),
                import_note='See Sheet for spells, features, gear and conditional modifiers listed on the source.')

