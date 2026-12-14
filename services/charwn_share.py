"""Read public CharWN shares through the same read-only RPC as its website."""
import asyncio
import copy
import json
import re
import time
from urllib.parse import urlsplit

import aiohttp
from services.charwn_import import convert_charwn

SITE = 'https://characterswithoutnumber.app'
API = 'https://cptchuquhnolarbvkqhd.supabase.co/rest/v1/rpc/get_shared_character'
# Public browser assets, not account credentials. Fail closed if their format changes.
CLIENT_ASSET = SITE + '/_app/immutable/chunks/Dkyb-JiS.js'
EQUIPMENT_ASSET = SITE + '/_app/immutable/chunks/QegXFa9x.js'
_cache = None


def share_id(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != 'characterswithoutnumber.app':
        return None
    match = re.fullmatch(r'/c/([a-z0-9]{12})/?', parsed.path)
    return match[1] if match else None


async def bounded_text(response):
    if response.status != 200:
        raise ValueError('The public character service is unavailable. Please try again later.')
    data = bytearray()
    async for part in response.content.iter_chunked(65536):
        data.extend(part)
        if len(data) > 2_000_000:
            raise ValueError('The character service response was too large.')
    return data.decode('utf-8')


def equipment_catalog(source):
    """Extract data fields only; never execute website JavaScript."""
    items = {}
    for block in source.split('{id:"')[1:]:
        item_id = block.split('"', 1)[0]
        if not item_id.startswith('wwn-'):
            continue
        fields = {key: re.search(r'\b' + key + r':"([^"\\]*)"', block)
                  for key in ('name', 'damage', 'attribute')}
        if all(fields.values()):
            items[item_id] = {key: value.group(1) for key, value in fields.items()}
            items[item_id]['melee'] = 'range:{' not in block or '"thrown"' in block
    return items


def normalize_share(raw, catalog):
    if not isinstance(raw, dict) or not isinstance(raw.get('name'), str) or not raw.get('gameSystem'):
        raise ValueError('The shared character has an unsupported data format.')
    result = convert_charwn(raw)
    result['charwn_source'] = copy.deepcopy(raw)
    notes = []
    # Keep every source field; derive combat buttons only where the rules are verified.
    if raw['gameSystem'] == 'wwn':
        foci = {f['focusId']: f.get('level', 1) for f in raw.get('foci', []) if isinstance(f, dict) and 'focusId' in f}
        arms = foci.get('wwn-armsmaster', 0)
        for inventory in raw.get('inventory', []):
            item = catalog.get(inventory.get('itemId'))
            if not item or inventory.get('location') != 'readied':
                continue
            attrs = item['attribute'].split('_or_')
            if not all(attr in result['attributes'] for attr in attrs):
                continue
            attr = max(result['attributes'][a] for a in attrs)
            skill = 'stab' if item['melee'] else 'shoot'
            rank = result['skills'].get(skill, -1)
            attack = int(raw['attackBonus']) + attr + (rank if rank >= 0 else -2)
            damage = attr
            if arms and item['melee']:
                damage += max(0, result['skills'].get('stab', -1))
                attack += int(arms >= 2)
            result['weapons'].append({'name': item['name'], 'to_hit': attack,
                'damage': f"{item['damage']}{damage:+d}"})
        if set(foci) - {'wwn-armsmaster', 'wwn-impervious-defense'}:
            notes.append('Other focus effects and situational bonuses are not included in weapon buttons.')
    if not result['weapons']:
        notes.append('Stats and skills imported; automatic weapon calculations for this equipment are not supported yet.')
    result['import_note'] = 'Paste the share link again to refresh. ' + ' '.join(notes)
    return result


async def fetch_share(url):
    global _cache
    ident = share_id(url)
    if not ident:
        raise ValueError('Use the public Characters Without Number /c/ share link.')
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
            if _cache is None or time.monotonic() - _cache[0] > 3600:
                async with session.get(CLIENT_ASSET, allow_redirects=False) as response:
                    source = await bounded_text(response)
                key = re.search(r'sb_publishable_[A-Za-z0-9_-]+', source)
                if not key:
                    raise ValueError('The character website changed its public reader. Import needs an update.')
                async with session.get(EQUIPMENT_ASSET, allow_redirects=False) as response:
                    catalog = equipment_catalog(await bounded_text(response))
                _cache = time.monotonic(), key.group(), catalog
            async with session.post(API, headers={'apikey': _cache[1]},
                    json={'p_share_id': ident}, allow_redirects=False) as response:
                data = json.loads(await bounded_text(response))
            if not isinstance(data, list) or not data:
                raise ValueError('This character is not publicly shared, or the share link has expired.')
            return normalize_share(data[0]['data'], _cache[2])
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise ValueError('The public character service could not be reached. Please try again.') from None
    except (KeyError, TypeError, json.JSONDecodeError):
        raise ValueError('The character website returned an unsupported data format.') from None
