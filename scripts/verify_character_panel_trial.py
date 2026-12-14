import sys, os, json, urllib.request, time, requests
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.secret_loader import load_project_env
load_project_env()
def get(path):
    response=requests.get('https://discord.com/api/v10'+path,headers={'Authorization':'Bot '+os.environ['DISCORD_TOKEN'], 'User-Agent':'DiscordBot (https://discord.com, 1.0)'},timeout=20)
    response.raise_for_status()
    return response.json()
app=get('/oauth2/applications/@me')['id']
commands=get('/applications/'+app+'/guilds/1437247431560400928/commands')
trial=[x for x in commands if x['name']=='characterpanel']
print(json.dumps({'test_command_registered':bool(trial),'options':[o['name'] for o in trial[0].get('options',[])] if trial else []}))
global_commands=get('/applications/'+app+'/commands')
print(json.dumps({'absent_from_global':not any(x['name']=='characterpanel' for x in global_commands)}))
p=Path(__file__).resolve().parents[1]/'data/bot-health.json'
health=json.loads(p.read_text())
print(json.dumps({'gateway_ready':health.get('ready'),'heartbeat_age_seconds':round(time.time()-health['updated_at'])}))
