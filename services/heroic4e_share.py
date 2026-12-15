"""Read public Heroic4e character shares without user credentials."""
import asyncio
import json
import os
import re
from urllib.parse import urlsplit

import aiohttp

PROJECT = 'heroic4e-2cd02'
API_KEY = os.environ.get('HEROIC4E_API_KEY', '')  # Heroic4e's browser API key, set in the server env.


def share_id(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != 'heroic4e.com':
        return None
    match = re.fullmatch(r'/c/([A-Za-z0-9]{20})/?', parsed.path)
    return match[1] if match else None


def firestore_value(value):
    if not isinstance(value, dict):
        return None
    if 'nullValue' in value:
        return None
    for key in ('stringValue', 'booleanValue', 'timestampValue'):
        if key in value:
            return value[key]
    if 'integerValue' in value:
        return int(value['integerValue'])
    if 'doubleValue' in value:
        return float(value['doubleValue'])
    if 'mapValue' in value:
        return {key: firestore_value(item) for key, item in value['mapValue'].get('fields', {}).items()}
    if 'arrayValue' in value:
        return [firestore_value(item) for item in value['arrayValue'].get('values', [])]
    return None


def normalize_document(document):
    fields = {key: firestore_value(value) for key, value in document.get('fields', {}).items()}
    if fields.get('visibility') not in {'public', 'unlisted'}:
        raise ValueError('This Heroic4e character is private or unavailable.')
    stats = fields.get('cachedStats') or {}
    defenses = stats.get('defenses') or {}
    if not fields.get('name') or not isinstance(stats.get('maxHp'), int) or not isinstance(defenses.get('ac'), int):
        raise ValueError('The Heroic4e share has an unsupported character format.')
    payload = fields.get('payload') or {}
    powers = [dict(name=value.get('name', ''), fields={}) for value in (payload.get('selectedPowers') or {}).values()
              if isinstance(value, dict) and value.get('name')]
    rolls = dict(stats.get('skillMods') or {})
    known = {power['name'] for power in powers}
    for power in stats.get('grantedPowers') or []:
        if isinstance(power, dict) and power.get('name') and power['name'] not in known:
            powers.append(dict(name=power['name'], fields={}))
            known.add(power['name'])
    weapons = list(dict.fromkeys(item['name'] for item in payload.get('selectedEquipment') or []
        if isinstance(item, dict) and item.get('name') and (item.get('weaponGroup') or item.get('weaponCategory')
        or item.get('implementGroup') or item.get('equippedSlot') == 'implement')))
    implements = [item['name'] for item in payload.get('selectedEquipment') or []
                  if isinstance(item, dict) and item.get('name') and
                  (item.get('implementGroup') or item.get('equippedSlot') == 'implement')]
    if isinstance(stats.get('initiative'), int):
        rolls['Initiative'] = stats['initiative']
    return {'source': 'heroic4e', 'name': fields['name'], 'level': fields.get('level', 1),
            'race': fields.get('raceName', ''), 'class': fields.get('className', ''),
            'hp': stats['maxHp'], 'ac': defenses['ac'], 'fortitude': defenses.get('fortitude'),
            'reflex': defenses.get('reflex'), 'will': defenses.get('will'), 'speed': stats.get('speed'),
            'surges': stats.get('surgesPerDay'), 'surge_value': stats.get('surgeValue'),
            'main_weapon': next((i.get('name') for i in payload.get('selectedEquipment', []) if i.get('equippedSlot') == 'mainHand' and i.get('weaponGroup')), None),
            'saving_throw_bonus': stats.get('savingThrowBonus', 0), 'rolls': rolls, 'powers': powers, 'combat_equipment': weapons, 'implements': implements, 'system': 'DND4E',
            'import_note': 'Use Manage → Refresh to pull the latest public Heroic4e sheet.'}


def read_cards(ident, expected):
    from playwright.sync_api import sync_playwright, Error
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.goto(f'https://heroic4e.com/character/{ident}', wait_until='domcontentloaded', timeout=30000)
            page.wait_for_function("""names => {
                const cards = [...document.querySelectorAll('.power-card')];
                const ready = cards.filter(card =>
                    card.querySelector('.field-value')?.textContent.trim() ||
                    (card.querySelector('.power-card-usage')?.textContent.trim() === 'Feature' &&
                     !card.querySelector('.power-card-field')));
                const rendered = new Set(ready.map(card => card.querySelector('.power-card-name')?.textContent.trim()));
                return ready.length > 0 && names.every(name => rendered.has(name)) &&
                    (!cards.some(card => [...card.querySelectorAll('.field-label')].some(
                        label => label.textContent.trim() === 'Attack:')) ||
                     cards.some(card => card.querySelector('.field-value--computed')));
            }""", arg=expected, timeout=30000)
            return page.locator('.power-card').evaluate_all("""cards => cards.map(card => ({
                name: card.querySelector('.power-card-name')?.textContent.trim(),
                details: card.innerText,
                fields: Object.fromEntries([...card.querySelectorAll('.power-card-field')].map(row => [
                    row.querySelector('.field-label')?.textContent.trim().replace(/:$/, ''),
                    row.querySelector('.field-value')?.textContent.trim() || ''
                ]))
            }))""")
    except Error as exc:
        raise ValueError('Heroic4e did not finish loading the calculated power cards. Please retry Refresh.') from exc


def apply_cards(sheet, cards):
    actions = {}
    for card in cards:
        fields = card['fields']
        name = card['name']
        if not name or not fields:
            continue
        action = {'details': card['details'][:4000]}
        attack = re.fullmatch(r'.*?\(([+-]?\d+)\) vs\.? (AC|Reflex|Fortitude|Will)', fields.get('Attack', ''), re.I)
        if attack:
            action['bonus'] = int(attack[1])
            action['defense'] = attack[2]
            damage = re.match(r'^(\d+d\d+(?:[+-]\d+)?)\b(?= (?:[a-z]+ )*damage\b)', fields.get('Hit', ''), re.I)
            if damage:
                action['damage'] = damage[1]
        actions[name] = action
    if not actions:
        raise ValueError('No calculated power cards were available. Please retry Refresh.')
    sheet['sheet_cards'] = actions
    return sheet


async def fetch_share(url, *, known_revision=None):
    if not API_KEY:
        raise ValueError('Heroic4e import is not configured (HEROIC4E_API_KEY is unset).')
    ident = share_id(url)
    if not ident:
        raise ValueError('Use a public Heroic4e /c/ share link.')
    endpoint = (f'https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/(default)'
                f'/documents/characters/{ident}?key={API_KEY}')
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            async with session.get(endpoint, allow_redirects=False) as response:
                if response.status == 404:
                    raise ValueError('This Heroic4e character is private or unavailable.')
                if response.status != 200:
                    raise ValueError('The public Heroic4e character service is unavailable. Please try again later.')
                document = json.loads(await response.text())
    except (aiohttp.ClientError, json.JSONDecodeError):
        raise ValueError('The public Heroic4e character service could not be reached. Please try again.') from None
    sheet = normalize_document(document)
    revision = document.get('updateTime')
    if revision and revision == known_revision:
        return None
    sheet['heroic_revision'] = revision
    return apply_cards(sheet, await asyncio.to_thread(read_cards, ident, [p['name'] for p in sheet['powers']]))
