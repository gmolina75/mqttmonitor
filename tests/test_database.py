import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.database import Database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(str(Path(self.temp_dir.name) / "monitor.db"))
        self.database.initialize()

    def tearDown(self):
        self.database.close()
        self.temp_dir.cleanup()

    def test_profile_listing_never_returns_password(self):
        saved = self.database.save_profile(
            {
                "name": "local",
                "host": "localhost",
                "port": 1883,
                "username": "monitor",
                "password": "do-not-return",
                "client_id": "monitor-test",
                "protocol_version": "3.1.1",
                "subscribe_sys": True,
                "use_tls": False,
                "tls_insecure": False,
                "clear_password": False,
            }
        )

        self.assertNotIn("password", saved)
        self.assertTrue(saved["has_password"])
        self.assertNotIn("do-not-return", repr(self.database.list_profiles()))

    def test_blank_password_update_preserves_saved_credential(self):
        values = {
            "name": "local",
            "host": "localhost",
            "port": 1883,
            "username": "monitor",
            "password": "secret",
            "client_id": "monitor-test",
            "protocol_version": "3.1.1",
            "subscribe_sys": True,
            "use_tls": False,
            "tls_insecure": False,
            "clear_password": False,
        }
        self.database.save_profile(values)
        values["host"] = "broker.local"
        values["password"] = None

        self.database.save_profile(values)

        profile = self.database.load_profile(1)
        self.assertEqual(profile["host"], "broker.local")
        self.assertEqual(profile["password"], "secret")

    def test_recent_messages_are_bounded(self):
        for index in range(5):
            self.database.save_message(
                {
                    "timestamp": str(index),
                    "topic": "test",
                    "payload": str(index),
                    "qos": 0,
                    "retain": False,
                },
                limit=3,
            )

        rows = self.database.connection.execute(
            "SELECT payload FROM recent_messages ORDER BY id"
        ).fetchall()
        self.assertEqual([row["payload"] for row in rows], ["2", "3", "4"])

    def test_profile_does_not_reuse_password_for_a_different_username(self):
        values = {
            "name": "local", "host": "localhost", "port": 1883,
            "username": "first", "password": "secret", "client_id": "test",
            "protocol_version": "3.1.1",
            "subscribe_sys": True,
            "use_tls": False, "tls_insecure": False, "clear_password": False,
        }
        self.database.save_profile(values)
        values.update(username="second", password=None)
        self.database.save_profile(values)

        self.assertIsNone(self.database.load_profile(1)["password"])

    def test_existing_profiles_migrate_and_new_version_persists(self):
        path = Path(self.temp_dir.name) / "legacy.db"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                """CREATE TABLE profiles (
                    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, host TEXT NOT NULL,
                    port INTEGER NOT NULL, username TEXT, password TEXT, client_id TEXT NOT NULL,
                    use_tls INTEGER NOT NULL, tls_insecure INTEGER NOT NULL
                )"""
            )
            connection.execute(
                "INSERT INTO profiles VALUES (1, 'old', 'localhost', 1883, 'user', 'secret', 'client', 0, 0)"
            )
        legacy = Database(str(path))
        try:
            legacy.initialize()
            legacy.initialize()
            profile = legacy.load_profile(1)
            self.assertEqual(profile["protocol_version"], "3.1.1")
            self.assertTrue(profile["subscribe_sys"])
            self.assertEqual(profile["password"], "secret")
            values = {**profile, "protocol_version": "5.0", "subscribe_sys": False, "clear_password": False}
            values["password"] = None
            legacy.save_profile(values)
            self.assertEqual(legacy.load_profile(1)["protocol_version"], "5.0")
            self.assertFalse(legacy.load_profile(1)["subscribe_sys"])
            self.assertEqual(legacy.load_profile(1)["password"], "secret")
            self.assertEqual(legacy.list_profiles()[0]["protocol_version"], "5.0")
            self.assertFalse(legacy.list_profiles()[0]["subscribe_sys"])
        finally:
            legacy.close()


if __name__ == "__main__":
    unittest.main()
