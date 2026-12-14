from aiohttp import web
import discord
import json
import os
import asyncio
import logging
import re
import io
import secrets
import base64
import hashlib
import hmac
import time
import urllib.parse
import ipaddress
import socket
import aiohttp
from services.secret_loader import get_secret_path
from PIL import Image, UnidentifiedImageError
try:
    from ai_service import sanitize_storyteller_response
except ImportError:
    def sanitize_storyteller_response(response):
        return str(response or "").strip()

logger = logging.getLogger('web_service')
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "1478115953681367090")

class WebService:
    def __init__(self, bot, port=8080):
        self.bot = bot
        self.port = port
        self._signing_key = self._load_or_create_signing_key()
        self.public_base_url = os.getenv(
            "DICE_WEB_BASE_URL", "https://dicewithoutnumber.duckdns.org"
        ).rstrip("/")
        self.app = web.Application(
            client_max_size=8 * 1024 * 1024,
            middlewares=[self._access_token_middleware],
        )
        self.runner = None
        self._pending_map_editors = {}
        
        from services.table_voice import TableVoice
        self.table_voice = TableVoice()
        self.table_voice.register(self.app)
        from services.standalone_vtt import StandaloneVTT
        self.standalone = StandaloneVTT(self)
        self.standalone.register(self.app)

        # Setup routes
        self.app.router.add_get('/', self.handle_index)
        self.app.router.add_get('/terms', self.handle_terms)
        self.app.router.add_get('/privacy', self.handle_privacy)
        self.app.router.add_get('/map', self.handle_map)
        self.app.router.add_get('/map-editor', self.handle_map_editor)
        self.app.router.add_get('/api/map-image-proxy', self.handle_map_image_proxy)
        self.app.router.add_get('/api/map-editor-state', self.handle_map_editor_state_get)
        self.app.router.add_post('/api/map-editor-state', self.handle_map_editor_state_save)
        self.app.router.add_post('/api/map-editor-snapshot', self.handle_map_editor_snapshot)
        self.app.router.add_post('/api/map-editor-share', self.handle_map_editor_share)
        self.app.router.add_get('/storyteller', self.handle_storyteller)
        self.app.router.add_post('/api/ai/storytell', self.handle_ai_storytell)
        self.app.router.add_get('/voice', self.handle_voice)
        self.app.router.add_get('/api/tracker/{guild_id}', self.handle_get_tracker)
        self.app.router.add_get('/api/party/{guild_id}', self.handle_get_party)
        self.app.router.add_post('/api/move', self.handle_move)
        # Serve static assets
        assets_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'web', 'assets')
        if os.path.exists(assets_dir):
            self.app.router.add_static('/assets/', assets_dir)
        self.app.router.add_post('/api/paint', self.handle_paint)
        self.app.router.add_post('/api/paint/clear', self.handle_paint_clear)
        self.app.router.add_post('/api/theme', self.handle_theme)
        self.app.router.add_post('/api/upload', self.handle_upload)
        self.app.router.add_post('/api/chat', self.handle_chat_post)
        self.app.router.add_get('/api/chat/{guild_id}', self.handle_chat_get)
        self.app.router.add_get('/api/channels/{guild_id}', self.handle_channels_get)
        
        self.app.router.add_post('/api/token/add', self.handle_add_token)
        self.app.router.add_post('/api/token/update', self.handle_update_token)
        self.app.router.add_post('/api/token/remove', self.handle_remove_token)
        
        # Add static route for custom maps
        self.maps_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'maps')
        if not os.path.exists(self.maps_dir):
            os.makedirs(self.maps_dir, exist_ok=True)
        self.app.router.add_static('/api/maps/', self.maps_dir)
        self.app.router.add_post('/api/log', self.handle_client_log)
        
        self.web_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'web')
        # Add static route for website assets (images, etc)
        self.app.router.add_static('/static/', self.web_dir)
        
        # Settings API
        self.app.router.add_get('/api/settings', self.handle_get_settings)
        self.app.router.add_post('/api/settings', self.handle_save_settings)
        
        # Load settings
        self.settings_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'settings.json')
        self.settings = self._load_settings()

    @staticmethod
    def _load_or_create_signing_key():
        configured_key = os.getenv("DICE_WEB_SIGNING_KEY", "").strip()
        if configured_key:
            return configured_key.encode("utf-8")
        key_path = get_secret_path("web_signing_key.txt", "DICE_WEB_SIGNING_KEY_FILE")
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if key_path.is_file():
            existing = key_path.read_text(encoding="utf-8").strip()
            if existing:
                return existing.encode("utf-8")
        generated = secrets.token_urlsafe(48)
        key_path.write_text(generated, encoding="utf-8")
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
        logger.info("Generated persistent web signing key at %s", key_path)
        return generated.encode("utf-8")

    def issue_access_token(self, guild_id, channel_id, user_id, *, can_manage=False, lifetime=7200):
        claims = {
            "user_id": str(user_id),
            "exp": int(time.time()) + int(lifetime),
        }
        payload = base64.urlsafe_b64encode(
            json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).rstrip(b"=")
        signature = hmac.new(self._signing_key, payload, hashlib.sha256).digest()
        encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=")
        return f"{payload.decode('ascii')}.{encoded_signature.decode('ascii')}"

    def verify_access_token(self, token):
        try:
            payload, encoded_signature = token.split(".", 1)
            payload_bytes = payload.encode("ascii")
            supplied = base64.urlsafe_b64decode(encoded_signature + "=" * (-len(encoded_signature) % 4))
            expected = hmac.new(self._signing_key, payload_bytes, hashlib.sha256).digest()
            if not hmac.compare_digest(supplied, expected):
                return None
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            if int(claims.get("exp", 0)) <= int(time.time()):
                return None
            if not claims.get("user_id"):
                return None
            return claims
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return None

    def build_map_url(self, guild_id, channel_id, user_id, *, can_manage=False):
        token = self.issue_access_token(
            guild_id, channel_id, user_id, can_manage=can_manage
        )
        query = urllib.parse.urlencode({
            "guild_id": str(guild_id),
            "channel_id": str(channel_id),
        })
        return f"{self.public_base_url}/map?{query}#access_token={urllib.parse.quote(token)}"

    def queue_map_editor(self, guild_id, channel_id, image_url):
        data = self.bot.db.get_tracker(int(guild_id), str(channel_id)) or {
            "combatants": [], "current_turn_index": -1
        }
        existing = data.get("quick_map_editor")
        if (
            isinstance(existing, dict)
            and existing.get("image_url") == str(image_url)
            and existing.get("expires", 0) > time.time()
        ):
            session = existing
            session["expires"] = time.time() + 86400
        else:
            session = {
                "image_url": str(image_url),
                "tokens": [],
                "strokes": [],
                "revision": 0,
                "secret": secrets.token_urlsafe(24),
                "expires": time.time() + 86400,
            }
            data["quick_map_editor"] = session
        self._pending_map_editors[(str(guild_id), str(channel_id))] = session
        self.bot.db.save_tracker(int(guild_id), data, str(channel_id))

    @web.middleware
    async def _access_token_middleware(self, request, handler):
        path = request.path
        if path.startswith("/api/vtt/"):
            return await handler(request)  # StandaloneVTT enforces its own session and membership checks.
        if not path.startswith("/api/"):
            return await handler(request)
        if request.method == "GET" and (
            path in {
                "/api/settings", "/api/map-image-proxy", "/api/map-editor-state"
            } or path.startswith("/api/maps/")
        ):
            return await handler(request)
        if request.method == "POST" and path in {"/api/ai/storytell", "/api/map-editor-state", "/api/map-editor-snapshot", "/api/map-editor-share"}:
            return await handler(request)

        authorization = request.headers.get("Authorization", "")
        token = authorization[7:].strip() if authorization.startswith("Bearer ") else request.query.get("access_token", "")
        claims = self.verify_access_token(token)
        if not claims:
            return web.json_response({"error": "A valid Discord-issued access token is required."}, status=401)

        guild_id = request.match_info.get("guild_id") or request.query.get("guild_id") or request.headers.get("X-Dice-Guild-Id")
        channel_id = request.query.get("channel_id") or request.headers.get("X-Dice-Channel-Id")
        body = None
        if request.can_read_body and request.content_type == "application/json":
            try:
                body = await request.json()
            except (json.JSONDecodeError, ValueError):
                body = None
        if isinstance(body, dict):
            guild_id = body.get("guild_id", guild_id)
            channel_id = body.get("channel_id", channel_id)

        if guild_id is None or channel_id is None:
            return web.json_response({"error": "A server and channel are required."}, status=400)
        guild = self.bot.get_guild(int(guild_id))
        member = guild.get_member(int(claims["user_id"])) if guild else None
        if guild and not member:
            try:
                member = await guild.fetch_member(int(claims["user_id"]))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None
        if not guild or not member:
            return web.json_response({"error": "You are not a member of this server."}, status=403)
        channel = guild.get_channel(int(channel_id))
        if not channel or not channel.permissions_for(member).view_channel:
            return web.json_response({"error": "You cannot access this channel."}, status=403)
        can_manage = self._member_can_manage(guild, channel, member)
        privileged_paths = {
            "/api/paint/clear", "/api/theme", "/api/upload", "/api/settings",
            "/api/token/add", "/api/token/update", "/api/token/remove",
        }
        if request.method != "GET" and path in privileged_paths and not can_manage:
            return web.json_response({"error": "GM permission is required for this operation."}, status=403)
        if request.method != "GET" and path == "/api/settings":
            if not isinstance(body, dict) or not body.get("guild_id"):
                return web.json_response({"error": "Global settings cannot be changed through the public web API."}, status=403)
        request["access_claims"] = claims
        request["access_member"] = member
        return await handler(request)

    def _member_can_manage(self, guild, channel, member):
        permissions = getattr(member, "guild_permissions", None)
        if permissions and (permissions.administrator or permissions.manage_guild):
            return True
        campaign = self.bot.db.get_campaign(guild.id)
        if campaign and str(campaign.get("gm_id")) == str(member.id):
            return True
        gm_role_id = self.bot.db.get_setting(channel.id, "gm_role")
        if gm_role_id:
            role = guild.get_role(int(gm_role_id))
            if role and role in getattr(member, "roles", []):
                return True
        return False

    def _load_settings(self):
        default_settings = {"global": {"app_name": "DICEwithoutNumber", "theme": "dark"}, "servers": {}}
        if os.path.exists(self.settings_path):
            try:
                with open(self.settings_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    # Backward compatibility for old structure
                    if "global" not in data:
                        return {
                            "global": {
                                "app_name": data.get("app_name", "DICEwithoutNumber"),
                                "theme": data.get("theme", "dark")
                            },
                            "servers": {}
                        }
                    return data
            except:
                return default_settings
        return default_settings

    def _save_settings(self):
        try:
            with open(self.settings_path, 'w', encoding='utf-8') as f:
                json.dump(self.settings, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save settings: {e}")

    async def handle_get_settings(self, request):
        guild_id = request.query.get('guild_id')
        
        # Merge global with server-specific if guild_id provided
        base = self.settings.get("global", {}).copy()
        if guild_id and guild_id in self.settings.get("servers", {}):
            server_overrides = self.settings["servers"][guild_id]
            base.update(server_overrides)
            
        return web.json_response(base)

    async def handle_save_settings(self, request):
        try:
            body = await request.json()
            guild_id = body.get('guild_id') # Optional: for server-specific branding
            
            target = self.settings["global"]
            if guild_id:
                if guild_id not in self.settings["servers"]:
                    self.settings["servers"][guild_id] = {}
                target = self.settings["servers"][guild_id]

            if 'app_name' in body:
                target['app_name'] = body['app_name']
                # Sync Discord identity in background
                asyncio.create_task(self.bot.sync_identity())
            if 'theme' in body:
                target['theme'] = body['theme']
            if 'voice_mode_enabled' in body:
                target['voice_mode_enabled'] = body['voice_mode_enabled']
            
            self._save_settings()
            return web.json_response({"status": "ok", "settings": target})
        except Exception as e:
            logger.error(f"Error saving settings: {e}", exc_info=True)
            return web.json_response({"error": str(e)}, status=400)

    async def handle_index(self, request):
        # Auto-detect Discord Activity launch and serve map directly
        if any(k in request.query for k in ['instance_id', 'frame_id', 'guild_id']):
            key = (str(request.query.get('guild_id', '')), str(request.query.get('channel_id', '')))
            pending = self._pending_map_editors.get(key)
            if not pending and all(key):
                tracker = self.bot.db.get_tracker(int(key[0]), key[1]) or {}
                pending = tracker.get('quick_map_editor')
            if pending and pending.get('expires', 0) > time.time():
                request['editor_image_url'] = pending.get('image_url', '')
                request['editor_session'] = {
                    'guild_id': key[0], 'channel_id': key[1], 'secret': pending.get('secret', '')
                }
                return await self.handle_map_editor(request)
            return await self.handle_map(request)
            
        path = os.path.join(self.web_dir, 'index.html')
        if not os.path.exists(path):
            return await self.handle_map(request)
            
        with open(path, 'r', encoding='utf-8') as f:
            html = f.read()
        client_id = DISCORD_CLIENT_ID
        invite_url = f"https://discord.com/api/oauth2/authorize?client_id={client_id}&permissions=8&scope=bot%20applications.commands"
        html = html.replace('{{CLIENT_ID}}', client_id)
        html = html.replace('{{INVITE_URL}}', invite_url)
        return web.Response(text=html, content_type='text/html')

    async def _serve_legal_page(self, filename):
        path = os.path.join(self.web_dir, filename)
        if not os.path.exists(path):
            return web.Response(text="Page not found", status=404)
        with open(path, 'r', encoding='utf-8') as f:
            return web.Response(text=f.read(), content_type='text/html')

    async def handle_terms(self, request):
        return await self._serve_legal_page('terms.html')

    async def handle_privacy(self, request):
        return await self._serve_legal_page('privacy.html')

    async def handle_storyteller(self, request):
        path = os.path.join(self.web_dir, 'storyteller.html')
        if not os.path.exists(path):
            return web.Response(text="Storyteller page not found", status=404)
            
        with open(path, 'r', encoding='utf-8') as f:
            html = f.read()
        return web.Response(text=html, content_type='text/html')

    async def handle_ai_storytell(self, request):
        try:
            body = await request.json()
            prompt = str(body.get('prompt') or '').strip()
            if not prompt or len(prompt) > 4000:
                return web.json_response({'error': 'Prompt must be between 1 and 4000 characters.'}, status=400)
            instruction = (
                "You are a skilled tabletop RPG Storyteller. PLAYER ROLLS ONLY: Never roll dice for the player and never invent a reserved roll, modifier, total, difficulty, check result, or outcome. "
                "If a check is genuinely necessary, name the check and ask the player to roll it, then stop and wait for their reported total. Do not require checks for ordinary actions without meaningful risk or uncertainty. "
                "Never cite a rulebook, PDF, page number, or source unless exact verified source text was provided in this request. Do not invent rules or book numbers. "
                "Be concise, immersive, and respond to this player action: " + prompt
            )
            timeout = aiohttp.ClientTimeout(total=60, connect=5, sock_read=55)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post('http://127.0.0.1:11434/api/generate', json={
                    'model': os.getenv('LOCAL_AI_MODEL', 'qwen2.5:0.5b'), 'prompt': instruction, 'stream': False,
                    'options': {'num_predict': 500, 'temperature': 0.5},
                }) as response:
                    if response.status != 200:
                        return web.json_response({'error': 'Storyteller AI is unavailable.'}, status=503)
                    payload = await response.json()
            return web.json_response({'response': sanitize_storyteller_response(payload.get('response', ''))})
        except (json.JSONDecodeError, ValueError):
            return web.json_response({'error': 'Invalid request.'}, status=400)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            return web.json_response({'error': 'Storyteller AI is unavailable.'}, status=503)

    async def handle_voice(self, request):
        path = os.path.join(self.web_dir, 'voice.html')
        if not os.path.exists(path):
            return web.Response(text="Voice Remote not found", status=404)
            
        with open(path, 'r', encoding='utf-8') as f:
            html = f.read()
        return web.Response(text=html, content_type='text/html')

    async def handle_map(self, request):
        path = os.path.join(self.web_dir, 'map.html')
        with open(path, 'r', encoding='utf-8') as f:
            html = f.read()
        client_id = str(self.bot.user.id) if self.bot.user else "0"
        html = html.replace('{{CLIENT_ID}}', client_id)
        
        headers = {
            'Cache-Control': 'no-cache, no-store, must-revalidate',
            'Pragma': 'no-cache',
            'Expires': '0'
        }
        return web.Response(text=html, content_type='text/html', headers=headers)

    async def handle_map_editor(self, request):
        path = os.path.join(self.web_dir, 'map_editor.html')
        if not os.path.exists(path):
            return web.Response(text="Map editor not found", status=404)
        with open(path, 'r', encoding='utf-8') as f:
            html = f.read()
        initial_image = request.get('editor_image_url', '')
        html = html.replace(
            '{{INITIAL_MAP_IMAGE_JSON}}',
            json.dumps(initial_image).replace('</', '<\\/'),
        )
        html = html.replace(
            '{{EDITOR_SESSION_JSON}}',
            json.dumps(request.get('editor_session', {})).replace('</', '<\\/'),
        )
        return web.Response(
            text=html,
            content_type='text/html',
            headers={'Cache-Control': 'no-cache, no-store, must-revalidate'},
        )

    @staticmethod
    async def _public_image_url(url):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
            return False
        try:
            addresses = await asyncio.get_running_loop().run_in_executor(
                None, lambda: socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
            )
        except socket.gaierror:
            return False
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if not ip.is_global:
                return False
        return True

    async def handle_map_image_proxy(self, request):
        """Fetch a public image onto our origin so canvas copy/export is reliable."""
        current_url = request.query.get('url', '').strip()
        if not await self._public_image_url(current_url):
            return web.json_response({'error': 'Invalid public image URL.'}, status=400)
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                for _ in range(4):
                    async with session.get(current_url, allow_redirects=False) as response:
                        if response.status in {301, 302, 303, 307, 308}:
                            redirected = urllib.parse.urljoin(current_url, response.headers.get('Location', ''))
                            if not await self._public_image_url(redirected):
                                return web.json_response({'error': 'Unsafe image redirect.'}, status=400)
                            current_url = redirected
                            continue
                        if response.status != 200:
                            return web.json_response({'error': 'Image could not be loaded.'}, status=502)
                        content_type = response.headers.get('Content-Type', '').split(';', 1)[0].lower()
                        if content_type not in {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}:
                            return web.json_response({'error': 'URL is not a supported image.'}, status=415)
                        max_bytes = 12 * 1024 * 1024
                        chunks = []
                        total_bytes = 0
                        async for chunk in response.content.iter_chunked(64 * 1024):
                            total_bytes += len(chunk)
                            if total_bytes > max_bytes:
                                return web.json_response({'error': 'Image is too large.'}, status=413)
                            chunks.append(chunk)
                        body = b''.join(chunks)
                        try:
                            with Image.open(io.BytesIO(body)) as image:
                                image.verify()
                        except (UnidentifiedImageError, OSError):
                            return web.json_response({'error': 'Invalid image data.'}, status=415)
                        return web.Response(
                            body=body,
                            content_type=content_type,
                            headers={'Cache-Control': 'public, max-age=3600'},
                        )
                return web.json_response({'error': 'Too many image redirects.'}, status=502)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return web.json_response({'error': 'Image fetch failed.'}, status=502)

    def _quick_editor_session(self, guild_id, channel_id, secret):
        try:
            data = self.bot.db.get_tracker(int(guild_id), str(channel_id)) or {}
        except (TypeError, ValueError):
            return None, None
        session = data.get('quick_map_editor')
        if (
            not isinstance(session, dict)
            or not secret
            or not secrets.compare_digest(str(session.get('secret', '')), str(secret))
            or session.get('expires', 0) <= time.time()
        ):
            return None, None
        return data, session

    async def handle_map_editor_state_get(self, request):
        data, session = self._quick_editor_session(
            request.query.get('guild_id'), request.query.get('channel_id'), request.query.get('secret')
        )
        if not session:
            return web.json_response({'error': 'Shared map session not found.'}, status=404)
        return web.json_response({
            'image_url': session.get('image_url', ''),
            'characters': session.get('characters', {}),
            'tokens': session.get('tokens', []),
            'strokes': session.get('strokes', []),
            'revision': int(session.get('revision', 0)),
        })

    async def handle_map_editor_state_save(self, request):
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response({'error': 'Invalid editor state.'}, status=400)
        data, session = self._quick_editor_session(
            body.get('guild_id'), body.get('channel_id'), body.get('secret')
        )
        if not session:
            return web.json_response({'error': 'Shared map session not found.'}, status=404)
        tokens = body.get('tokens', [])
        strokes = body.get('strokes', [])
        if not isinstance(tokens, list) or not isinstance(strokes, list) or len(tokens) > 100 or len(strokes) > 500:
            return web.json_response({'error': 'Shared map state is too large.'}, status=413)
        point_count = sum(len(item.get('points', [])) for item in strokes if isinstance(item, dict))
        if point_count > 20000:
            return web.json_response({'error': 'Drawing contains too many points.'}, status=413)
        session['tokens'] = tokens
        session['strokes'] = strokes
        session['revision'] = int(session.get('revision', 0)) + 1
        session['expires'] = time.time() + 86400
        self.bot.db.save_tracker(int(body['guild_id']), data, str(body['channel_id']))
        return web.json_response({'status': 'saved', 'revision': session['revision']})

    def map_editor_snapshot_path(self, guild_id, channel_id):
        directory = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'map_snapshots')
        os.makedirs(directory, exist_ok=True)
        return os.path.join(directory, f'{int(guild_id)}-{int(channel_id)}.png')

    async def handle_map_editor_snapshot(self, request):
        guild_id = request.query.get('guild_id')
        channel_id = request.query.get('channel_id')
        _data, session = self._quick_editor_session(guild_id, channel_id, request.query.get('secret'))
        if not session:
            return web.json_response({'error': 'Shared map session not found.'}, status=404)
        body = await request.read()
        if not body or len(body) > 8 * 1024 * 1024:
            return web.json_response({'error': 'Invalid map image.'}, status=413)
        try:
            with Image.open(io.BytesIO(body)) as image:
                image.verify()
                if image.format != 'PNG':
                    raise UnidentifiedImageError('PNG required')
        except (UnidentifiedImageError, OSError, ValueError):
            return web.json_response({'error': 'Invalid PNG image.'}, status=415)
        path = self.map_editor_snapshot_path(guild_id, channel_id)
        temporary = path + '.tmp'
        with open(temporary, 'wb') as output:
            output.write(body)
        os.replace(temporary, path)
        session['snapshot_ready'] = True
        return web.json_response({'status': 'saved'})

    async def handle_map_editor_share(self, request):
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return web.json_response({'error': 'Invalid share request.'}, status=400)
        data, session = self._quick_editor_session(
            body.get('guild_id'), body.get('channel_id'), body.get('secret')
        )
        if not session:
            return web.json_response({'error': 'Shared map session not found.'}, status=404)
        now = time.time()
        if now - float(session.get('last_shared', 0)) < 3:
            return web.json_response({'error': 'Please wait before sharing again.'}, status=429)
        channel_id = int(body['channel_id'])
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if channel is None or str(getattr(getattr(channel, 'guild', None), 'id', '')) != str(body['guild_id']):
            return web.json_response({'error': 'Discord channel not found.'}, status=404)
        cog = self.bot.get_cog('AssetLibraryCog')
        if cog is None:
            return web.json_response({'error': 'Map sharing is unavailable.'}, status=503)
        from cogs.asset_library import SharedMapEditorView
        embed = discord.Embed(
            title='Shared Interactive RPG Map',
            description='Open the shared map to play, or click **Get Copyable Image** for the latest edited PNG.',
            color=discord.Color.blurple(),
        )
        image_url = session.get('image_url', '')
        if image_url:
            embed.set_image(url=image_url)
        message = await channel.send(embed=embed, view=SharedMapEditorView(cog))
        session['last_shared'] = now
        self.bot.db.save_tracker(int(body['guild_id']), data, str(body['channel_id']))
        return web.json_response({'status': 'shared', 'message_id': str(message.id)})

    async def handle_get_tracker(self, request):
        guild_id = int(request.match_info['guild_id'])
        channel_id = request.query.get('channel_id')
        logger.info(f"DEBUG: GET Tracker - Guild: {guild_id}, Channel: {channel_id}")
        
        map_channel_id = channel_id or "default"
        # Access database directly since it's global to the bot
        data = self.bot.db.get_tracker(guild_id, map_channel_id)
        if not data:
            data = {"combatants": []}
        else:
            # The map is player-accessible, so never expose hidden enemy stats.
            data = json.loads(json.dumps(data))
            for combatant in data.get("combatants", []):
                if combatant.get("hidden") and combatant.get("is_enemy"):
                    combatant["current_hp"] = None
                    combatant["max_hp"] = None
                    combatant["ac"] = None
            
        if channel_id:
            data["recent_chat"] = self.bot.db.get_recent_chat(guild_id, channel_id)
            data["current_channel_id"] = channel_id
            
        # Get ALL valid channels physically present in the Discord Server so users can freely switch map instances
        guild = self.bot.get_guild(guild_id)
        if guild:
            chans = [{"id": str(c.id), "name": c.name} for c in guild.text_channels + guild.voice_channels]
            data["active_channels"] = sorted(chans, key=lambda x: x["name"])
        else:
            # Fallback if bot is not in guild or cache is empty
            if channel_id: 
                data["active_channels"] = [{"id": str(channel_id), "name": "Current Channel"}]
            else:
                data["active_channels"] = []
            
        return web.json_response(data)

    async def handle_get_party(self, request):
        guild_id = int(request.match_info['guild_id'])
        camp_data = self.bot.db.get_campaign(guild_id)
        if not camp_data or not camp_data.get("players"):
            return web.json_response({"party": []})
            
        players = []
        for uid, p in camp_data["players"].items():
            players.append({
                "name": p.get("name", "Unknown PC"),
                "hp": p.get("hp", 10),
                "ac": p.get("ac", 10)
            })
        return web.json_response({"party": players})

    async def handle_move(self, request):
        try:
            body = await request.json()
            guild_id = int(body['guild_id'])
            channel_id = body.get('channel_id') or 'default'
            combatant_id = int(body['id'])
            logger.info(f"MOVE: Token {combatant_id} to ({body.get('x')}, {body.get('y')}) in Guild {guild_id}")
            
            # x and y can be null when dragging back to bench
            new_x = body.get('x')
            new_y = body.get('y')
            
            if new_x is not None: new_x = int(new_x)
            if new_y is not None: new_y = int(new_y)
            
            data = self.bot.db.get_tracker(guild_id, channel_id)
            if not data:
                return web.json_response({"error": "Tracker not found"}, status=404)
            
            # Find and update combatant
            for c in data["combatants"]:
                if c["id"] == combatant_id:
                    c["x"] = new_x
                    c["y"] = new_y
                    break
            
            self.bot.db.save_tracker(guild_id, data, channel_id)
            return web.json_response({
                "status": "ok",
                "normalized_message": message,
                "roll_response": roll_response,
            })
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def handle_paint(self, request):
        try:
            body = await request.json()
            guild_id = int(body['guild_id'])
            channel_id = body.get('channel_id') or 'default'
            x = int(body['x'])
            y = int(body['y'])
            action = body.get('action', 'paint') # 'paint' or 'erase'
            color = body.get('color', 'red')
            
            data = self.bot.db.get_tracker(guild_id, channel_id)
            if not data:
                return web.json_response({"error": "Tracker not found"}, status=404)
                
            if "drawings" not in data:
                data["drawings"] = []
                
            drawings = data["drawings"]
            # remove existing at this coord
            data["drawings"] = [d for d in drawings if not (d['x'] == x and d['y'] == y)]
            
            if action == 'paint':
                data["drawings"].append({"x": x, "y": y, "color": color})
                
            self.bot.db.save_tracker(guild_id, data, channel_id)
            return web.json_response({"status": "ok"})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def handle_paint_clear(self, request):
        try:
            body = await request.json()
            guild_id = int(body['guild_id'])
            channel_id = body.get('channel_id') or 'default'
            data = self.bot.db.get_tracker(guild_id, channel_id)
            if not data:
                return web.json_response({"error": "Tracker not found"}, status=404)
            data["drawings"] = []
            self.bot.db.save_tracker(guild_id, data, channel_id)
            return web.json_response({"status": "ok"})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def handle_add_token(self, request):
        try:
            body = await request.json()
            guild_id = int(body['guild_id'])
            channel_id = body.get('channel_id') or 'default'
            logger.info(f"DEBUG: ADD Token - Guild: {guild_id}, Channel: {channel_id}")
            data = self.bot.db.get_tracker(guild_id, channel_id)
            if not data:
                data = {"combatants": [], "current_turn_index": -1}
            
            count = int(body.get("count", 1))
            base_name = body.get("name", "Unknown")
            last_id = 0
            if data.get("combatants"):
                last_id = max([c["id"] for c in data["combatants"]])
                
            new_tokens = []
            for i in range(count):
                token_id = last_id + i + 1
                name = f"{base_name} {i+1}" if count > 1 else base_name
                
                token = {
                    "id": token_id,
                    "name": name,
                    "max_hp": int(body.get("max_hp", 10)),
                    "current_hp": int(body.get("current_hp", body.get("max_hp", 10))),
                    "ac": int(body.get("ac", 10)),
                    "is_enemy": bool(body.get("is_enemy", True)),
                    "hidden": False,
                    "image_url": body.get("image_url"),
                    "size": body.get("size", "1x1"),
                    "x": None,
                    "y": None
                }
                new_tokens.append(token)
            
            if "combatants" not in data: data["combatants"] = []
            data["combatants"].extend(new_tokens)
            self.bot.db.save_tracker(guild_id, data, channel_id)
            return web.json_response({"status": "ok", "ids": [t["id"] for t in new_tokens]})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def handle_upload(self, request):
        try:
            reader = await request.post()
            file_field = reader.get('file')
            if not file_field:
                return web.json_response({"error": "No file uploaded"}, status=400)
                
            raw = file_field.file.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                return web.json_response({"error": "Image exceeds the 8 MB limit"}, status=413)
            try:
                with Image.open(io.BytesIO(raw)) as source:
                    source.verify()
                with Image.open(io.BytesIO(raw)) as source:
                    source.thumbnail((4096, 4096))
                    image = source.convert("RGBA")
                    output = io.BytesIO()
                    image.save(output, format="PNG", optimize=True)
                    safe_bytes = output.getvalue()
            except (UnidentifiedImageError, OSError, ValueError):
                return web.json_response({"error": "Only valid raster images are accepted"}, status=415)

            safe_filename = f"custom_{secrets.token_hex(12)}.png"
            
            assets_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'web', 'assets')
            os.makedirs(assets_dir, exist_ok=True)
            
            file_path = os.path.join(assets_dir, safe_filename)
            with open(file_path, 'wb') as f:
                f.write(safe_bytes)
                
            return web.json_response({"status": "ok", "url": f"/assets/{safe_filename}"})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=500)

    async def handle_update_token(self, request):
        try:
            body = await request.json()
            guild_id = int(body['guild_id'])
            channel_id = body.get('channel_id') or 'default'
            token_id = int(body['id'])
            data = self.bot.db.get_tracker(guild_id, channel_id)
            if not data:
                return web.json_response({"error": "Tracker not found"}, status=404)
                
            target = next((c for c in data.get("combatants", []) if c["id"] == token_id), None)
            if not target:
                return web.json_response({"error": "Token not found"}, status=404)
                
            if "name" in body: target["name"] = body["name"]
            hidden_enemy = target.get("hidden") and target.get("is_enemy")
            if "max_hp" in body and not hidden_enemy: target["max_hp"] = int(body["max_hp"])
            if "current_hp" in body and not hidden_enemy: target["current_hp"] = int(body["current_hp"])
            if "ac" in body and not hidden_enemy: target["ac"] = int(body["ac"])
            if "image_url" in body: target["image_url"] = body["image_url"]
            if "size" in body: target["size"] = body["size"]
            
            self.bot.db.save_tracker(guild_id, data, channel_id)
            return web.json_response({"status": "ok"})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def handle_remove_token(self, request):
        try:
            body = await request.json()
            guild_id = int(body['guild_id'])
            channel_id = body.get('channel_id') or 'default'
            token_id = int(body['id'])
            data = self.bot.db.get_tracker(guild_id, channel_id)
            if not data:
                return web.json_response({"error": "Tracker not found"}, status=404)
                
            data["combatants"] = [c for c in data.get("combatants", []) if c["id"] != token_id]
            self.bot.db.save_tracker(guild_id, data, channel_id)
            return web.json_response({"status": "ok"})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def handle_chat_get(self, request):
        try:
            guild_id = int(request.match_info['guild_id'])
            channel_id = request.query.get('channel_id')
            if not channel_id:
                return web.json_response({"error": "channel_id required"}, status=400)
            
            chat = self.bot.db.get_recent_chat(guild_id, channel_id)
            return web.json_response({"messages": chat})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def handle_channels_get(self, request):
        try:
            guild_id = int(request.match_info['guild_id'])
            guild = self.bot.get_guild(guild_id)
            if not guild:
                return web.json_response({"channels": []})
            
            channels = []
            for chan in guild.text_channels:
                # Only include channels the bot can view
                if chan.permissions_for(guild.me).view_channel:
                    channels.append({"id": str(chan.id), "name": chan.name})
                
            return web.json_response({"channels": channels})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def handle_chat_post(self, request):
        try:
            body = await request.json()
            guild_id = int(body['guild_id'])
            channel_id = int(body['channel_id'])
            claims = request["access_claims"]
            guild = self.bot.get_guild(guild_id)
            actor = guild.get_member(int(claims["user_id"])) if guild else None
            actor = actor or self.bot.get_user(int(claims["user_id"]))
            user_name = getattr(actor, "display_name", None) or getattr(actor, "name", None) or f"Discord user {claims['user_id']}"
            message = body.get('message', '')
            
            if not message:
                return web.json_response({"error": "Empty message"}, status=400)
                
            channel = self.bot.get_channel(channel_id)
            if not channel:
                return web.json_response({"error": "Channel not found"}, status=404)

            original_message = message
            message, _voice_roll_expr = self._normalize_voice_roll_message(message)

            roll_response = None
            dice_service = getattr(self.bot, "dice_service", None)
            if not dice_service:
                dice_cog = self.bot.get_cog("DiceCog")
                if dice_cog and getattr(dice_cog, "bot", None):
                    dice_service = getattr(dice_cog.bot, "dice_service", None)

            if message.startswith((
                "!roll ",
                "/roll ",
                "!gmroll ",
                "/gmroll ",
                "!attack ",
                "/attack ",
                "!skill ",
                "/skill ",
                "!multiroll ",
                "/multiroll ",
            )):
                try:
                    command, expr = message[1:].split(" ", 1)
                except ValueError:
                    command, expr = message[1:], ""
                roll_response = self._build_voice_roll_response(command.lower(), expr.strip(), dice_service, user_name)

            # Send to Discord
            formatted_msg = f"**{user_name}** (Map): {message}"
            if roll_response:
                formatted_msg += f"\n\n{roll_response}"

            await channel.send(formatted_msg, allowed_mentions=discord.AllowedMentions.none())

            # Save to local history immediately for the map to see it faster
            self.bot.db.save_chat_message(guild_id, channel_id, user_name, message)
            if roll_response:
                self.bot.db.save_chat_message(guild_id, channel_id, self.bot.user.name, roll_response)

            return web.json_response({
                "status": "ok",
                "original_message": original_message,
                "normalized_message": message,
                "roll_response": roll_response,
            })
        except Exception as e:
            logger.exception("Voice chat post failed")
            return web.json_response({"error": str(e)}, status=400)

    def _normalize_voice_roll_message(self, message: str) -> tuple[str, str | None]:
        """Normalize common voice phrases into a roll-friendly message."""
        raw_message = str(message)
        if "\n" in raw_message or "\r" in raw_message:
            return message, None

        text = re.sub(r"\s+", " ", raw_message.strip().lower())
        if not text:
            return message, None

        text = re.sub(r"[.?!,;:]+$", "", text).strip()

        word_numbers = {
            "a": "1",
            "an": "1",
            "one": "1",
            "two": "2",
            "three": "3",
            "four": "4",
            "five": "5",
            "six": "6",
            "seven": "7",
            "eight": "8",
            "nine": "9",
            "ten": "10",
            "eleven": "11",
            "twelve": "12",
            "thirteen": "13",
            "fourteen": "14",
            "fifteen": "15",
            "sixteen": "16",
            "seventeen": "17",
            "eighteen": "18",
            "nineteen": "19",
            "twenty": "20",
        }
        for word, digit in word_numbers.items():
            text = re.sub(rf"\b{word}\b", digit, text)

        text = re.sub(r"\bdee\b", "d", text)
        text = re.sub(r"\bdie\b", "d", text)
        text = re.sub(r"\bdice\b", "d", text)
        text = re.sub(r"\bg\s*m\b", "gm", text)
        text = re.sub(r"\bplus\b", "+", text)
        text = re.sub(r"\bminus\b", "-", text)
        text = re.sub(
            r"\btarget\s+(high|higher|over|above|low|lower|under|below)\s+(-?\d+)\b",
            r"target \1 \2",
            text,
        )
        text = re.sub(
            r"\btarget\s+(-?\d+)\s+(high|higher|over|above|low|lower|under|below)\b",
            r"target \1 \2",
            text,
        )
        text = re.sub(r"\btarget\s+(-?\d+)\b", r"target \1", text)
        text = re.sub(r"\bgm\s+roll\b", "gmroll", text)
        text = re.sub(r"\bmulti\s+roll\b", "multiroll", text)
        text = re.sub(r"(\d+)\s*d\s*(\d+)", r"\1d\2", text)

        def looks_like_roll(expr: str) -> bool:
            compact = expr.replace(" ", "")
            return bool(re.fullmatch(r"(?:\d+x)?\d*d\d+(?:[+-]\d+)*(?:target(?:high|higher|over|above|low|lower|under|below)?-?\d+(?:high|higher|over|above|low|lower|under|below)?)?", compact))

        def normalize_iterations(expr: str) -> str:
            suffix_match = re.match(
                r"^(?P<expr>.+?)\s+(?P<count>\d+)\s+times?(?P<rest>\s+target\b.*)?$",
                expr,
            )
            if suffix_match:
                rest = suffix_match.group("rest") or ""
                return f"{suffix_match.group('count')}x {suffix_match.group('expr')}{rest}"

            prefix_match = re.match(r"^(?P<count>\d+)\s+times?\s+(?P<expr>.+)$", expr)
            if prefix_match:
                return f"{prefix_match.group('count')}x {prefix_match.group('expr')}"

            return expr

        command_match = re.match(
            r"^(?:!|/)?(?P<command>gmroll|gm\s+roll|multiroll|multi\s+roll|attack|skill|roll)(?:\s+(?P<payload>.*))?$",
            text,
        )
        if command_match:
            command = command_match.group("command").replace(" ", "")
            payload = (command_match.group("payload") or "").strip()

            if command in {"roll", "gmroll"}:
                payload = normalize_iterations(payload)

            if command == "multiroll" and payload:
                compact_dice_match = re.match(r"^(\d+)d(\d+)$", payload)
                if compact_dice_match:
                    payload = f"{compact_dice_match.group(1)}x d{compact_dice_match.group(2)}"
                times_match = re.match(r"^(\d+)\s+(.*)$", payload)
                if times_match:
                    payload = f"{times_match.group(1)}x {times_match.group(2).strip()}"

            if command in {"attack", "skill"} and not payload:
                payload = "1d20" if command == "attack" else "2d6"

            if command in {"roll", "gmroll"} and payload and looks_like_roll(payload):
                compact = payload.replace(" ", "").replace("target", " target ")
                for word in ("higher", "above", "over", "high", "lower", "under", "below", "low"):
                    compact = compact.replace(word, f" {word} ")
                compact = re.sub(r"\s+", " ", compact).strip()
                return f"!{command} {compact}", compact

            if command == "multiroll" and payload:
                return f"!multiroll {payload}", payload

            if command in {"attack", "skill"} and payload:
                compact = payload.replace(" ", "")
                return f"!{command} {compact}", compact

            return message, None

        return message, None

    def _build_voice_roll_response(self, command: str, expression: str, dice_service, roller_name: str = None) -> str | None:
        if not dice_service:
            return "Error: dice service is unavailable."

        command = command.lower().strip()
        expression = (expression or "").strip()
        actor = discord.utils.escape_markdown(str(roller_name)) if roller_name else None

        def attributed(result):
            return f"**{actor} rolled:**\n{result}" if actor else result
        target_match = re.search(
            r"\btarget\s+(?:(?P<direction1>high|higher|over|above|low|lower|under|below)\s+)?(?P<number>-?\d+)(?:\s+(?P<direction2>high|higher|over|above|low|lower|under|below))?\b",
            expression,
            flags=re.IGNORECASE,
        )
        target_number = int(target_match.group("number")) if target_match else None
        direction_word = (target_match.group("direction1") or target_match.group("direction2") or "high").lower() if target_match else "high"
        target_direction = "low" if direction_word in {"low", "lower", "under", "below"} else "high"
        if target_match:
            expression = (expression[:target_match.start()] + expression[target_match.end():]).strip()
            expression = re.sub(r"\s{2,}", " ", expression)

        def target_text(total):
            if target_number is None:
                return ""
            success = total <= target_number if target_direction == "low" else total >= target_number
            label = "low target" if target_direction == "low" else "target"
            outcome = "Success" if success else "Failure"
            return f" vs {label} **{target_number}**: **{outcome}**"

        if command == "multiroll":
            times_match = re.match(r"^(\d+)x\s*(.+)$", expression)
            if not times_match:
                times_match = re.match(r"^(\d+)\s+(.*)$", expression)
            if not times_match:
                return "Error: say multi roll like `multi roll 3 2d6`."

            times = int(times_match.group(1))
            inner_expr = times_match.group(2).strip()
            if times > 20:
                return "Error: too many repeats. Max 20."

            lines = []
            for i in range(times):
                total, details, err, _, _ = dice_service.parse_and_roll(inner_expr)
                if err:
                    return f"Error rolling `{inner_expr}`: {err}"
                lines.append(f"-> Roll {i + 1}: {details} = **{total}**{target_text(total)}")

            return attributed("Multi Roll\n" + "\n".join(lines))

        if command in {"attack", "skill"} and not expression:
            expression = "1d20" if command == "attack" else "2d6"

        total, details, err, repeats, _ = dice_service.parse_and_roll(expression)
        if err:
            return f"Error rolling `{expression}`: {err}"

        if repeats > 1:
            repeat_match = re.match(r"^(\d+)\s*[x#]\s*(.*)$", expression)
            inner_expr = repeat_match.group(2).strip() if repeat_match else expression
            lines = []
            for i in range(repeats):
                repeat_total, repeat_details, repeat_err, _, _ = dice_service.parse_and_roll(inner_expr)
                if repeat_err:
                    return f"Error rolling `{inner_expr}`: {repeat_err}"
                lines.append(f"-> Roll {i + 1}: {repeat_details} = **{repeat_total}**{target_text(repeat_total)}")
            return attributed("Result\n" + "\n".join(lines))

        titles = {
            "roll": "Result",
            "gmroll": "GM Roll",
            "attack": "Attack Roll",
            "skill": "Skill Check",
        }
        title = titles.get(command, "Result")
        result = f"-> Result: {details} = **{total}**{target_text(total)}"
        if command == "gmroll":
            return attributed(f"{title}\n|| {result} ||\n_(Hidden voice roll.)_")
        return attributed(f"{title}\n{result}")

    async def handle_theme(self, request):
        try:
            body = await request.json()
            guild_id = int(body['guild_id'])
            channel_id = body.get('channel_id') or 'default'
            theme = body['theme']
            
            data = self.bot.db.get_tracker(guild_id, channel_id)
            if not data:
                data = {"combatants": [], "current_turn_index": -1}
            
            if theme and ("/" in theme or "http" in theme):
                data["background_url"] = theme
                data["theme"] = "custom"
            else:
                data["theme"] = theme
                data["background_url"] = None
            self.bot.db.save_tracker(guild_id, data, channel_id)
            return web.json_response({"status": "ok"})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)


    async def handle_client_log(self, request):
        try:
            body = await request.json()
            level = body.get('level', 'INFO').upper()
            msg = body.get('msg', 'Empty message')
            data = body.get('data', '')
            
            log_msg = f"[CLIENT {level}] {msg} | Data: {data}"
            if level == 'ERROR':
                logger.error(log_msg)
            elif level == 'WARN':
                logger.warning(log_msg)
            else:
                logger.info(log_msg)
                
            return web.json_response({"status": "ok"})
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)

    async def start(self):
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '0.0.0.0', self.port)
        await site.start()
        print(f"[*] Web Service started on port {self.port}")

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()
