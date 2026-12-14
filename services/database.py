import sqlite3
import os
import json
import logging

logger = logging.getLogger('discord')

class DatabaseService:
    def __init__(self, db_path=None):
        self.db_path = db_path or os.getenv("DICEWITHOUTNUMBER_TEST_DB") or "data/bot_database.db"
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    def _get_connection(self):
        return sqlite3.connect(self.db_path)

    def _init_db(self):
        with self._get_connection() as conn:
            cursor = conn.cursor()
            
            # Characters Table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS characters (
                    user_id TEXT,
                    character_name TEXT,
                    system TEXT,
                    data TEXT,
                    is_active INTEGER DEFAULT 0,
                    source_url TEXT,
                    PRIMARY KEY (user_id, character_name)
                )
            ''')
            
            # Migration: Add source_url to characters if it doesn't exist
            cursor.execute("PRAGMA table_info(characters)")
            columns = [col[1] for col in cursor.fetchall()]
            if 'source_url' not in columns:
                cursor.execute("ALTER TABLE characters ADD COLUMN source_url TEXT")
            
            # Combat Trackers Table
            # Migration: Add channel_id to trackers if it doesn't exist
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='trackers'")
            if cursor.fetchone():
                cursor.execute("PRAGMA table_info(trackers)")
                columns = [col[1] for col in cursor.fetchall()]
                if 'channel_id' not in columns:
                    # Rename old table and create new one
                    cursor.execute("ALTER TABLE trackers RENAME TO trackers_old")
                    cursor.execute('''
                        CREATE TABLE trackers (
                            guild_id TEXT,
                            channel_id TEXT,
                            data TEXT,
                            PRIMARY KEY (guild_id, channel_id)
                        )
                    ''')
                    # Migrate old data (assume 'default' for old data)
                    cursor.execute("INSERT INTO trackers (guild_id, channel_id, data) SELECT guild_id, 'default', data FROM trackers_old")
                    cursor.execute("DROP TABLE trackers_old")
            else:
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS trackers (
                        guild_id TEXT,
                        channel_id TEXT,
                        data TEXT,
                        PRIMARY KEY (guild_id, channel_id)
                    )
                ''')
            
            # Campaigns Table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS campaigns (
                    guild_id TEXT PRIMARY KEY,
                    data TEXT
                )
            ''')
            
            # Session Logs Table (for /recap)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS session_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                    user_name TEXT,
                    message_content TEXT
                )
            ''')

            # Settings Table (for language, etc.)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS settings (
                    target_id TEXT,
                    setting_key TEXT,
                    setting_value TEXT,
                    PRIMARY KEY (target_id, setting_key)
                )
            ''')

            # Character Bindings Table (Scope-aware active character)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS character_bindings (
                    user_id TEXT,
                    target_id TEXT,
                    target_type TEXT, -- 'channel' or 'category'
                    character_name TEXT,
                    PRIMARY KEY (user_id, target_id, target_type)
                )
            ''')

            # Migration: Update old character_bindings (user_id, channel_id) to (user_id, target_id, target_type)
            cursor.execute("PRAGMA table_info(character_bindings)")
            columns = [col[1] for col in cursor.fetchall()]
            if 'target_type' not in columns:
                # Rename old table and create new one
                cursor.execute("ALTER TABLE character_bindings RENAME TO character_bindings_old")
                cursor.execute('''
                    CREATE TABLE character_bindings (
                        user_id TEXT,
                        target_id TEXT,
                        target_type TEXT,
                        character_name TEXT,
                        PRIMARY KEY (user_id, target_id, target_type)
                    )
                ''')
                # Migrate old channel bindings (assume channel_id is target_id)
                cursor.execute("INSERT INTO character_bindings (user_id, target_id, target_type, character_name) SELECT user_id, channel_id, 'channel', character_name FROM character_bindings_old")
                cursor.execute("DROP TABLE character_bindings_old")

            # Chat History Table (Temporary/Recent only)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT,
                    channel_id TEXT,
                    author TEXT,
                    content TEXT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # Reaction Roles Table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS reaction_roles (
                    message_id TEXT,
                    emoji TEXT,
                    role_id TEXT,
                    guild_id TEXT,
                    PRIMARY KEY (message_id, emoji)
                )
            ''')

            # Character journals are opt-in per channel.  They intentionally
            # belong to Discord users, rather than display names, so changing a
            # nickname cannot merge two players' records.
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS character_journals (
                    guild_id TEXT,
                    channel_id TEXT,
                    user_id TEXT,
                    character_name TEXT NOT NULL,
                    appearance TEXT DEFAULT '',
                    portrait_url TEXT DEFAULT '',
                    summary TEXT DEFAULT '',
                    event_count INTEGER DEFAULT 0,
                    summary_message_id TEXT DEFAULT '',
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (guild_id, channel_id, user_id)
                )
            ''')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS character_journal_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT,
                    channel_id TEXT,
                    user_id TEXT,
                    message_id TEXT,
                    content TEXT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            cursor.execute("PRAGMA table_info(character_journal_events)")
            event_columns = [column[1] for column in cursor.fetchall()]
            if "message_id" not in event_columns:
                cursor.execute("ALTER TABLE character_journal_events ADD COLUMN message_id TEXT")
            cursor.execute('''
                CREATE UNIQUE INDEX IF NOT EXISTS character_journal_event_message
                ON character_journal_events (guild_id, channel_id, message_id)
                WHERE message_id IS NOT NULL
            ''')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS server_characters (
                    guild_id TEXT,
                    user_id TEXT,
                    character_name TEXT,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (guild_id, user_id, character_name)
                )
            ''')
            # Early releases kept only one character per player per server.
            # Preserve those rows while upgrading the registry to hold a party
            # member's full character roster.
            cursor.execute("PRAGMA table_info(server_characters)")
            server_character_columns = cursor.fetchall()
            primary_key_columns = [column[1] for column in server_character_columns if column[5]]
            if primary_key_columns == ["guild_id", "user_id"]:
                cursor.execute("ALTER TABLE server_characters RENAME TO server_characters_old")
                cursor.execute('''
                    CREATE TABLE server_characters (
                        guild_id TEXT,
                        user_id TEXT,
                        character_name TEXT,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (guild_id, user_id, character_name)
                    )
                ''')
                cursor.execute('''
                    INSERT INTO server_characters (guild_id, user_id, character_name, updated_at)
                    SELECT guild_id, user_id, character_name, updated_at
                    FROM server_characters_old
                ''')
                cursor.execute("DROP TABLE server_characters_old")

            # Restore existing characters to servers that previously knew the
            # player. Older versions could retain only one roster entry per
            # player even though the character records themselves were safe.
            cursor.execute('''
                INSERT OR IGNORE INTO server_characters (
                    guild_id, user_id, character_name, updated_at
                )
                SELECT DISTINCT sc.guild_id, c.user_id, c.character_name, CURRENT_TIMESTAMP
                FROM server_characters sc
                JOIN characters c ON c.user_id = sc.user_id
            ''')

            # Persistent support tickets and their conversation history.
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS support_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    user_name TEXT,
                    guild_id TEXT,
                    guild_name TEXT,
                    channel_id TEXT,
                    channel_name TEXT,
                    command_name TEXT,
                    status TEXT DEFAULT 'open',
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS support_ticket_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket_id TEXT NOT NULL,
                    author_id TEXT,
                    author_name TEXT,
                    author_role TEXT,
                    content TEXT NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS runtime_errors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT,
                    command_name TEXT,
                    user_id TEXT,
                    user_name TEXT,
                    guild_id TEXT,
                    channel_id TEXT,
                    error TEXT NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            
            conn.commit()

    # Support Ticket Operations
    def log_runtime_error(self, source, error, command_name=None, user_id=None, user_name=None, guild_id=None, channel_id=None):
        with self._get_connection() as conn:
            conn.execute('''
                INSERT INTO runtime_errors (
                    source, command_name, user_id, user_name, guild_id, channel_id, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (
                str(source), str(command_name) if command_name else None,
                str(user_id) if user_id else None, user_name,
                str(guild_id) if guild_id else None,
                str(channel_id) if channel_id else None,
                str(error)[:4000],
            ))
            conn.commit()

    def list_runtime_errors(self, limit=10):
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM runtime_errors ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(row) for row in rows]

    def create_support_ticket(self, ticket_id, user_id, user_name, guild_id, guild_name, channel_id, channel_name, command_name, details):
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO support_tickets (
                    ticket_id, user_id, user_name, guild_id, guild_name,
                    channel_id, channel_name, command_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                str(ticket_id), str(user_id), user_name,
                str(guild_id) if guild_id else None, guild_name,
                str(channel_id) if channel_id else None, channel_name, command_name,
            ))
            cursor.execute('''
                INSERT INTO support_ticket_messages (
                    ticket_id, author_id, author_name, author_role, content
                ) VALUES (?, ?, ?, 'reporter', ?)
            ''', (str(ticket_id), str(user_id), user_name, details))
            conn.commit()

    def add_support_ticket_message(self, ticket_id, author_id, author_name, author_role, content):
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO support_ticket_messages (
                    ticket_id, author_id, author_name, author_role, content
                ) VALUES (?, ?, ?, ?, ?)
            ''', (str(ticket_id), str(author_id), author_name, author_role, content))
            cursor.execute(
                "UPDATE support_tickets SET updated_at = CURRENT_TIMESTAMP WHERE ticket_id = ?",
                (str(ticket_id),),
            )
            conn.commit()

    def get_support_ticket(self, ticket_id):
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM support_tickets WHERE ticket_id = ?", (str(ticket_id),))
            ticket = cursor.fetchone()
            if not ticket:
                return None
            cursor.execute(
                "SELECT * FROM support_ticket_messages WHERE ticket_id = ? ORDER BY id",
                (str(ticket_id),),
            )
            result = dict(ticket)
            result["messages"] = [dict(row) for row in cursor.fetchall()]
            return result

    def list_support_tickets(self, status="open", limit=20):
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            if status == "all":
                cursor.execute(
                    "SELECT * FROM support_tickets ORDER BY updated_at DESC LIMIT ?",
                    (int(limit),),
                )
            else:
                cursor.execute(
                    "SELECT * FROM support_tickets WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status, int(limit)),
                )
            return [dict(row) for row in cursor.fetchall()]

    def set_support_ticket_status(self, ticket_id, status):
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE support_tickets SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE ticket_id = ?",
                (status, str(ticket_id)),
            )
            conn.commit()
            return cursor.rowcount > 0

    # Reaction Role Operations
    def add_reaction_role(self, guild_id, message_id, emoji, role_id):
        guild_id, message_id, role_id = str(guild_id), str(message_id), str(role_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT OR REPLACE INTO reaction_roles (guild_id, message_id, emoji, role_id)
                VALUES (?, ?, ?, ?)
            ''', (guild_id, message_id, emoji, role_id))
            conn.commit()

    def remove_reaction_role(self, message_id, emoji):
        message_id = str(message_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM reaction_roles WHERE message_id = ? AND emoji = ?', (message_id, emoji))
            conn.commit()

    def get_reaction_role(self, message_id, emoji):
        message_id = str(message_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT role_id FROM reaction_roles WHERE message_id = ? AND emoji = ?', (message_id, emoji))
            row = cursor.fetchone()
            return row[0] if row else None

    def list_reaction_roles(self, guild_id):
        guild_id = str(guild_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT message_id, emoji, role_id FROM reaction_roles WHERE guild_id = ?', (guild_id,))
            return [{"message_id": r[0], "emoji": r[1], "role_id": r[2]} for r in cursor.fetchall()]

    # Binding Operations
    def bind_character(self, user_id, target_id, target_type, char_name):
        user_id, target_id = str(user_id), str(target_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            if char_name is None:
                cursor.execute('DELETE FROM character_bindings WHERE user_id = ? AND target_id = ? AND target_type = ?', (user_id, target_id, target_type))
            else:
                cursor.execute('''
                    INSERT OR REPLACE INTO character_bindings (user_id, target_id, target_type, character_name)
                    VALUES (?, ?, ?, ?)
                ''', (user_id, target_id, target_type, char_name))
            conn.commit()

    def get_binding(self, user_id, target_id, target_type):
        user_id, target_id = str(user_id), str(target_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT character_name FROM character_bindings WHERE user_id = ? AND target_id = ? AND target_type = ?', (user_id, target_id, target_type))
            row = cursor.fetchone()
            return row[0] if row else None

    # Settings Operations
    def set_setting(self, target_id, key, value):
        target_id = str(target_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT OR REPLACE INTO settings (target_id, setting_key, setting_value)
                VALUES (?, ?, ?)
            ''', (target_id, key, str(value)))
            conn.commit()

    def get_setting(self, target_id, key, default=None):
        target_id = str(target_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT setting_value FROM settings WHERE target_id = ? AND setting_key = ?', (target_id, key))
            row = cursor.fetchone()
            if row:
                return row[0]
            return default

    def delete_setting(self, target_id, key):
        with self._get_connection() as conn:
            conn.execute(
                'DELETE FROM settings WHERE target_id = ? AND setting_key = ?',
                (str(target_id), key),
            )
            conn.commit()

    # Character Operations
    def register_server_character(self, guild_id, user_id, character_name):
        if not guild_id:
            return
        with self._get_connection() as conn:
            conn.execute('''
                INSERT OR REPLACE INTO server_characters (
                    guild_id, user_id, character_name, updated_at
                ) VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ''', (str(guild_id), str(user_id), str(character_name)))
            conn.commit()

    def list_server_characters(self, guild_id):
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute('''
                SELECT sc.user_id, sc.character_name, sc.updated_at, c.data, c.system, c.source_url
                FROM server_characters sc
                JOIN characters c
                  ON c.user_id = sc.user_id AND c.character_name = sc.character_name
                WHERE sc.guild_id = ?
                ORDER BY sc.updated_at DESC
            ''', (str(guild_id),)).fetchall()
            result = []
            for row in rows:
                item = json.loads(row["data"])
                item.update({
                    "user_id": row["user_id"],
                    "name": row["character_name"],
                    "system": row["system"],
                    "source_url": row["source_url"],
                    "registered_at": row["updated_at"],
                })
                result.append(item)
            return result

    def save_character(self, user_id, char_name, system, char_data, source_url=None):
        user_id = str(user_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            # Set other characters for this user to inactive
            cursor.execute('UPDATE characters SET is_active = 0 WHERE user_id = ?', (user_id,))
            
            # If source_url is NOT provided, try to keep the existing one if it exists
            if source_url is None:
                cursor.execute('SELECT source_url FROM characters WHERE user_id = ? AND character_name = ?', (user_id, char_name))
                row = cursor.fetchone()
                if row:
                    source_url = row[0]

            # Insert or replace character
            cursor.execute('''
                INSERT OR REPLACE INTO characters (user_id, character_name, system, data, is_active, source_url)
                VALUES (?, ?, ?, ?, 1, ?)
            ''', (user_id, char_name, system, json.dumps(char_data), source_url))
            conn.commit()

    def get_active_character(self, user_id, channel_id=None, category_id=None):
        user_id = str(user_id)
        
        # 1. Check direct channel binding
        if channel_id:
            bound_name = self.get_binding(user_id, channel_id, 'channel')
            if bound_name:
                char = self.get_character(user_id, bound_name)
                if char: return char

        # 2. Check parent category binding
        if category_id:
            bound_name = self.get_binding(user_id, category_id, 'category')
            if bound_name:
                char = self.get_character(user_id, bound_name)
                if char: return char

        # 3. Fallback to global active
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT data, source_url, system, character_name FROM characters WHERE user_id = ? AND is_active = 1', (user_id,))
            row = cursor.fetchone()
            if row:
                data = json.loads(row[0])
                data["source_url"] = row[1]
                data["system"] = row[2]
                data["name"] = row[3]
                return data
            return None

    def get_character(self, user_id, char_name):
        user_id = str(user_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT data, system, source_url FROM characters WHERE user_id = ? AND character_name = ?', (user_id, char_name))
            row = cursor.fetchone()
            if row:
                data = json.loads(row[0])
                data["name"] = char_name
                data["system"] = row[1]
                data["source_url"] = row[2]
                return data
            return None

    def get_user_characters(self, user_id):
        user_id = str(user_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT character_name
                FROM characters
                WHERE user_id = ?
                ORDER BY is_active DESC, character_name COLLATE NOCASE ASC
            ''', (user_id,))
            return [row[0] for row in cursor.fetchall()]

    # Starship Operations
    def save_ship(self, user_id, ship_name, ship_data):
        user_id = str(user_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            # Set other ships for this user to inactive
            cursor.execute('UPDATE starships SET is_active = 0 WHERE user_id = ?', (user_id,))
            # Insert or replace ship
            cursor.execute('''
                INSERT OR REPLACE INTO starships (user_id, ship_name, data, is_active)
                VALUES (?, ?, ?, ?, 1)
            ''', (user_id, ship_name, json.dumps(ship_data)))
            conn.commit()

    def get_active_ship(self, user_id):
        user_id = str(user_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT data FROM starships WHERE user_id = ? AND is_active = 1', (user_id,))
            row = cursor.fetchone()
            if row:
                return json.loads(row[0])
            return None

    def get_ships(self, user_id):
        user_id = str(user_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT ship_name FROM starships WHERE user_id = ?', (user_id,))
            return [row[0] for row in cursor.fetchall()]

    def delete_ship(self, user_id, ship_name):
        user_id = str(user_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM starships WHERE user_id = ? AND ship_name = ?', (user_id, ship_name))
            conn.commit()

    # Tracker Operations
    def save_tracker(self, guild_id, tracker_data, channel_id="default"):
        guild_id = str(guild_id)
        channel_id = str(channel_id or "default")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('INSERT OR REPLACE INTO trackers (guild_id, channel_id, data) VALUES (?, ?, ?)', 
                          (guild_id, channel_id, json.dumps(tracker_data)))
            conn.commit()
        return True

    def get_tracker(self, guild_id, channel_id="default"):
        guild_id = str(guild_id)
        channel_id = str(channel_id or "default")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT data FROM trackers WHERE guild_id = ? AND channel_id = ?', (guild_id, channel_id))
            row = cursor.fetchone()
            
            if row and row[0]:
                try:
                    return json.loads(row[0])
                except (json.JSONDecodeError, TypeError, ValueError):
                    return None
            return None

    # Campaign Operations
    def save_campaign(self, guild_id, campaign_data):
        guild_id = str(guild_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('INSERT OR REPLACE INTO campaigns (guild_id, data) VALUES (?, ?)', (guild_id, json.dumps(campaign_data)))
            conn.commit()

    def get_campaign(self, guild_id):
        guild_id = str(guild_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT data FROM campaigns WHERE guild_id = ?', (guild_id,))
            row = cursor.fetchone()
            if row:
                return json.loads(row[0])
            return None

    # Logging Operations
    def log_message(self, guild_id, user_name, content):
        guild_id = str(guild_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO session_logs (guild_id, user_name, message_content)
                VALUES (?, ?, ?)
            ''', (guild_id, user_name, content))
            conn.commit()

    def get_recent_logs(self, guild_id, limit=50):
        guild_id = str(guild_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT timestamp, user_name, message_content 
                FROM session_logs 
                WHERE guild_id = ? 
                ORDER BY timestamp DESC 
                LIMIT ?
            ''', (guild_id, limit))
            rows = cursor.fetchall()
            # Return in chronological order
            return rows[::-1]

    def clear_logs(self, guild_id):
        guild_id = str(guild_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM session_logs WHERE guild_id = ?', (guild_id,))
            conn.commit()

    # Chat Support Operations
    def save_chat_message(self, guild_id, channel_id, author, content):
        guild_id, channel_id = str(guild_id), str(channel_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            # Insert message
            cursor.execute('''
                INSERT INTO chat_messages (guild_id, channel_id, author, content)
                VALUES (?, ?, ?, ?)
            ''', (guild_id, channel_id, author, content))
            
            # Prune old messages for this channel (keep last 50)
            cursor.execute('''
                DELETE FROM chat_messages 
                WHERE id IN (
                    SELECT id FROM chat_messages 
                    WHERE guild_id = ? AND channel_id = ?
                    ORDER BY timestamp DESC 
                    LIMIT -1 OFFSET 50
                )
            ''', (guild_id, channel_id))
            conn.commit()

    def get_recent_chat(self, guild_id, channel_id, limit=50):
        guild_id, channel_id = str(guild_id), str(channel_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT author, content, timestamp 
                FROM chat_messages 
                WHERE guild_id = ? AND channel_id = ?
                ORDER BY timestamp DESC 
                LIMIT ?
            ''', (guild_id, channel_id, limit))
            rows = cursor.fetchall()
            # Map to list of dicts and reverse (chronological)
            return [{"author": r[0], "content": r[1], "timestamp": r[2]} for r in rows][::-1]

    def get_active_channels(self, guild_id):
        guild_id = str(guild_id)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT DISTINCT channel_id
                FROM chat_messages 
                WHERE guild_id = ?
            ''', (guild_id,))
            return [row[0] for row in cursor.fetchall()]

    def list_linked_sheet_characters(self):
        """Return character records whose public Google Sheet can be refreshed."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT user_id, character_name, system, data, source_url
                FROM characters
                WHERE source_url LIKE '%docs.google.com/spreadsheets%'
            ''')
            result = []
            for user_id, name, system, data, source_url in cursor.fetchall():
                character = json.loads(data)
                character.update({
                    "user_id": user_id,
                    "name": name,
                    "system": system,
                    "source_url": source_url,
                })
                result.append(character)
            return result

    # Character Journal Operations
    def save_character_journal(self, guild_id, channel_id, user_id, name, appearance=""):
        with self._get_connection() as conn:
            conn.execute('''
                INSERT INTO character_journals (
                    guild_id, channel_id, user_id, character_name, appearance, updated_at
                ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(guild_id, channel_id, user_id) DO UPDATE SET
                    character_name = excluded.character_name,
                    appearance = excluded.appearance,
                    portrait_url = '',
                    summary = '',
                    event_count = 0,
                    summary_message_id = '',
                    updated_at = CURRENT_TIMESTAMP
            ''', (str(guild_id), str(channel_id), str(user_id), str(name), str(appearance or "")))
            conn.execute('''
                DELETE FROM character_journal_events
                WHERE guild_id = ? AND channel_id = ? AND user_id = ?
            ''', (str(guild_id), str(channel_id), str(user_id)))
            conn.commit()

    def rename_character(self, user_id, old_name, new_name):
        """Rename a character and retain its channel and server references."""
        user_id = str(user_id)
        old_name, new_name = str(old_name), str(new_name)
        if not new_name or old_name == new_name:
            return False
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT 1 FROM characters WHERE user_id = ? AND character_name = ?',
                (user_id, old_name),
            )
            if not cursor.fetchone():
                return False
            cursor.execute(
                'SELECT 1 FROM characters WHERE user_id = ? AND character_name = ?',
                (user_id, new_name),
            )
            if cursor.fetchone():
                cursor.execute(
                    'DELETE FROM characters WHERE user_id = ? AND character_name = ?',
                    (user_id, old_name),
                )
            else:
                cursor.execute(
                    'UPDATE characters SET character_name = ? WHERE user_id = ? AND character_name = ?',
                    (new_name, user_id, old_name),
                )
            cursor.execute(
                'UPDATE character_bindings SET character_name = ? WHERE user_id = ? AND character_name = ?',
                (new_name, user_id, old_name),
            )
            cursor.execute('''
                INSERT OR REPLACE INTO server_characters (
                    guild_id, user_id, character_name, updated_at
                )
                SELECT guild_id, user_id, ?, CURRENT_TIMESTAMP
                FROM server_characters
                WHERE user_id = ? AND character_name = ?
            ''', (new_name, user_id, old_name))
            cursor.execute(
                'DELETE FROM server_characters WHERE user_id = ? AND character_name = ?',
                (user_id, old_name),
            )
            conn.commit()
        return True

    def get_character_journal(self, guild_id, channel_id, user_id):
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute('''
                SELECT * FROM character_journals
                WHERE guild_id = ? AND channel_id = ? AND user_id = ?
            ''', (str(guild_id), str(channel_id), str(user_id))).fetchone()
            return dict(row) if row else None

    def list_character_journals(self, guild_id, channel_id):
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute('''
                SELECT * FROM character_journals
                WHERE guild_id = ? AND channel_id = ?
                ORDER BY character_name COLLATE NOCASE
            ''', (str(guild_id), str(channel_id))).fetchall()
            return [dict(row) for row in rows]

    def list_server_character_journals(self, guild_id):
        """Return all channel-specific journals in a server, newest first."""
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute('''
                SELECT * FROM character_journals
                WHERE guild_id = ?
                ORDER BY updated_at DESC, character_name COLLATE NOCASE
            ''', (str(guild_id),)).fetchall()
            return [dict(row) for row in rows]

    def add_character_journal_event(self, guild_id, channel_id, user_id, content, message_id=None):
        with self._get_connection() as conn:
            cursor = conn.execute('''
                INSERT OR IGNORE INTO character_journal_events (
                    guild_id, channel_id, user_id, message_id, content
                ) VALUES (?, ?, ?, ?, ?)
            ''', (str(guild_id), str(channel_id), str(user_id),
                  str(message_id) if message_id is not None else None, str(content)))
            if cursor.rowcount:
                conn.execute('''
                    UPDATE character_journals
                    SET event_count = event_count + 1, updated_at = CURRENT_TIMESTAMP
                    WHERE guild_id = ? AND channel_id = ? AND user_id = ?
                ''', (str(guild_id), str(channel_id), str(user_id)))
            count = conn.execute('''
                SELECT event_count FROM character_journals
                WHERE guild_id = ? AND channel_id = ? AND user_id = ?
            ''', (str(guild_id), str(channel_id), str(user_id))).fetchone()
            conn.commit()
            return count[0] if count else 0

    def get_character_journal_events(self, guild_id, channel_id, user_id, limit=12):
        with self._get_connection() as conn:
            rows = conn.execute('''
                SELECT content FROM character_journal_events
                WHERE guild_id = ? AND channel_id = ? AND user_id = ?
                ORDER BY id DESC LIMIT ?
            ''', (str(guild_id), str(channel_id), str(user_id), int(limit))).fetchall()
            return [row[0] for row in reversed(rows)]

    def update_character_journal_card(self, guild_id, channel_id, user_id, *, summary=None,
                                      portrait_url=None, summary_message_id=None):
        assignments, values = [], []
        for column, value in (("summary", summary), ("portrait_url", portrait_url),
                              ("summary_message_id", summary_message_id)):
            if value is not None:
                assignments.append(f"{column} = ?")
                values.append(str(value))
        if not assignments:
            return
        assignments.append("updated_at = CURRENT_TIMESTAMP")
        values.extend((str(guild_id), str(channel_id), str(user_id)))
        with self._get_connection() as conn:
            conn.execute(f'''UPDATE character_journals SET {', '.join(assignments)}
                WHERE guild_id = ? AND channel_id = ? AND user_id = ?''', values)
            conn.commit()
