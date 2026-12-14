"""Standalone accounts and isolated tabletop rooms; no Discord identity required."""
import asyncio
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from PIL import Image
from services.dice_service import DiceService


class StandaloneVTT:
    def __init__(self, service, path=None):
        self.service = service
        self.path = Path(path or Path(os.environ.get('DICEWITHOUTNUMBER_TEST_DIR', str(Path(__file__).resolve().parents[1] / 'data'))) / 'standalone.sqlite3')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.rates = defaultdict(deque)
        self.hash_slots = asyncio.Semaphore(4)
        with self.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, username TEXT UNIQUE, salt TEXT, password TEXT);
            CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY,user_id TEXT,expires REAL);
            CREATE TABLE IF NOT EXISTS games(id TEXT PRIMARY KEY,name TEXT,owner TEXT,code TEXT UNIQUE,state TEXT);
            CREATE TABLE IF NOT EXISTS members(game TEXT,user TEXT,PRIMARY KEY(game,user));
            ''')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def register(self, app):
        app.router.add_get('/play', self.page)
        app.router.add_route('*', '/api/vtt/{tail:.*}', self.dispatch)

    async def page(self, request):
        return web.FileResponse(Path(__file__).resolve().parents[1] / 'web' / 'play.html', headers={'Cache-Control':'no-store'})

    def throttle(self, key, limit=30):
        now = time.monotonic()
        if len(self.rates) > 10000:
            self.rates = defaultdict(deque, {k:v for k,v in self.rates.items() if v and now-v[-1]<60})
        q = self.rates[key]
        while q and now-q[0]>60: q.popleft()
        if len(q)>=limit: raise web.HTTPTooManyRequests(text='Please wait a minute and try again.')
        q.append(now)

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def user(self, request):
        token = request.cookies.get('dice_session', '')
        with self.db() as db:
            row = db.execute('SELECT u.id,u.username FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.hash=? AND s.expires>?', (self.digest(token),time.time())).fetchone()
        if not row: raise web.HTTPUnauthorized(text='Please sign in to your website account.')
        return dict(row)

    def game(self, room, user):
        with self.db() as db:
            row=db.execute('SELECT g.* FROM games g JOIN members m ON m.game=g.id WHERE g.id=? AND m.user=?',(room,user['id'])).fetchone()
        if not row: raise web.HTTPForbidden(text='Join this game first.')
        return dict(row)

    async def dispatch(self, request):
        try:
            if request.method not in {'GET','POST'}: raise web.HTTPMethodNotAllowed(request.method,['GET','POST'])
            if request.method=='POST':
                origin=request.headers.get('Origin')
                if origin and origin != self.service.public_base_url and origin != f'{request.scheme}://{request.host}':
                    raise web.HTTPForbidden(text='This request must come from the game website.')
            tail=request.match_info['tail']
            if tail in {'register','login'}: return await self.auth(request,tail)
            user=self.user(request)
            if tail=='me': return web.json_response({'user':user})
            if tail=='logout':
                if request.method!='POST': raise web.HTTPMethodNotAllowed(request.method,['POST'])
                with self.db() as db: db.execute('DELETE FROM sessions WHERE hash=?',(self.digest(request.cookies.get('dice_session','')),))
                result=web.json_response({'ok':True});result.del_cookie('dice_session',path='/');return result
            if tail=='games':
                if request.method=='GET':
                    with self.db() as db: rows=db.execute('SELECT g.id,g.name,g.owner,g.code FROM games g JOIN members m ON g.id=m.game WHERE m.user=? ORDER BY g.rowid DESC',(user['id'],)).fetchall()
                    return web.json_response({'games':[dict(r) for r in rows]})
                self.throttle('create:'+user['id'],5)
                body=await request.json();name=str(body.get('name','')).strip()[:80]
                if not name: raise web.HTTPBadRequest(text='Give your game a name.')
                room=secrets.token_hex(12);code=secrets.token_hex(5).upper()
                state={'combatants':[],'theme':body.get('theme','forest'),'grid_type':'square','drawings':[],'recent_chat':[]}
                if state['theme'] not in {'forest','cave','desert','starship','cyberpunk','lab','default'}: state['theme']='forest'
                with self.db() as db:
                    if db.execute('SELECT COUNT(*) FROM games WHERE owner=?',(user['id'],)).fetchone()[0]>=50: raise web.HTTPBadRequest(text='You already have 50 games.')
                    db.execute('INSERT INTO games VALUES(?,?,?,?,?)',(room,name,user['id'],code,json.dumps(state)))
                    db.execute('INSERT INTO members VALUES(?,?)',(room,user['id']))
                return web.json_response({'id':room})
            if tail=='join':
                if request.method!='POST': raise web.HTTPMethodNotAllowed(request.method,['POST'])
                self.throttle('join:'+user['id'],10)
                code=str((await request.json()).get('code','')).strip().upper()
                with self.db() as db:
                    row=db.execute('SELECT id FROM games WHERE code=?',(code,)).fetchone()
                    if not row: raise web.HTTPNotFound(text='Game code not found.')
                    db.execute('INSERT OR IGNORE INTO members VALUES(?,?)',(row['id'],user['id']))
                return web.json_response({'id':row['id']})
            if tail.startswith('table/'):
                parts=tail.split('/',2)
                if len(parts)!=3: raise web.HTTPNotFound()
                game=self.game(parts[1],user)
                return await self.table(request,user,game,parts[2])
            raise web.HTTPNotFound()
        except web.HTTPException as error:
            return web.json_response({'error':error.text},status=error.status)
        except (ValueError,KeyError,TypeError):
            return web.json_response({'error':'Please check the information you entered.'},status=400)

    async def auth(self, request, action):
        if request.method!='POST': raise web.HTTPMethodNotAllowed(request.method,['POST'])
        address=request.headers.get('X-Real-IP') if request.remote in {'127.0.0.1','::1'} else request.remote
        self.throttle('auth:'+str(address),15)
        body=await request.json();name=str(body.get('username','')).strip().lower();password=str(body.get('password',''))
        if not re.fullmatch(r'[a-z0-9_-]{3,32}',name) or not 10<=len(password)<=128:
            raise web.HTTPBadRequest(text='Use a username of 3–32 letters, numbers, _ or -, and a password of 10–128 characters.')
        with self.db() as db: row=db.execute('SELECT * FROM users WHERE username=?',(name,)).fetchone()
        salt=row['salt'] if row and action=='login' else secrets.token_hex(16)
        async with self.hash_slots:
            hashed=await asyncio.to_thread(lambda: hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex())
        if action=='register':
            uid=secrets.token_hex(16)
            try:
                with self.db() as db: db.execute('INSERT INTO users VALUES(?,?,?,?)',(uid,name,salt,hashed))
            except sqlite3.IntegrityError: raise web.HTTPConflict(text='That username is already taken.')
        else:
            if not row or not hmac.compare_digest(row['password'],hashed): raise web.HTTPUnauthorized(text='Username or password is incorrect.')
            uid=row['id']
        token=secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            db.execute('INSERT INTO sessions VALUES(?,?,?)',(self.digest(token),uid,time.time()+7*86400))
        response=web.json_response({'user':{'id':uid,'username':name}})
        response.set_cookie('dice_session',token,httponly=True,secure=True,samesite='Strict',max_age=7*86400,path='/')
        response.headers['Cache-Control']='no-store'
        return response

    @staticmethod
    def image_url(value):
        value=str(value or '')[:2048]
        if value and not (value.startswith('/static/assets/') or value.startswith('/api/vtt/table/') or value.startswith('https://')):
            raise web.HTTPBadRequest(text='Choose a bundled image, upload one, or use an HTTPS image link.')
        return value

    async def table(self, request,user,game,action):
        state=json.loads(game['state']);room=game['id'];owner=game['owner']==user['id']
        if action.startswith('voice/'):
            if request.method!='POST': raise web.HTTPMethodNotAllowed(request.method,['POST'])
            body=await request.json()
            # Do not trust client-supplied room or identity fields.
            body['guild_id']='standalone';body['channel_id']=room
            class VoiceRequest:
                async def json(self): return body
                def __getitem__(self,key):
                    return {'access_claims':{'user_id':'vtt:'+user['id']},'access_member':SimpleNamespace(display_name=user['username'])}[key]
            method=action.split('/')[1]
            if method not in {'join','poll','signal','leave'}: raise web.HTTPNotFound()
            return await getattr(self.service.table_voice,method)(VoiceRequest())
        if request.method=='GET':
            if action.startswith('tracker/'):
                state['active_channels']=[{'id':room,'name':game['name']}]
                state['current_channel_id']=room;state['game_name']=game['name'];state['join_code']=game['code'];state['is_owner']=owner
                if not owner:
                    for token in state['combatants']:
                        if token.get('hidden') and token.get('is_enemy'):
                            token['current_hp']=token['max_hp']=token['ac']=None
                return web.json_response(state,headers={'Cache-Control':'no-store'})
            if action.startswith('channels/'): return web.json_response({'channels':[{'id':room,'name':game['name']}]})
            if action.startswith('party/'): return web.json_response({'party':[]})
            if action.startswith('chat/'): return web.json_response({'messages':state['recent_chat']})
            if action.startswith('media/'):
                filename=action.split('/')[-1]
                if not re.fullmatch(r'[a-f0-9]{32}\.png',filename): raise web.HTTPNotFound()
                return web.FileResponse(self.path.parent/'vtt_uploads'/room/filename)
            raise web.HTTPNotFound()
        self.throttle('table:'+user['id'],120)
        if action=='upload':
            reader=await request.multipart();field=await reader.next()
            if not field or field.name!='file': raise web.HTTPBadRequest(text='Choose an image file.')
            content=bytearray()
            while chunk:=await field.read_chunk():
                content.extend(chunk)
                if len(content)>5*1024*1024: raise web.HTTPRequestEntityTooLarge(max_size=5*1024*1024,actual_size=len(content))
            target=self.path.parent/'vtt_uploads'/room;target.mkdir(parents=True,exist_ok=True)
            if sum(p.stat().st_size for p in target.glob('*.png'))>100*1024*1024: raise web.HTTPBadRequest(text='This game has reached its upload limit.')
            filename=secrets.token_hex(16)+'.png'
            def save_image():
                with Image.open(io.BytesIO(content)) as image:
                    if image.width*image.height>20000000: raise ValueError('Image too large')
                    image.thumbnail((2048,2048));image.convert('RGBA').save(target/filename)
            try: await asyncio.to_thread(save_image)
            except (OSError,ValueError,Image.DecompressionBombError): raise web.HTTPBadRequest(text='Use a valid image under 20 megapixels.')
            return web.json_response({'status':'ok','url':f'/api/vtt/table/{room}/media/{filename}'})
        body=await request.json()
        state=json.loads(self.game(room,user)['state'])
        if action=='character/import':
            from services.heroic4e_import import parse_dnd4e
            try: sheet=parse_dnd4e(body.get('xml'))
            except ValueError as error: raise web.HTTPBadRequest(text=str(error))
            token_id=body.get('token_id')
            if token_id is not None:
                token=next((t for t in state['combatants'] if str(t['id'])==str(token_id)),None)
                if not token: raise web.HTTPNotFound(text='Character not found.')
                if token.get('owner')!=user['id'] and not owner: raise web.HTTPForbidden(text='You can only update your own character.')
                token.update(name=sheet['name'],max_hp=sheet['hp'],ac=sheet['ac'],sheet=sheet)
                token['current_hp']=min(token['current_hp'],sheet['hp'])
            else:
                if len(state['combatants'])>=100: raise web.HTTPBadRequest(text='This table has reached 100 tokens.')
                token={'id':max([t['id'] for t in state['combatants']],default=0)+1,'name':sheet['name'],
                    'owner':user['id'],'max_hp':sheet['hp'],'current_hp':sheet['hp'],'ac':sheet['ac'],
                    'is_enemy':False,'hidden':False,'image_url':'','size':'1x1','x':None,'y':None,'sheet':sheet}
                state['combatants'].append(token)
            with self.db() as db: db.execute('UPDATE games SET state=? WHERE id=?',(json.dumps(state),room))
            return web.json_response({'status':'ok','id':token['id'],'name':sheet['name']})
        if action=='character/roll':
            token=next((t for t in state['combatants'] if str(t['id'])==str(body.get('token_id'))),None)
            if not token: raise web.HTTPNotFound(text='Character not found.')
            if token.get('owner')!=user['id'] and not owner: raise web.HTTPForbidden(text='You can only roll for your own character.')
            label=str(body.get('stat',''))
            bonus=token.get('sheet',{}).get('rolls',{}).get(label)
            if bonus is None: raise web.HTTPBadRequest(text='This roll is not present in the imported sheet.')
            expression=f'1d20{bonus:+d}'
            total,details,error,*_=DiceService().parse_and_roll(expression)
            if error: raise web.HTTPBadRequest(text=error)
            message=f"{token['name']} — {label}: {expression} → {total} ({details})"
            state['recent_chat']=(state['recent_chat']+[{'author':user['username'],'content':message,'timestamp':datetime.now(timezone.utc).isoformat()}])[-100:]
            with self.db() as db: db.execute('UPDATE games SET state=? WHERE id=?',(json.dumps(state),room))
            return web.json_response({'status':'ok','message':message})
        if action in {'theme','grid','paint/clear','paint'} and not owner: raise web.HTTPForbidden(text='Only the game creator can change the map.')
        if action=='theme':
            theme=str(body.get('theme','default'))
            if theme in {'default','forest','cave','desert','starship','cyberpunk','alien','lab'}: state.update(theme=theme,background_url=None)
            else: state.update(theme='custom',background_url=self.image_url(theme))
        elif action=='grid':
            state['grid_type']='hex' if body.get('grid_type')=='hex' else 'square'
        elif action=='paint/clear': state['drawings']=[]
        elif action=='paint':
            x,y=int(body['x']),int(body['y'])
            if not 0<=x<100 or not 0<=y<100: raise web.HTTPBadRequest()
            state['drawings']=[d for d in state.get('drawings',[]) if (d['x'],d['y'])!=(x,y)]
            if body.get('action')!='erase': state['drawings'].append({'x':x,'y':y,'color':body.get('color','red') if body.get('color') in {'red','green','blue','purple'} else 'red'})
        elif action=='token/add':
            count=min(10,max(1,int(body.get('count',1))))
            if len(state['combatants'])+count>100: raise web.HTTPBadRequest(text='This table has reached 100 tokens.')
            first=max([t['id'] for t in state['combatants']],default=0)+1
            for index in range(count):
                state['combatants'].append({'id':first+index,'name':str(body.get('name','Character'))[:80],
                    'owner':user['id'],'max_hp':int(body.get('max_hp',10)),'current_hp':int(body.get('current_hp',10)),
                    'ac':int(body.get('ac',10)),'is_enemy':bool(body.get('is_enemy')) if owner else False,
                    'hidden':False,'image_url':self.image_url(body.get('image_url')),'size':body.get('size') if body.get('size') in {'1x1','2x2','3x3','4x4'} else '1x1','x':None,'y':None})
        elif action in {'move','token/update','token/remove'}:
            token=next((t for t in state['combatants'] if str(t['id'])==str(body.get('id'))),None)
            if not token: raise web.HTTPNotFound(text='Token not found.')
            if not owner and token.get('owner')!=user['id']: raise web.HTTPForbidden(text='You can only change your own character.')
            if action=='token/remove': state['combatants'].remove(token)
            elif action=='move':
                for key in ('x','y'):
                    value=body.get(key)
                    if value is not None and not 0<=int(value)<100: raise web.HTTPBadRequest()
                    token[key]=int(value) if value is not None else None
            else:
                for key in ('max_hp','current_hp','ac'):
                    if key in body: token[key]=int(body[key])
                if 'name' in body: token['name']=str(body['name'])[:80]
                if 'image_url' in body: token['image_url']=self.image_url(body['image_url'])
                if body.get('size') in {'1x1','2x2','3x3','4x4'}: token['size']=body['size']
        elif action=='chat':
            text=str(body.get('message','')).strip()[:1000]
            if not text: raise web.HTTPBadRequest(text='Enter a message or /roll expression.')
            if text.lower().startswith(('/roll ','/d ')):
                expression=text.split(' ',1)[1][:120]
                if not re.fullmatch(r'[0-9dDkKhHlL+\-\s()*/.]+',expression): raise web.HTTPBadRequest(text='Use dice notation such as /roll 2d6+3.')
                total,details,error,*_=DiceService().parse_and_roll(expression)
                if error: raise web.HTTPBadRequest(text=error)
                text=f'{expression} → {total} ({details})'
            state['recent_chat']=(state['recent_chat']+[{'author':user['username'],'content':text,'timestamp':datetime.now(timezone.utc).isoformat()}])[-100:]
        elif action=='log': return web.json_response({'ok':True})
        else: raise web.HTTPNotFound()
        # No await in read/modify/write paths, so updates are serialized by the event loop.
        with self.db() as db: db.execute('UPDATE games SET state=? WHERE id=?',(json.dumps(state),room))
        return web.json_response({'status':'ok'})

