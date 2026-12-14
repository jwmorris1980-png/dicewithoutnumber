import sys, os, json, urllib.request, time, requests
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.secret_loader import load_project_env
load_project_env()
def get(path):
    response=requests.get('https://discord.com/api/v10'+path,headers={'Authorization':'Bot '+os.environ['DISCORD_TOKEN'], 'User-Agent':'DiscordBot (https://discord.com, 1.0)'},timeout=20)
    response.raise_for_status()
    return response.json()
channels=get('/guilds/1437247431560400928/channels')
for ch in channels:
    if ch.get('name')=='loros-test':
        print('CHANNEL', ch['id'])
        messages=get('/channels/'+ch['id']+'/messages?limit=10')
        for m in messages:
            if 'docs.google.com/spreadsheets/' in m.get('content',''):
                print(json.dumps({'content':m['content'],'author_id':m['author']['id']}))
