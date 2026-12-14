from __future__ import annotations

import json
import os
import re
import socketserver
import sqlite3
from urllib.request import Request, urlopen


OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
MEMORY_DB = os.getenv("SHARED_CAMPAIGN_DB", "").strip()


def recent_memory(channel_id: str) -> str:
    if not MEMORY_DB or not os.path.exists(MEMORY_DB):
        return ""
    with sqlite3.connect(MEMORY_DB) as db:
        rows = db.execute(
            """SELECT player_name, player_input, gm_response FROM campaign_events
               WHERE campaign_id=? ORDER BY event_id DESC LIMIT 10""",
            (f"discord:{channel_id}",),
        ).fetchall()
    return "\n".join(
        f"{name}: {action}\nStoryteller: {reply}"
        for name, action, reply in reversed(rows)
    )[-6000:]


def save_memory(channel_id: str, player: str, action: str, reply: str) -> None:
    if not MEMORY_DB:
        return
    with sqlite3.connect(MEMORY_DB) as db:
        db.execute(
            """INSERT INTO campaign_events
               (campaign_id, source, player_name, player_input, gm_response, system, adventure)
               VALUES (?, 'discord-voice', ?, ?, ?, 'active Discord campaign', 'Live solo campaign')""",
            (f"discord:{channel_id}", player, action[:1000], reply[:5000]),
        )


class VoiceHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        try:
            value = json.loads(self.rfile.readline())
            text = str(value.get("text", "")).strip()
            player = str(value.get("player_name", "Player"))[:100]
            channel_id = str(value.get("channel_id", "unknown"))
            if not text:
                raise ValueError("No speech was recognized")
            prompt = (
                "You are Storyteller Without Number, a warm, immersive live solo RPG game master. "
                "Continue the active game naturally. Respect the player's action, advance the situation, "
                "remember established people and clues, and end with a clear question or three short spoken options. "
                "Use the active campaign's rules only; if the system is not established, ask once. "
                "Reply in 2-4 concise spoken sentences with no markdown.\n\n"
                f"Campaign memory:\n{recent_memory(channel_id) or '(New voice session)'}\n\n"
                f"{player}: {text}"
            )
            payload = json.dumps({
                "model": OLLAMA_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "stream": True,
                "think": False,
                "options": {"temperature": 0.75, "num_predict": 220},
            }).encode("utf-8")
            request = Request(
                f"{OLLAMA_URL}/api/chat", data=payload,
                headers={"Content-Type": "application/json"}, method="POST",
            )
            complete = ""
            pending = ""
            with urlopen(request, timeout=120) as response:
                for line in response:
                    result = json.loads(line)
                    chunk = str(result.get("message", {}).get("content", ""))
                    complete += chunk
                    pending += chunk
                    while True:
                        match = re.search(r"^(.+?[.!?])(?:\s+|$)", pending, re.S)
                        if not match:
                            break
                        sentence = match.group(1).strip()
                        pending = pending[match.end():]
                        self.wfile.write((json.dumps({"type": "sentence", "text": sentence}) + "\n").encode())
                        self.wfile.flush()
            if pending.strip():
                self.wfile.write((json.dumps({"type": "sentence", "text": pending.strip()}) + "\n").encode())
                self.wfile.flush()
            complete = complete.strip()
            save_memory(channel_id, player, text, complete)
            self.wfile.write((json.dumps({"type": "done", "text": complete}) + "\n").encode())
            self.wfile.flush()
        except Exception as error:
            self.wfile.write((json.dumps({"type": "error", "error": str(error)}) + "\n").encode())
            self.wfile.flush()


class VoiceServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    port = int(os.getenv("VOICE_API_PORT", "8765"))
    with VoiceServer(("127.0.0.1", port), VoiceHandler) as server:
        print(f"Voice API ready on 127.0.0.1:{port}", flush=True)
        server.serve_forever()
