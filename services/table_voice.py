"""Room-scoped live voice relay and legacy signaling. Audio is never recorded."""
import asyncio
import hmac
import json
import secrets
import time

from aiohttp import web, WSMsgType


class TableVoice:
    def __init__(self):
        self.peers = {}
        self.sockets = set()

    def register(self, app):
        app.router.add_get("/voice-stream", self.media)
        for action in ("join", "poll", "signal", "leave"):
            app.router.add_post("/api/voice/" + action, getattr(self, action))

    def prune(self):
        for peer_id, peer in list(self.peers.items()):
            if time.monotonic() - peer["seen"] > 45:
                del self.peers[peer_id]

    @staticmethod
    def identity(request, body):
        return str(request["access_claims"]["user_id"]), (
            str(body["guild_id"]), str(body["channel_id"])
        )

    def owned(self, request, body):
        self.prune()
        user, room = self.identity(request, body)
        peer = self.peers.get(body.get("peer_id"))
        if not peer or peer["user"] != user or peer["room"] != room:
            raise web.HTTPForbidden(text="Voice session expired. Rejoin voice.")
        peer["seen"] = time.monotonic()
        return peer

    async def join(self, request):
        self.prune()
        body = await request.json()
        user, room = self.identity(request, body)
        # One connection per person per table, including duplicate browser tabs.
        if any(p["user"] == user and p["room"] == room for p in self.peers.values()):
            return web.json_response({"error": "You already joined voice in another tab."}, status=409)
        if sum(p["room"] == room for p in self.peers.values()) >= 8 or len(self.peers) >= 256:
            return web.json_response({"error": "This voice room is full (8 players)."}, status=409)
        peer_id = secrets.token_urlsafe(18)
        self.peers[peer_id] = {
            "user": user, "room": room, "name": str(request["access_member"].display_name)[:80],
            "seen": time.monotonic(), "events": [], "muted": False,
            "rate_start": time.monotonic(), "rate_count": 0,
            "media_key": secrets.token_urlsafe(32), "socket": None,
        }
        return web.json_response({"peer_id": peer_id, "media_key": self.peers[peer_id]["media_key"], "transport": "server"})

    async def poll(self, request):
        body = await request.json()
        peer = self.owned(request, body)
        events, peer["events"] = peer["events"], []
        peers = [
            {"id": key, "name": p["name"], "muted": p["muted"]}
            for key, p in self.peers.items()
            if p["room"] == peer["room"] and key != body["peer_id"]
        ]
        return web.json_response({"peers": peers, "events": events})

    async def signal(self, request):
        body = await request.json()
        peer = self.owned(request, body)
        if time.monotonic() - peer["rate_start"] > 60:
            peer["rate_start"], peer["rate_count"] = time.monotonic(), 0
        peer["rate_count"] += 1
        if peer["rate_count"] > 300:
            raise web.HTTPTooManyRequests()
        if "muted" in body:
            peer["muted"] = bool(body["muted"])
            return web.json_response({"ok": True})
        target = self.peers.get(body.get("target"))
        payload = body.get("payload")
        if not target or target["room"] != peer["room"]:
            raise web.HTTPNotFound()
        if not isinstance(payload, dict) or len(json.dumps(payload)) > 32768:
            raise web.HTTPBadRequest()
        if payload.get("type") not in {"offer", "answer", "candidate", "restart"}:
            raise web.HTTPBadRequest()
        if len(target["events"]) >= 256:
            raise web.HTTPTooManyRequests()
        target["events"].append({"from": body["peer_id"], "payload": payload})
        return web.json_response({"ok": True})

    async def leave(self, request):
        body = await request.json()
        self.owned(request, body)
        peer = self.peers.pop(body["peer_id"])
        if peer.get("socket") is not None:
            await peer["socket"].close()
        return web.json_response({"ok": True})


    async def media(self, request):
        """Authenticated, transient audio relay. No audio is saved to disk."""
        if len(self.sockets) >= 256:
            raise web.HTTPServiceUnavailable()
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=4096, compress=False)
        self.sockets.add(ws)
        peer_id = None
        try:
            await ws.prepare(request)
            first = await asyncio.wait_for(ws.receive(), timeout=5)
            if first.type != WSMsgType.TEXT:
                await ws.close(code=1008); return ws
            try:
                key = json.loads(first.data).get("key", "")
            except (ValueError, AttributeError):
                key = ""
            if not isinstance(key, str) or len(key) > 128:
                key = ""
            self.prune()
            match = next(((pid, p) for pid, p in self.peers.items()
                          if p.get("media_key") and hmac.compare_digest(p["media_key"], key)), None)
            if match is None:
                await ws.close(code=1008); return ws
            peer_id, peer = match
            if peer.get("socket") is not None:
                await ws.close(code=1008); peer_id = None; return ws
            peer["socket"] = ws
            peer["transport"] = request.transport
            peer["media_key"] = None  # Single-use credential, delivered only to an authorized join.
            await ws.send_json({"ready": True, "sample_rate": 48000})
            window, count = time.monotonic(), 0
            async for message in ws:
                if self.peers.get(peer_id) is not peer:
                    break
                peer["seen"] = time.monotonic()
                if peer["seen"] - window >= 1:
                    window, count = peer["seen"], 0
                count += 1
                if count > 80:
                    await ws.close(code=1008); break
                if message.type == WSMsgType.TEXT:
                    if message.data == "ping": await ws.send_str("pong")
                    continue
                if message.type != WSMsgType.BINARY:
                    continue
                # 20 ms of mono 48 kHz signed 16-bit audio. Reject arbitrary data sizes.
                if len(message.data) != 1920:
                    await ws.close(code=1008); break
                if peer["muted"]:
                    continue
                packet = peer_id.encode("ascii") + b":" + message.data
                destinations = [(p["socket"], p.get("transport")) for p in self.peers.values()
                                if p["room"] == peer["room"] and p is not peer and p.get("socket") is not None]
                for target, transport in destinations:
                    if target.closed:
                        continue
                    # A slow listener must never stall everyone else or accumulate old speech.
                    if transport is None or transport.get_write_buffer_size() > 32768:
                        continue
                    try:
                        await asyncio.wait_for(target.send_bytes(packet), timeout=0.05)
                    except (TimeoutError, ConnectionError, RuntimeError):
                        continue
        except (TimeoutError, ConnectionError):
            pass
        finally:
            self.sockets.discard(ws)
            if peer_id:
                current = self.peers.get(peer_id)
                if current and current.get("socket") is ws:
                    self.peers.pop(peer_id, None)
            await ws.close()
        return ws
