import sqlite3
from pathlib import Path
import config

def connect():
    Path(config.DB).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(config.DB, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA busy_timeout=15000')
    return db

def init_db():
    with connect() as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS instances (id INTEGER PRIMARY KEY, seller_name TEXT NOT NULL, phone_number TEXT, instance_name TEXT UNIQUE NOT NULL, token TEXT NOT NULL, gateway_id TEXT, connection_status TEXT NOT NULL DEFAULT 'disconnected', monitoring_enabled INTEGER NOT NULL DEFAULT 1, last_activity_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY, instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE, remote_id TEXT NOT NULL, contact_name TEXT, contact_phone TEXT, last_message_at TEXT, last_analysis_at TEXT, analysis_state TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(instance_id,remote_id));
        CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, external_message_id TEXT NOT NULL, direction TEXT NOT NULL, message_type TEXT NOT NULL, content TEXT, timestamp TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(conversation_id, external_message_id));
        CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY, conversation_id INTEGER REFERENCES conversations(id) ON DELETE CASCADE, instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE, rule_code TEXT NOT NULL, severity TEXT NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL, recommended_action TEXT NOT NULL, evidence TEXT NOT NULL, evidence_key TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, resolved_at TEXT);
        CREATE TABLE IF NOT EXISTS conversation_aliases (instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE, remote_id TEXT NOT NULL, conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, PRIMARY KEY(instance_id,remote_id));
        CREATE INDEX IF NOT EXISTS idx_messages_conversation_time ON messages(conversation_id,timestamp DESC);
        CREATE INDEX IF NOT EXISTS idx_alerts_status ON alerts(status,severity);
        CREATE INDEX IF NOT EXISTS idx_alerts_lookup ON alerts(instance_id,conversation_id,rule_code,status);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        ''')
        db.executemany('INSERT OR IGNORE INTO settings VALUES (?,?)', config.DEFAULTS.items())

def settings(db):
    return dict(db.execute('SELECT key,value FROM settings').fetchall())
