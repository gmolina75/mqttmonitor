import argparse
import getpass
import http.cookiejar
import json
import sys
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlsplit

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as websocket_connect


class ApiError(Exception):
    pass


class MonitorApi:
    def __init__(self, base_url: str):
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("La URL debe ser un origen HTTP o HTTPS, sin ruta ni credenciales.")
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.websocket_url = f"{'wss' if parsed.scheme == 'https' else 'ws'}://{parsed.netloc}/ws/stream"
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            self.origin + path, data=data, method=method,
            headers={"Origin": self.origin, "Content-Type": "application/json"},
        )
        try:
            with self.opener.open(request, timeout=10) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                try:
                    detail = json.load(error).get("detail")
                except (ValueError, AttributeError):
                    detail = None
            if isinstance(detail, list):
                detail = "; ".join(item.get("msg", "Datos inválidos") for item in detail)
            raise ApiError(f"HTTP {error.code}: {detail or error.reason}") from error
        except urllib.error.URLError as error:
            raise ApiError(f"No se pudo contactar al monitor: {error.reason}") from error
        except OSError as error:
            raise ApiError(f"No se pudo contactar al monitor: {error}") from error

    def events(self):
        request = urllib.request.Request(self.origin + "/ws/stream")
        self.cookies.add_cookie_header(request)
        cookie = request.get_header("Cookie")
        if not cookie:
            raise ApiError("No hay una sesión activa para recibir eventos.")
        try:
            with websocket_connect(
                self.websocket_url, origin=self.origin,
                additional_headers={"Cookie": cookie}, open_timeout=10,
                max_size=None,
            ) as socket:
                print("Eventos en vivo; pulsa Ctrl+C para volver al menú.")
                while True:
                    print(json.dumps(json.loads(socket.recv()), ensure_ascii=False))
        except KeyboardInterrupt:
            print("\nFin de eventos.")
        except (OSError, WebSocketException, ValueError) as error:
            raise ApiError(f"Se interrumpió el flujo de eventos: {error}") from error


