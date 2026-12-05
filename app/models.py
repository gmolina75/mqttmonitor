from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class ConnectionConfig(BaseModel):
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=1883, ge=1, le=65535)
    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=1024)
    client_id: str = Field(min_length=1, max_length=128)
    protocol_version: Literal["3.1.1", "5.0"] = "3.1.1"
    subscribe_sys: bool = True
    use_tls: bool = False
    tls_insecure: bool = False

    @field_validator("host", "client_id")
    @classmethod
    def validate_connection_text(cls, value: str) -> str:
        if not value.strip() or "\x00" in value or value != value.strip():
            raise ValueError("El valor no puede estar vacío ni contener espacios externos o NUL.")
        return value

    @model_validator(mode="after")
    def validate_credentials(self):
        if self.password and not self.username:
            raise ValueError("Se requiere usuario cuando se proporciona una contraseña.")
        if self.tls_insecure and not self.use_tls:
            raise ValueError("La opción de TLS sin verificación requiere TLS habilitado.")
        return self


def validate_topic(value: str, *, is_filter: bool) -> str:
    if "\x00" in value or len(value.encode("utf-8")) > 65535:
        raise ValueError("El tópico contiene NUL o supera 65535 bytes UTF-8.")
    if is_filter:
        levels = value.split("/")
        if any(("+" in level and level != "+") or
               ("#" in level and (level != "#" or index != len(levels) - 1))
               for index, level in enumerate(levels)):
            raise ValueError("Comodines MQTT inválidos en el filtro.")
    elif "+" in value or "#" in value:
        raise ValueError("Un tópico de publicación no admite comodines.")
    return value


class TopicRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=65535)

    @field_validator("topic")
    @classmethod
    def validate_filter(cls, value: str) -> str:
        return validate_topic(value, is_filter=True)


class SubscriptionRequest(TopicRequest):
    qos: int = Field(default=0, ge=0, le=2)


class PublishRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=65535)
    qos: int = Field(default=0, ge=0, le=2)
    payload: str = Field(max_length=1_000_000)
    retain: bool = False

    @field_validator("topic")
    @classmethod
    def validate_publish_topic(cls, value: str) -> str:
        return validate_topic(value, is_filter=False)


class ProfileInput(ConnectionConfig):
    name: str = Field(min_length=1, max_length=80)
    clear_password: bool = False


class ProfileResponse(BaseModel):
    id: int
    name: str
    host: str
    port: int
    username: str | None
    client_id: str
    protocol_version: Literal["3.1.1", "5.0"]
    subscribe_sys: bool
    use_tls: bool
    tls_insecure: bool
    has_password: bool


class CredentialsInput(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=12, max_length=256)


class UserCreate(CredentialsInput):
    role: Literal["admin", "user"] = "user"


class UserRoleUpdate(BaseModel):
    role: Literal["admin", "user"]


class UserPasswordUpdate(BaseModel):
    password: str = Field(min_length=12, max_length=256)
