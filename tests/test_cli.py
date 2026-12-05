import contextlib
import io
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.cli import ApiError, MonitorApi, connection_config, menu


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.url = f"http://127.0.0.1:{port}"
        env = os.environ.copy()
        env["DATABASE_PATH"] = str(Path(cls.directory.name) / "cli.db")
        cls.server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        cls.addClassCleanup(cls.stop_server)
        api = MonitorApi(cls.url)
        for _ in range(100):
            if cls.server.poll() is not None:
                raise RuntimeError("El servidor de pruebas terminó antes de iniciar.")
            try:
                api.request("GET", "/api/auth/setup-status")
                break
            except ApiError:
                time.sleep(0.1)
        else:
            raise RuntimeError("El servidor de pruebas no respondió.")

    @classmethod
    def stop_server(cls):
        cls.server.terminate()
        try:
            cls.server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.server.kill()
            cls.server.wait(timeout=10)

    def test_api_session_profile_websocket_and_logout(self):
        api = MonitorApi(self.url)
        self.assertTrue(api.request("GET", "/api/auth/setup-status")["setup_required"])
        credentials = {"username": "owner", "password": "test-password-123"}
        self.assertEqual(api.request("POST", "/api/auth/setup", credentials)["user"]["role"], "admin")
        profile = api.request("POST", "/api/profiles", {
            "name": "local", "host": "localhost", "client_id": "cli-test",
            "use_tls": False, "tls_insecure": False,
        })
        self.assertEqual(api.request("GET", "/api/profiles")[0]["id"], profile["id"])
        self.assertEqual(api.request("GET", "/api/status")["state"], "disconnected")

        output = []

        def capture(*args, **kwargs):
            output.append(args[0])
            if len(output) == 2:
                raise KeyboardInterrupt

        with patch("builtins.print", side_effect=capture):
            api.events()
        self.assertIn('"type": "connection_status"', output[1])

        api.request("POST", "/api/auth/logout")
        with self.assertRaisesRegex(ApiError, "HTTP 401"):
            api.request("GET", "/api/status")
        with self.assertRaisesRegex(ApiError, "HTTP 401"):
            api.request("POST", "/api/auth/login", {"username": "owner", "password": "wrong-password-123"})
        self.assertEqual(api.request("POST", "/api/auth/login", credentials)["user"]["username"], "owner")

    def test_connection_config_disables_insecure_without_tls(self):
        with patch("builtins.input", side_effect=["host", "", "", "", "", "n", "s"]):
            config = connection_config()
        self.assertFalse(config["use_tls"])
        self.assertFalse(config["tls_insecure"])
        self.assertTrue(config["subscribe_sys"])

    def test_menu_surfaces_api_failure(self):
        api = MonitorApi(self.url)
        with patch("builtins.input", side_effect=["1", "0"]), contextlib.redirect_stderr(io.StringIO()) as errors:
            menu(api, {"id": 1, "role": "user"})
        self.assertIn("HTTP 401", errors.getvalue())

    def test_rejects_url_with_credentials_or_path(self):
        for url in ("http://user:pass@localhost:8000", "http://localhost:8000/path"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                MonitorApi(url)


if __name__ == "__main__":
    unittest.main()
