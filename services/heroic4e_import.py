"""Read user-provided Heroic4e/Character Builder exports without remote requests."""
import re
import xml.etree.ElementTree as ET


def parse_dnd4e(text):
    if not isinstance(text,str) or len(text)>500_000:
        raise ValueError('Choose a .dnd4e export under 500 KB.')
    if re.search(r'<!\s*(DOCTYPE|ENTITY)',text,re.I):
        raise ValueError('XML declarations with entities are not supported.')
    try: root=ET.fromstring(text)
    except ET.ParseError as error: raise ValueError('This is not a valid .dnd4e character export.') from error
    for node in root.iter(): node.tag=node.tag.split('}')[-1]
    sheet=root if root.tag=='CharacterSheet' else root.find('./CharacterSheet')
    if sheet is None: raise ValueError('No CharacterSheet found. Export the character as .dnd4e in Heroic4e.')
    def clean(value,limit=200): return str(value or '').strip()[:limit]
    name=clean(sheet.findtext('Details/name'),80)
    if not name: raise ValueError('The export does not contain a character name.')
    stats={}
    for stat in sheet.findall('StatBlock/Stat'):
        try: value=int(stat.get('value',''))
        except ValueError: continue
        if not -10000<=value<=10000: continue
        for alias in stat.findall('alias'): stats[clean(alias.get('name')).lower()]=value
    if stats.get('hit points',0)<1 or 'ac' not in stats:
        raise ValueError('The export needs calculated Hit Points and AC. Finish the character in Heroic4e and export again.')
    def rule(kind):
        return next((clean(n.get('name')) for n in sheet.findall('.//RulesElement') if n.get('type')==kind),'')
    powers=[]
    for power in sheet.findall('PowerStats/Power')[:100]:
        fields={clean(n.get('name')):clean(''.join(n.itertext()),4000) for n in power.findall('specific')[:30]}
        powers.append({'name':clean(power.get('name'),100),'fields':fields})
    rolls={}
    for label in ['Initiative','Acrobatics','Arcana','Athletics','Bluff','Diplomacy','Dungeoneering','Endurance','Heal','History','Insight','Intimidate','Nature','Perception','Religion','Stealth','Streetwise','Thievery']:
        if label.lower() in stats: rolls[label]=stats[label.lower()]
    for label in ['Strength','Constitution','Dexterity','Intelligence','Wisdom','Charisma']:
        if label.lower()+' modifier' in stats: rolls[label]=stats[label.lower()+' modifier']
    return {'source':'heroic4e','name':name,'level':stats.get('level',1),'race':rule('Race'),'class':rule('Class'),
            'hp':stats['hit points'],'ac':stats['ac'],'fortitude':stats.get('fortitude defense',stats.get('fortitude')),
            'reflex':stats.get('reflex defense',stats.get('reflex')),'will':stats.get('will defense',stats.get('will')),
            'speed':stats.get('speed'),'surges':stats.get('healing surges'),'surge_value':stats.get('healing surge value'),
            'rolls':rolls,'powers':powers}
