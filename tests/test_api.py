import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.database import Database


class ApiSmokeTests(unittest.TestCase):
    def test_setup_permissions_and_websocket_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "smoke.db")
            with patch.dict(os.environ, {"DATABASE_PATH": path}):
                from app import main

            if main.database.path == Path(path):
                main.database.close()
            database = Database(path)
            with patch.object(main, "database", database), patch.object(main.mqtt_manager, "database", database):
                with TestClient(main.app, base_url="http://testserver") as client:
                    headers = {"origin": "http://testserver"}
                    admin = {"username": "owner", "password": "admin-password-123"}
                    self.assertEqual(client.get("/").headers["cache-control"], "no-cache")
                    self.assertEqual(client.get("/static/app.js").headers["cache-control"], "no-cache")
                    self.assertTrue(client.get("/api/auth/setup-status").json()["setup_required"])
                    self.assertEqual(client.get("/api/status").status_code, 401)
                    self.assertEqual(client.post("/api/auth/setup", json=admin).status_code, 403)
                    self.assertEqual(client.post("/api/auth/setup", json=admin, headers=headers).status_code, 200)
                    admin_token = client.cookies.get(main.SESSION_COOKIE)
                    invalid = {
                        "host": "private-host", "client_id": "test", "password": "private-password",
                    }
                    with self.assertLogs("app.main", level="WARNING") as logs:
                        invalid_response = client.post("/api/connect", json=invalid, headers=headers)
                    self.assertEqual(invalid_response.status_code, 422)
                    self.assertIn("password_requires_username", logs.output[0])
                    self.assertNotIn("private-host", logs.output[0])
                    self.assertNotIn("private-password", logs.output[0])
                    user = {"username": "operator", "password": "operator-password-123", "role": "user"}
                    user_response = client.post("/api/auth/users", json=user, headers=headers)
                    self.assertEqual(user_response.status_code, 200)
                    user_id = user_response.json()["id"]
                    self.assertEqual(client.post("/api/auth/login", json=user, headers=headers).status_code, 200)
                    self.assertEqual(client.get("/api/auth/users").status_code, 403)

                    with client.websocket_connect("/ws/stream", headers=headers) as websocket:
                        self.assertEqual(websocket.receive_json()["type"], "connection_status")
                        client.cookies.clear()
                        client.cookies.set(main.SESSION_COOKIE, admin_token, domain="testserver.local", path="/")
                        response = client.put(
                            f"/api/auth/users/{user_id}/password",
                            json={"password": "another-password-123"}, headers=headers,
                        )
                        self.assertEqual(response.status_code, 200)
                        with self.assertRaises(WebSocketDisconnect) as closed:
                            websocket.receive_json()
                        self.assertEqual(closed.exception.code, 4401)
                    self.assertEqual(client.post("/api/auth/login", json=user, headers=headers).status_code, 401)
                    self.assertEqual(client.get("/api/auth/me").json()["username"], "owner")
                    with client.websocket_connect("/ws/stream", headers=headers) as websocket:
                        websocket.receive_json()
                        database.connection.execute(
                            "UPDATE sessions SET expires_at = 0 WHERE token_hash = ?",
                            (main.hash_session_token(admin_token),),
                        )
                        database.connection.commit()
                        websocket.send_text("check expiry")
                        with self.assertRaises(WebSocketDisconnect) as closed:
                            websocket.receive_json()
                        self.assertEqual(closed.exception.code, 4401)

                    self.assertEqual(client.post("/api/auth/login", json=admin, headers=headers).status_code, 200)
                    with client.websocket_connect("/ws/stream", headers=headers) as websocket:
                        websocket.receive_json()
                        self.assertEqual(client.post("/api/auth/logout", headers=headers).status_code, 200)
                        with self.assertRaises(WebSocketDisconnect) as closed:
                            websocket.receive_json()
                        self.assertEqual(closed.exception.code, 4401)


if __name__ == "__main__":
    unittest.main()
