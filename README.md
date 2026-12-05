# Mosquitto MQTT Monitor

Consola web para brokers MQTT, incluido Eclipse Mosquitto. Admite MQTT 3.1.1 y 5.0 por TCP/TLS, métricas `$SYS` cuando el broker las ofrece, suscripciones en vivo, publicación y perfiles guardados localmente en SQLite.

Página del proyecto: <https://gmolina75.github.io/mqttmonitor/>.

## Requisitos

- Python 3.11 o superior
- Un broker MQTT accesible desde la máquina donde se ejecuta la aplicación
- Una conexión MQTT por TCP o TLS; MQTT sobre WebSockets y certificados de cliente no están disponibles

Selecciona la versión MQTT compatible con tu broker al conectar o guardar un perfil; el valor predeterminado y el de los perfiles existentes es 3.1.1. Las métricas se obtienen de `$SYS/broker/#`, un árbol común en Mosquitto pero no estandarizado: otros brokers pueden publicar métricas distintas, restringirlas o no ofrecerlas. Si el broker no permite esta suscripción, desmarca la suscripción automática a `$SYS` en la conexión o el perfil. La publicación y las suscripciones normales no dependen de esas métricas.

Para guardar una configuración, escribe un nombre y pulsa **Guardar perfil**; el resultado aparece en el mismo diálogo. Si el broker no responde, se muestra un aviso y se reintenta automáticamente hasta pulsar **Desconectar**. La conexión directa es asíncrona: «Intentando conectar» no significa que el broker haya aceptado la conexión.

La opción de omitir la verificación del certificado solo se puede seleccionar con TLS activado; al desactivar TLS se desmarca automáticamente. Por defecto, la verificación permanece habilitada.

## Ejecución local

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

Abre <http://localhost:8000>. La base de datos se crea en `data/monitor.db` por defecto. Cambia la ubicación con `DATABASE_PATH`.

## Consola de comandos

Con el servidor web ejecutándose, abre otra terminal en la carpeta del proyecto y ejecuta:

```powershell
python -m app.cli
```

Inicia sesión con la misma cuenta de la interfaz web; si es la primera vez, la consola permite crear el administrador. El menú permite gestionar perfiles, conectar y desconectar el broker, consultar estado y métricas, suscribirse, publicar y administrar usuarios. **Escuchar eventos** muestra mensajes, cambios de estado y errores en vivo; pulsa Ctrl+C para volver al menú. Las contraseñas se solicitan sin mostrarse y no se pasan como argumentos.

La consola utiliza la misma API y conexión MQTT global que la web: conectar o desconectar afecta a ambas. Para otro servidor, usa `python -m app.cli --url https://monitor.example.com`. Utiliza HTTPS para conexiones remotas: las credenciales y la sesión viajan por esa conexión. El servidor debe estar ejecutándose antes de iniciar la consola.

## Docker Compose

```powershell
docker compose up --build
```

La interfaz queda en <http://localhost:8000>. En la primera visita, crea el usuario y la contraseña del administrador para habilitar el monitor. Luego el administrador puede abrir **Usuarios** para crear cuentas, asignar roles, restablecer contraseñas y eliminar usuarios. Las contraseñas requieren al menos 12 caracteres. Compose conserva usuarios, sesiones, perfiles y mensajes en el volumen `mqtt-monitor-data`.

## API

- `GET /api/auth/setup-status`
- `POST /api/auth/setup` — crea una sola vez el primer administrador
- `POST /api/auth/login` y `POST /api/auth/logout`
- `GET /api/auth/me`
- `GET /api/auth/users`, `POST /api/auth/users` — administración de cuentas (solo administradores)
- `PATCH /api/auth/users/{id}` — cambiar rol
- `PUT /api/auth/users/{id}/password` — restablecer contraseña y revocar sesiones
- `DELETE /api/auth/users/{id}`
- `GET /api/status`
- `POST /api/connect` — configuración: `host`, `port`, `username`, `password`, `client_id`, `protocol_version` (`"3.1.1"` o `"5.0"`), `subscribe_sys` (por defecto `true`), `use_tls`, `tls_insecure`
- `POST /api/disconnect`
- `POST /api/subscribe` — `{ "topic": "sensores/#", "qos": 0 }`
- `POST /api/unsubscribe` — `{ "topic": "sensores/#" }`
- `POST /api/publish` — `topic`, `payload`, `qos` y `retain`
- `GET /api/profiles` y `POST /api/profiles`
- `POST /api/profiles/{id}/connect` — conecta sin exponer la contraseña guardada
- `WS /ws/stream` — eventos JSON `mqtt_message`, `sys_metric`, `connection_status` y `error`

El administrador y los usuarios tienen acceso al monitor; únicamente los administradores pueden gestionar cuentas. Las contraseñas de inicio de sesión se almacenan con PBKDF2-HMAC-SHA256 y las sesiones usan cookies `HttpOnly`, `SameSite=Strict`, con caducidad de 12 horas. Al servir el sitio detrás de HTTPS, configura `COOKIE_SECURE=true` (también disponible para Docker Compose). La aplicación aún no incorpora recuperación de contraseñas ni protección contra fuerza bruta; publícala solo detrás de HTTPS y limita el acceso a la red confiable. El archivo SQLite contiene los hashes de contraseña, las sesiones y las credenciales de los brokers; protege su archivo o volumen. No habilites `tls_insecure` salvo que el broker use un certificado propio y aceptes explícitamente omitir su validación.

Al cerrar sesión, restablecer una contraseña o eliminar una cuenta se cierran sus WebSockets. Las sesiones vencidas se comprueban antes de cada evento y, en ausencia de tráfico, cada cinco segundos. Los filtros y tópicos se validan según las reglas de comodines y el límite MQTT de 65535 bytes UTF-8. Al cambiar el usuario de un perfil sin indicar contraseña, se elimina la contraseña anteriormente guardada.

## Pruebas

```powershell
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests
```
