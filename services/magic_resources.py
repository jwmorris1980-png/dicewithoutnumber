"""WWN resource accounting, independent of random rolls and model answers.

Source: Kevin Crawford, WWN SRD v1.0 (CC0), sections 1.4.4, 1.5, 4.2-4.3.
Only verified free-core traditions are automated. Unknown builds fail closed.
"""
import copy
import hashlib
import json
from pathlib import Path

CATALOG = json.loads((Path(__file__).resolve().parent.parent / 'data/wwn_magic_resources.json').read_text(encoding='utf-8'))
CASTERS = {'high-mage', 'elementalist', 'necromancer'}
CORE = CASTERS | {'healer', 'vowed'}
FULL = [(1,1,3),(1,1,3),(2,2,4),(2,2,5),(3,3,6),(3,3,7),(4,4,8),(4,4,9),(5,5,10),(5,6,12)]
PARTIAL = [(1,1,2),(1,1,3),(1,1,3),(1,2,4),(2,2,5),(2,3,6),(2,3,7),(2,3,7),(3,4,8),(3,4,9)]
DUAL = [(1,1,3),(1,1,4),(1,2,5),(2,2,6),(2,2,8),(2,3,9),(3,3,10),(3,4,12),(3,4,13),(4,5,15)]


def profile(character):
    if character.get('system', '').upper() != 'WWN':
        raise ValueError('This magic tracker is for Worlds Without Number. Other games use different rules.')
    raw = character.get('charwn_source', character)
    cls = raw.get('classId', character.get('class'))
    if cls not in {'wwn-mage','wwn-warrior-mage','wwn-expert-mage','wwn-mage-mage'}:
        raise ValueError('No verified standard WWN mage build is imported. Heroic and other builds are not automated yet.')
    level = raw.get('level')
    if type(level) is not int or not 1 <= level <= 10:
        raise ValueError('Import a character level from 1 to 10 first.')
    traditions = [raw.get(k) for k in ['wwnTraditionId','wwnSecondTraditionId'] if raw.get(k)]
    if len(traditions) != (2 if cls == 'wwn-mage-mage' else 1) or len(set(traditions)) != len(traditions) or not set(traditions) <= CORE or raw.get('wwnThirdTraditionId'):
        raise ValueError('Import valid traditions first. Automatic tracking currently covers High Mage, Elementalist, Necromancer, Healer and Vowed.')
    if cls == 'wwn-mage' and not set(traditions) <= CASTERS:
        raise ValueError('Healer and Vowed are partial-only traditions; check the imported class.')
    attrs = character.get('attributes', {})
    skills = character.get('skills', {})
    if not all(type(attrs.get(k)) is int for k in ['intelligence','charisma']):
        raise ValueError('The sheet needs normalized attribute modifiers before tracking magic.')
    pools = {}
    initial = {}
    for i, tradition in enumerate(traditions):
        skill = 'heal' if tradition == 'healer' else raw.get('wwnOrderSkillId') if tradition == 'vowed' else 'magic'
        if skill not in skills or type(skills[skill]) is not int or skills[skill] < 0:
            raise ValueError(f'Import the trained {skill or "Vowed order"} skill before using {tradition}.')
        modifier = max(attrs.values()) if tradition == 'vowed' else max(attrs['intelligence'], attrs['charisma'])
        base = int(cls == 'wwn-mage' and tradition in CASTERS)
        pools[tradition] = max(0 if base else 1, base + skills[skill] + modifier)
        suffix = 'wwn' if i == 0 else 'wwnSecond'
        recorded_max = raw.get(suffix+'EffortMax')
        current = raw.get(suffix+'EffortCurrent', recorded_max)
        if recorded_max is not None and recorded_max != pools[tradition]:
            raise ValueError(f'{tradition} Effort differs from the standard rules. Review its focus or house-rule adjustments before automation.')
        initial[tradition] = max(0, recorded_max-current) if type(recorded_max) is int and type(current) is int else 0
    caster_count = len(set(traditions) & CASTERS)
    max_level, casts, prepared_max = (DUAL if caster_count == 2 else FULL if cls == 'wwn-mage' else PARTIAL)[level-1] if caster_count else (0,0,0)
    known = set(raw.get('wwnSpells', []))
    prepared = list(dict.fromkeys(raw.get('wwnPreparedSpells', [])))
    spells = {}
    problems = []
    for ident in prepared:
        spell = CATALOG['spells'].get(ident)
        if ident not in known or not spell or spell['level'] > max_level or (spell['tradition'] != 'high-magic' and spell['tradition'] not in traditions):
            problems.append('An imported prepared spell is unknown, too high-level, or outside your traditions.')
        else:
            spells[ident] = spell
    if len(prepared) > prepared_max:
        problems.append('Too many spells prepared for this class and level.')
    if problems:
        spells = {}  # Never silently authorize an invalid preparation list.
    owned = set(raw.get('wwnArts', []))
    arts = {}
    for ident, definition in CATALOG['arts'].items():
        if definition['tradition'] not in traditions or definition['min_level'] > level:
            continue
        if ident not in owned and not definition['isBasic']:
            continue
        art = copy.deepcopy(definition)
        if ident == 'art-heal-purge-ailment' and level >= 7:
            art['duration'] = 'scene'
        if ident == 'art-heal-healing-touch' and 'art-heal-facile-healer' in owned:
            art['cost'] = 0
        if ident == 'art-vow-revivifying-breath' and character.get('hp', 1) <= 0:
            art['cost'] = 'all'
        arts[ident] = art
    result = dict(level=level,pools=pools,initial=initial,casts=casts,prepared_max=prepared_max,
                  spells=spells,arts=arts,problems=problems,initial_casts=raw.get('wwnCastingsUsed',0))
    result['signature'] = hashlib.sha256(json.dumps(result,sort_keys=True).encode()).hexdigest()
    return result


