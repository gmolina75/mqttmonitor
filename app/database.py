import sqlite3
import time
from pathlib import Path
from typing import Any

from app.auth import hash_password


class Database:
    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row

    def initialize(self) -> None:
        with self.connection:
            self.connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    username TEXT,
                    password TEXT,
                    client_id TEXT NOT NULL,
                    protocol_version TEXT NOT NULL DEFAULT '3.1.1',
                    subscribe_sys INTEGER NOT NULL DEFAULT 1,
                    use_tls INTEGER NOT NULL DEFAULT 0,
                    tls_insecure INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS recent_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    qos INTEGER NOT NULL,
                    retain INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                """
            )
            columns = {
                row["name"] for row in self.connection.execute("PRAGMA table_info(profiles)")
            }
            if "protocol_version" not in columns:
                self.connection.execute(
                    "ALTER TABLE profiles ADD COLUMN protocol_version TEXT NOT NULL DEFAULT '3.1.1'"
                )
            if "subscribe_sys" not in columns:
                self.connection.execute(
                    "ALTER TABLE profiles ADD COLUMN subscribe_sys INTEGER NOT NULL DEFAULT 1"
                )

    def has_users(self) -> bool:
        return self.connection.execute("SELECT EXISTS(SELECT 1 FROM users)").fetchone()[0] == 1

    def create_initial_admin(self, username: str, password: str) -> dict[str, Any] | None:
        password_hash = hash_password(password)
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            has_users = self.connection.execute(
                "SELECT EXISTS(SELECT 1 FROM users)"
            ).fetchone()[0]
            if has_users:
                self.connection.rollback()
                return None
            cursor = self.connection.execute(
                """INSERT INTO users (username, password_hash, role, created_at)
                   VALUES (?, ?, 'admin', ?)""",
                (username, password_hash, int(time.time())),
            )
            user_id = cursor.lastrowid
            self.connection.commit()
        except sqlite3.IntegrityError:
            self.connection.rollback()
            return None
        return self.get_user(user_id)

    def create_user(self, username: str, password_hash: str, role: str) -> dict[str, Any]:
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO users (username, password_hash, role, created_at)
                   VALUES (?, ?, ?, ?)""",
                (username, password_hash, role, int(time.time())),
            )
        return self.get_user(cursor.lastrowid)

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT id, username, role, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT id, username, password_hash, role FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        return dict(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT id, username, role, created_at FROM users ORDER BY username"
        ).fetchall()
        return [dict(row) for row in rows]

    def create_session(self, token_hash: str, user_id: int, expires_at: int) -> None:
        with self.connection:
            self.connection.execute(
                "DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),)
            )
            self.connection.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                (token_hash, user_id, expires_at),
            )

    def get_session_user(self, token_hash: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            """SELECT users.id, users.username, users.role
               FROM sessions JOIN users ON users.id = sessions.user_id
               WHERE sessions.token_hash = ? AND sessions.expires_at > ?""",
            (token_hash, int(time.time())),
        ).fetchone()
        return dict(row) if row else None

    def delete_session(self, token_hash: str) -> None:
        with self.connection:
            self.connection.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (token_hash,)
            )

    def delete_user_sessions(self, user_id: int) -> None:
        with self.connection:
            self.connection.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def update_user_role(self, user_id: int, role: str) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            current = self.connection.execute(
                "SELECT role FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if current is None:
                self.connection.rollback()
                return
            if current["role"] == "admin" and role != "admin":
                admin_count = self.admin_count()
                if admin_count <= 1:
                    self.connection.rollback()
                    raise ValueError("No se puede quitar el último administrador.")
            self.connection.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def update_user_password(self, user_id: int, password_hash: str) -> None:
        with self.connection:
            self.connection.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id)
            )
            self.connection.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def delete_user(self, user_id: int) -> None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            current = self.connection.execute(
                "SELECT role FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if current is None:
                self.connection.rollback()
                return
            if current["role"] == "admin" and self.admin_count() <= 1:
                self.connection.rollback()
                raise ValueError("No se puede eliminar el último administrador.")
            self.connection.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            self.connection.execute("DELETE FROM users WHERE id = ?", (user_id,))
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def admin_count(self) -> int:
        return self.connection.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'admin'"
        ).fetchone()[0]

    def list_profiles(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT id, name, host, port, username, client_id, protocol_version, subscribe_sys, use_tls,
                      tls_insecure, password IS NOT NULL AND password != '' AS has_password
               FROM profiles ORDER BY name"""
        ).fetchall()
        return [dict(row) for row in rows]

    def save_profile(self, values: dict[str, Any]) -> dict[str, Any]:
        existing = self.connection.execute(
            "SELECT id, username, password FROM profiles WHERE name = ?", (values["name"],)
        ).fetchone()
        if values["clear_password"]:
            password = None
        elif values["password"] is not None:
            password = values["password"]
        else:
            password = (
                existing["password"]
                if existing and existing["username"] == values["username"]
                else None
            )

        with self.connection:
            if existing:
                self.connection.execute(
                    """UPDATE profiles SET host=?, port=?, username=?, password=?,
                       client_id=?, protocol_version=?, subscribe_sys=?, use_tls=?, tls_insecure=? WHERE id=?""",
                    (
                        values["host"], values["port"], values["username"], password,
                        values["client_id"], values["protocol_version"], values["subscribe_sys"], values["use_tls"], values["tls_insecure"],
                        existing["id"],
                    ),
                )
            else:
                self.connection.execute(
                    """INSERT INTO profiles
                       (name, host, port, username, password, client_id, protocol_version, subscribe_sys, use_tls, tls_insecure)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        values["name"], values["host"], values["port"], values["username"],
                        password, values["client_id"], values["protocol_version"], values["subscribe_sys"], values["use_tls"], values["tls_insecure"],
                    ),
                )
        return next(profile for profile in self.list_profiles() if profile["name"] == values["name"])

    def load_profile(self, profile_id: int) -> dict[str, Any] | None:
        row = self.connection.execute(
            """SELECT id, name, host, port, username, password, client_id, protocol_version, subscribe_sys, use_tls,
                      tls_insecure FROM profiles WHERE id = ?""",
            (profile_id,),
        ).fetchone()
        return dict(row) if row else None

    def save_message(self, message: dict[str, Any], limit: int = 500) -> None:
        with self.connection:
            self.connection.execute(
                """INSERT INTO recent_messages (timestamp, topic, payload, qos, retain)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    message["timestamp"], message["topic"], message["payload"],
                    message["qos"], message["retain"],
                ),
            )
            self.connection.execute(
                "DELETE FROM recent_messages WHERE id NOT IN "
                "(SELECT id FROM recent_messages ORDER BY id DESC LIMIT ?)",
                (limit,),
            )

    def close(self) -> None:
        self.connection.close()