def prompt(label: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default is not None else ""
    value = input(f"{label}{suffix}: ")
    return value if value or default is None else default


def yes_no(label: str, default: bool = False) -> bool:
    while True:
        value = prompt(f"{label} (s/n)", "s" if default else "n").strip().lower()
        if value in ("s", "si", "sí"):
            return True
        if value == "n":
            return False
        print("Responde s o n.")


def number(label: str, default: int | None = None) -> int:
    while True:
        value = prompt(label, str(default) if default is not None else None)
        try:
            return int(value)
        except ValueError:
            print("Introduce un número entero.")


def connection_config() -> dict:
    host = prompt("Host")
    port = number("Puerto", 1883)
    client_id = prompt("ID de cliente", f"monitor-cli-{uuid.uuid4().hex[:8]}")
    protocol = prompt("Versión MQTT (3.1.1 o 5.0)", "3.1.1")
    username = prompt("Usuario del broker (opcional)") or None
    password = getpass.getpass("Contraseña del broker (opcional): ") if username else None
    use_tls = yes_no("Usar TLS")
    insecure = yes_no("Omitir verificación del certificado") if use_tls else False
    subscribe_sys = yes_no("Suscribir métricas $SYS", True)
    return {
        "host": host, "port": port, "client_id": client_id,
        "protocol_version": protocol, "username": username, "password": password or None,
        "use_tls": use_tls, "tls_insecure": insecure, "subscribe_sys": subscribe_sys,
    }


def show(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def authenticate(api: MonitorApi) -> dict:
    setup = api.request("GET", "/api/auth/setup-status")["setup_required"]
    print("Crear administrador inicial" if setup else "Iniciar sesión")
    credentials = {
        "username": prompt("Usuario"),
        "password": getpass.getpass("Contraseña: "),
    }
    return api.request("POST", "/api/auth/setup" if setup else "/api/auth/login", credentials)["user"]


def menu(api: MonitorApi, user: dict) -> None:
    options = {
        "1": "Estado y métricas", "2": "Conectar broker", "3": "Desconectar",
        "4": "Guardar perfil", "5": "Listar perfiles", "6": "Conectar perfil",
        "7": "Suscribir tópico", "8": "Cancelar suscripción", "9": "Publicar",
        "10": "Escuchar eventos", "0": "Salir",
    }
    if user["role"] == "admin":
        options.update({
            "11": "Listar usuarios", "12": "Crear usuario", "13": "Cambiar rol",
            "14": "Restablecer contraseña", "15": "Eliminar usuario",
        })
    while True:
        print("\n" + " | ".join(f"{key}: {value}" for key, value in options.items()))
        choice = prompt("Opción").strip()
        if choice == "0":
            return
        try:
            if choice == "1":
                show(api.request("GET", "/api/status"))
            elif choice == "2":
                show(api.request("POST", "/api/connect", connection_config()))
                print("La conexión es asíncrona; consulta el estado o escucha eventos.")
            elif choice == "3":
                show(api.request("POST", "/api/disconnect"))
            elif choice == "4":
                name = prompt("Nombre del perfil")
                config = connection_config()
                config["name"] = name
                if config["username"] and config["password"] is None:
                    config["clear_password"] = yes_no("Eliminar contraseña previamente guardada")
                show(api.request("POST", "/api/profiles", config))
            elif choice == "5":
                show(api.request("GET", "/api/profiles"))
            elif choice == "6":
                profile_id = number("ID del perfil")
                show(api.request("POST", f"/api/profiles/{profile_id}/connect"))
                print("La conexión es asíncrona; consulta el estado o escucha eventos.")
            elif choice == "7":
                show(api.request("POST", "/api/subscribe", {
                    "topic": prompt("Filtro del tópico"), "qos": number("QoS", 0),
                }))
            elif choice == "8":
                show(api.request("POST", "/api/unsubscribe", {"topic": prompt("Filtro del tópico")}))
            elif choice == "9":
                show(api.request("POST", "/api/publish", {
                    "topic": prompt("Tópico"), "payload": prompt("Mensaje"),
                    "qos": number("QoS", 0), "retain": yes_no("Retener"),
                }))
            elif choice == "10":
                api.events()
            elif choice == "11" and user["role"] == "admin":
                show(api.request("GET", "/api/auth/users"))
            elif choice == "12" and user["role"] == "admin":
                show(api.request("POST", "/api/auth/users", {
                    "username": prompt("Usuario"), "password": getpass.getpass("Contraseña: "),
                    "role": prompt("Rol (user o admin)", "user"),
                }))
            elif choice == "13" and user["role"] == "admin":
                user_id = number("ID del usuario")
                show(api.request("PATCH", f"/api/auth/users/{user_id}", {
                    "role": prompt("Rol (user o admin)"),
                }))
            elif choice == "14" and user["role"] == "admin":
                user_id = number("ID del usuario")
                show(api.request("PUT", f"/api/auth/users/{user_id}/password", {
                    "password": getpass.getpass("Nueva contraseña: "),
                }))
                if user_id == user["id"]:
                    print("Tu sesión fue revocada; inicia sesión nuevamente.")
                    return
            elif choice == "15" and user["role"] == "admin":
                user_id = number("ID del usuario")
                if yes_no(f"Eliminar usuario {user_id}"):
                    show(api.request("DELETE", f"/api/auth/users/{user_id}"))
            else:
                print("Opción no válida.")
        except ApiError as error:
            print(f"Error: {error}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Consola del monitor MQTT mediante su API.")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Origen del servidor web")
    args = parser.parse_args(argv)
    try:
        api = MonitorApi(args.url)
        user = authenticate(api)
        print(f"Sesión iniciada: {user['username']} ({user['role']}).")
        try:
            menu(api, user)
        finally:
            if list(api.cookies):
                try:
                    api.request("POST", "/api/auth/logout")
                except ApiError as error:
                    print(f"No se pudo cerrar la sesión: {error}", file=sys.stderr)
    except (ApiError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nSalida.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
