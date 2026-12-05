import tempfile
import unittest
from pathlib import Path

from app.auth import hash_password, hash_session_token, new_session_token, verify_password
from app.database import Database


class AuthenticationTests(unittest.TestCase):
    def test_password_hash_verifies_without_storing_plaintext(self):
        password = "a-long-test-password"
        encoded = hash_password(password)

        self.assertNotEqual(encoded, password)
        self.assertTrue(verify_password(password, encoded))
        self.assertFalse(verify_password("incorrect-password", encoded))

    def test_session_tokens_are_random_and_stored_as_hashes(self):
        first = new_session_token()
        second = new_session_token()

        self.assertNotEqual(first, second)
        self.assertNotEqual(first, hash_session_token(first))


class UserDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(str(Path(self.temp_dir.name) / "users.db"))
        self.database.initialize()

    def tearDown(self):
        self.database.close()
        self.temp_dir.cleanup()

    def test_only_one_initial_admin_can_be_created(self):
        admin = self.database.create_initial_admin("owner", "first-admin-password")

        self.assertIsNotNone(admin)
        self.assertEqual(admin["role"], "admin")
        self.assertIsNone(
            self.database.create_initial_admin("second", "another-admin-password")
        )
        stored = self.database.get_user_by_username("owner")
        self.assertNotEqual(stored["password_hash"], "first-admin-password")

    def test_last_admin_cannot_be_demoted_or_deleted(self):
        admin = self.database.create_initial_admin("owner", "first-admin-password")

        with self.assertRaises(ValueError):
            self.database.update_user_role(admin["id"], "user")
        with self.assertRaises(ValueError):
            self.database.delete_user(admin["id"])

        self.assertEqual(self.database.admin_count(), 1)


if __name__ == "__main__":
    unittest.main()
