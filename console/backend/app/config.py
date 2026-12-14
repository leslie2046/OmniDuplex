from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .protocol import AURA_MODEL, PUBLIC_MODEL


def trusted_url(value: str, local: bool = False) -> str:
    parsed = urlsplit(value)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if not parsed.hostname or parsed.username is not None or parsed.fragment:
        raise ValueError("Invalid endpoint")
    if parsed.scheme != "https" and not (local and loopback and parsed.scheme == "http"):
        raise ValueError("HTTPS required")
    return value


class ProviderConnection(BaseModel):
    base_url: str = Field(max_length=1024)
    api_key: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def check_url(self):
        target = urlsplit(self.base_url)
        if (target.scheme not in {"http", "https"} or not target.hostname or
                target.username is not None or target.query or target.fragment or target.port == 0):
            raise ValueError("Invalid provider connection URL")
        self.base_url = self.base_url.rstrip("/")
        return self


class McpConnection(BaseModel):
    endpoint: SecretStr
    authorization: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def check_endpoint(self):
        target = urlsplit(self.endpoint.get_secret_value())
        if (target.scheme not in {"http", "https"} or not target.hostname or
                target.username is not None or target.fragment or target.port == 0):
            raise ValueError("Invalid MCP endpoint")
        return self


class CascadeApiRoute(BaseModel):
    connection_ref: str = Field(min_length=1, max_length=64)
    model_id: str = Field(min_length=1, max_length=120)
    upstream: str
    worker_route: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,64}(mode="after")
    def validate_upstream(self):
        target = urlsplit(self.upstream)
        if (target.scheme not in {"ws", "wss"} or not target.hostname
                or target.username is not None or target.query or target.fragment
                or target.path != "/v1/realtime" or target.port == 0):
            raise ValueError("Invalid API cascade upstream")
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OD_", env_file=".env", extra="ignore")
    database_url: SecretStr
    origin: str
    oidc_issuer: str = Field(max_length=1024)
    oidc_client_id: str = Field(min_length=1)
    oidc_client_secret: SecretStr = Field(min_length=1)
    allow_local_http: bool = False
    auto_approve: bool = False
    admin_username: str = ''
    admin_password: SecretStr = SecretStr('')
    session_hours: int = Field(default=8, ge=1, le=168)
    cascade_upstream: str | None = None
    cascade_api_routes: dict[str, CascadeApiRoute] = Field(default_factory=dict, max_length=16)
    cascade_api_route_secret: SecretStr = SecretStr('')
    aura_upstream: str | None = None
    mcp_executor_enabled: bool = False
    mcp_connections: dict[str, McpConnection] = Field(default_factory=dict)
    provider_connections: dict[str, ProviderConnection] = Field(default_factory=dict)

    def upstream_for(self, model: str) -> str | None:
        return {PUBLIC_MODEL: self.cascade_upstream, AURA_MODEL: self.aura_upstream}.get(model)

    @model_validator(mode="after")
    def validate_urls(self):
        for field in ("cascade_upstream", "aura_upstream"):
            value = getattr(self, field)
            if value is None:
                continue
            target = urlsplit(value)
            if (target.scheme not in {"ws", "wss"} or not target.hostname or
                    target.username is not None or target.query or target.fragment or
                    target.path != "/v1/realtime" or target.port == 0):
                raise ValueError(f"Invalid OD_{field.upper()}")
        pairs = set()
        fixed_targets = {v for v in (self.cascade_upstream, self.aura_upstream) if v}
        dynamic_targets = set()
        selectors = set()
        for route in self.cascade_api_routes.values():
            pair = (route.connection_ref, route.model_id)
            selector = (route.upstream, route.worker_route)
            if (route.connection_ref not in self.provider_connections or pair in pairs
                    or route.upstream in fixed_targets or selector in selectors
                    or (route.worker_route is None and route.upstream in dynamic_targets)):
                raise ValueError('Invalid or duplicate API cascade route')
            if route.worker_route is not None:
                if len(self.cascade_api_route_secret.get_secret_value().encode()) < 32:
                    raise ValueError('Shared API routes require OD_CASCADE_API_ROUTE_SECRET of at least 32 bytes')
                dynamic_targets.add(route.upstream)
            else:
                fixed_targets.add(route.upstream)
            pairs.add(pair)
            selectors.add(selector)
        for value in (self.origin, self.oidc_issuer):
            trusted_url(value, self.allow_local_http)
            if urlsplit(value).query:
                raise ValueError("Unexpected query in issuer or origin")
        if urlsplit(self.origin).path:
            raise ValueError("OD_ORIGIN must not contain a path or trailing slash")
        if not self.database_url.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("Use postgresql+psycopg://")
        return self

    @property
    def secure(self):
        return self.origin.startswith("https://")

    @property
    def callback(self):
        return self.origin + "/auth/callback"

    def cookie(self, key):
        return ("__Host-" if self.secure else "") + "od_" + key
)

    @model_validator(mode="after")
    def validate_upstream(self):
        target = urlsplit(self.upstream)
        if (target.scheme not in {"ws", "wss"} or not target.hostname
                or target.username is not None or target.query or target.fragment
                or target.path != "/v1/realtime" or target.port == 0):
            raise ValueError("Invalid API cascade upstream")
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OD_", env_file=".env", extra="ignore")
    database_url: SecretStr
    origin: str
    oidc_issuer: str = Field(max_length=1024)
    oidc_client_id: str = Field(min_length=1)
    oidc_client_secret: SecretStr = Field(min_length=1)
    allow_local_http: bool = False
    auto_approve: bool = False
    admin_username: str = ''
    admin_password: SecretStr = SecretStr('')
    session_hours: int = Field(default=8, ge=1, le=168)
    cascade_upstream: str | None = None
    cascade_api_routes: dict[str, CascadeApiRoute] = Field(default_factory=dict, max_length=16)
    aura_upstream: str | None = None
    mcp_executor_enabled: bool = False
    mcp_connections: dict[str, McpConnection] = Field(default_factory=dict)
    provider_connections: dict[str, ProviderConnection] = Field(default_factory=dict)

    def upstream_for(self, model: str) -> str | None:
        return {PUBLIC_MODEL: self.cascade_upstream, AURA_MODEL: self.aura_upstream}.get(model)

    @model_validator(mode="after")
    def validate_urls(self):
        for field in ("cascade_upstream", "aura_upstream"):
            value = getattr(self, field)
            if value is None:
                continue
            target = urlsplit(value)
            if (target.scheme not in {"ws", "wss"} or not target.hostname or
                    target.username is not None or target.query or target.fragment or
                    target.path != "/v1/realtime" or target.port == 0):
                raise ValueError(f"Invalid OD_{field.upper()}")
        pairs, targets = set(), {v for v in (self.cascade_upstream, self.aura_upstream) if v}
        for route in self.cascade_api_routes.values():
            pair = (route.connection_ref, route.model_id)
            if route.connection_ref not in self.provider_connections or pair in pairs or route.upstream in targets:
                raise ValueError('Invalid or duplicate API cascade route')
            pairs.add(pair)
            targets.add(route.upstream)
        for value in (self.origin, self.oidc_issuer):
            trusted_url(value, self.allow_local_http)
            if urlsplit(value).query:
                raise ValueError("Unexpected query in issuer or origin")
        if urlsplit(self.origin).path:
            raise ValueError("OD_ORIGIN must not contain a path or trailing slash")
        if not self.database_url.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("Use postgresql+psycopg://")
        return self

    @property
    def secure(self):
        return self.origin.startswith("https://")

    @property
    def callback(self):
        return self.origin + "/auth/callback"

    def cookie(self, key):
        return ("__Host-" if self.secure else "") + "od_" + key