def initial_state(p):
    return dict(revision=0,casts=max(0,int(p['initial_casts'] or 0)),commitments=[
        dict(id='imported',pool=k,cost=v,duration='day') for k,v in p['initial'].items() if v],
        scene_used=[],day_used=[],active=[],history=[],seen=[],last_cast=None,hung=None)


def remaining(state, p, pool):
    return max(0,p['pools'][pool]-sum(c['cost'] for c in state['commitments'] if c['pool']==pool))


class MagicResources:
    def __init__(self, db):
        self.db = db

    def key(self, name):
        return 'magic_resources:'+name

    def read(self, user_id, name):
        char = self.db.get_character(user_id,name)
        if not char:
            raise ValueError('Character removed. Open /panel again.')
        p = profile(char)
        stored = self.db.get_setting(f'user:{user_id}',self.key(name))
        return p,json.loads(stored) if stored else initial_state(p)

    def change(self, user_id, name, revision, signature, action, ident, interaction_id):
        # Serialize all panels/channels against one account+character ledger.
        with self.db._get_connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT data, system FROM characters WHERE user_id=? AND character_name=?',(str(user_id),name)).fetchone()
            if not row:
                raise ValueError('Character removed. Open /panel again.')
            char = json.loads(row[0])
            char['system'] = row[1]
            p = profile(char)
            target,key=f'user:{user_id}',self.key(name)
            row=conn.execute('SELECT setting_value FROM settings WHERE target_id=? AND setting_key=?',(target,key)).fetchone()
            state=json.loads(row[0]) if row else initial_state(p)
            if str(interaction_id) in state['seen']:
                return 'Already recorded.'
            if revision != state['revision'] or signature != p['signature']:
                raise ValueError('The sheet or resources changed in another panel. Refresh Magic and try again.')
            before={k:copy.deepcopy(v) for k,v in state.items() if k not in {'history','seen','revision'}}
            if action == 'undo':
                if not state['history']:
                    raise ValueError('Nothing to undo.')
                state.update(state['history'].pop())
                message='Last resource change undone.'
            elif action in {'scene','rest'}:
                state['commitments']=[c for c in state['commitments'] if c['duration'] not in ({'scene','day'} if action=='rest' else {'scene'})]
                state['active']=[]
                state['scene_used']=[]
                state['last_cast']=None
                state['hung']=None
                if action=='rest':
                    state['casts']=0
                    state['day_used']=[]
                message='Rest recorded. Maintained powers still reserve Effort.' if action=='rest' else 'Scene ended. Day and maintained commitments stay spent.'
            elif action == 'release':
                if not state.get('hung'):
                    raise ValueError('No spell is held with Hang Sorcery.')
                message='Released the held spell. Its casting and scene Effort stay spent; resolve its targets and effects with the GM.'
                state['hung']=None
            elif action in {'cast','hang'}:
                if state.get('hung'):
                    raise ValueError('Release your held spell before casting another spell.')
                spell=p['spells'].get(ident)
                if not spell:
                    raise ValueError('This spell is not valid and prepared on your saved sheet.')
                if state['casts']>=p['casts']:
                    raise ValueError('No daily castings left. A spell does not spend Effort instead.')
                if action=='hang':
                    if 'art-hm-hang-sorcery' not in p['arts']:
                        raise ValueError('Hang Sorcery is not a learned art on your sheet.')
                    if remaining(state,p,'high-mage')<1:
                        raise ValueError('Not enough High Mage Effort to hang the spell.')
                    state['commitments'].append(dict(id='art-hm-hang-sorcery',pool='high-mage',cost=1,duration='scene'))
                    state['hung']=ident
                state['casts']+=1
                state['last_cast']=ident
                message=f"{'Held' if action=='hang' else 'Cast'} {spell['name']}. One daily casting spent. Resolve its effects with the GM."
            elif action == 'art':
                art=p['arts'].get(ident)
                if not art:
                    raise ValueError('This art is not available to your tradition, known arts, and level.')
                if art.get('unsupported'):
                    raise ValueError(art['unsupported'])
                held=next((c for c in state['commitments'] if c['id']==ident and c['duration']=='duration'),None)
                if held:
                    state['commitments'].remove(held)
                    message=f"Ended {art['name']}; its Effort is free."
                elif ident in state['active']:
                    message=f"{art['name']} is already active this scene; no additional Effort spent. Resolve each use and any System Strain with the GM."
                else:
                    limit=art.get('limit')
                    if limit and ident in state[limit+'_used']:
                        raise ValueError(f"{art['name']} has already been used this {limit}.")
                    pool=art['tradition']
                    available=remaining(state,p,pool)
                    cost=available if art['cost']=='all' else art['cost']
                    if art['cost']=='all' and available<1 or cost>available:
                        raise ValueError(f'Not enough {pool} Effort.')
                    if art.get('casting_cost') and state['casts']>=p['casts']:
                        raise ValueError('No daily casting left for this art.')
                    if art.get('refund') and state['last_cast'] is None:
                        raise ValueError('Record the spell casting first; Retain Sorcery can refund only a just-recorded spell.')
                    if cost:
                        state['commitments'].append(dict(id=ident,pool=pool,cost=cost,duration=art['duration']))
                    state['casts']+=art.get('casting_cost',0)
                    if art.get('refund'):
                        state['casts']-=1
                        state['last_cast']=None
                    if limit:state[limit+'_used'].append(ident)
                    if art.get('active'):state['active'].append(ident)
                    message=f"Used {art['name']}. {cost} Effort committed ({art['duration']}). Resolve targets, timing and effects with the GM."
            else:
                raise ValueError('Unknown magic action.')
            if action!='undo':state['history']=(state['history']+[before])[-20:]
            state['revision']+=1
            state['seen']=(state['seen']+[str(interaction_id)])[-100:]
            conn.execute('INSERT OR REPLACE INTO settings (target_id,setting_key,setting_value) VALUES (?,?,?)',(target,key,json.dumps(state)))
            return message
