import os
import json
import sqlite3

class MemoryService:
    def __init__(self, data_dir="data", filename="house_rules.txt"):
        self.data_dir = data_dir
        self.filepath = os.path.join(data_dir, filename)
        self.sessions_dir = os.path.join(data_dir, "sessions")
        self.shared_db = os.getenv("SHARED_CAMPAIGN_DB", "").strip()
        
        # Ensure dirs exist
        if not os.path.exists(data_dir):
            os.makedirs(data_dir)
        if not os.path.exists(self.sessions_dir):
            os.makedirs(self.sessions_dir)
            
        # Ensure file exists
        if not os.path.exists(self.filepath):
            with open(self.filepath, 'w') as f:
                f.write("--- HOUSE RULES & NOTES ---\n")

    def remember(self, text):
        """Appends a rule to the persistent memory."""
        try:
            with open(self.filepath, 'a') as f:
                f.write(f"- {text}\n")
            return True
        except Exception as e:
            print(f"Memory Write Error: {e}")
            return False

    def get_memory(self):
        """Reads all house rules."""
        try:
            with open(self.filepath, 'r') as f:
                return f.read()
        except Exception as e:
            return ""

    def clear(self):
        """Wipes the rules file."""
        with open(self.filepath, 'w') as f:
            f.write("--- HOUSE RULES & NOTES ---\n")

    # --- Per-channel conversation memory (persists across restarts) ---

    def _session_path(self, channel_id):
        return os.path.join(self.sessions_dir, f"channel_{channel_id}.json")

    def save_exchange(self, channel_id, player_name, player_input, gm_response):
        """Save a player/GM exchange to the channel's session file."""
        path = self._session_path(channel_id)
        history = self._load_session_raw(path)
        history.append({
            "player": player_name,
            "input": player_input[:500],
            "response": gm_response[:1000],
        })
        # Keep last 50 exchanges to avoid unbounded growth
        history = history[-50:]
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(history, f, ensure_ascii=False)
        except Exception as e:
            print(f"Session save error: {e}")
        if self.shared_db:
            try:
                with sqlite3.connect(self.shared_db) as connection:
                    connection.execute(
                        """
                        CREATE TABLE IF NOT EXISTS campaign_events (
                            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                            campaign_id TEXT NOT NULL, source TEXT NOT NULL,
                            player_name TEXT NOT NULL, player_input TEXT NOT NULL,
                            gm_response TEXT NOT NULL, system TEXT NOT NULL,
                            adventure TEXT NOT NULL,
                            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                        )
                        """
                    )
                    connection.execute(
                        """INSERT INTO campaign_events
                        (campaign_id, source, player_name, player_input, gm_response, system, adventure)
                        VALUES (?, 'discord', ?, ?, ?, '', '')""",
                        (f"discord:{channel_id}", player_name, player_input[:1000], gm_response[:4000]),
                    )
            except Exception as e:
                print(f"Shared memory write error: {e}")

    def get_session_summary(self, channel_id, last_n=15):
        """Get a summary of recent conversation for context injection."""
        path = self._session_path(channel_id)
        history = self._load_session_raw(path)
        if not history:
            return None
        recent = history[-last_n:]
        lines = []
        for ex in recent:
            lines.append(f"{ex['player']}: {ex['input']}")
            lines.append(f"GM: {ex['response'][:400]}")
        summary = "\n".join(lines)
        # Cap at 4000 chars to give the AI enough context to remember the story
        if len(summary) > 4000:
            summary = summary[-4000:]
        return summary

    def clear_session(self, channel_id):
        """Wipe a channel's session history."""
        path = self._session_path(channel_id)
        if os.path.exists(path):
            os.remove(path)

    def _load_session_raw(self, path):
        if os.path.exists(path):
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except (json.JSONDecodeError, Exception):
                return []
        return []
