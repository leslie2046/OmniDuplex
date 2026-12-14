from urllib.parse import urlsplit
from typing import Literal
import re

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
    worker_route: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,64}$')

    @model_validator(mode="after")
    def validate_upstream(self):
        target = urlsplit(self.upstream)
        if (target.scheme not in {"ws", "wss"} or not target.hostname
                or target.username is not None or target.query or target.fragment
                or target.path != "/v1/realtime" or target.port == 0):
            raise ValueError("Invalid API cascade upstream")
        return self


class InferenceMonitor(BaseModel):
    gateway_upstream: str | None = Field(default=None,max_length=1024)
    service: Literal["cascade-local", "cascade-api", "aura"]
    profile: Literal["cascade_judge_9b", "cascade_judge_api", "aura"]
    endpoint: str = Field(max_length=1024)
    token: SecretStr
    allow_http: bool = False

    @model_validator(mode="after")
    def validate_monitor(self):
        target = urlsplit(self.endpoint)
        if (target.scheme not in ({"http", "https"} if self.allow_http else {"https"})
                or not target.hostname or target.username is not None or target.query
                or target.fragment or target.port == 0 or target.path != "/v1/monitor/snapshot"):
            raise ValueError("Invalid inference monitor endpoint")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", self.token.get_secret_value()):
            raise ValueError("Invalid inference monitor token")
        if self.profile != {"cascade-local":"cascade_judge_9b", "cascade-api":"cascade_judge_api",
                            "aura":"aura"}[self.service]:
            raise ValueError("Inference monitor service/profile mismatch")
        return self


class StageControlConnection(BaseModel):
    endpoint: str = Field(max_length=1024)
    token: SecretStr
    allow_http: bool = False
    allow_logs: bool = False

    @model_validator(mode="after")
    def validate_control(self):
        target = urlsplit(self.endpoint)
        if (target.scheme not in ({"https", "http"} if self.allow_http else {"https"})
                or not target.hostname or target.username is not None or target.query
                or target.fragment or target.port == 0 or target.path != "/v1/control"):
            raise ValueError("Invalid Stage control endpoint")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", self.token.get_secret_value()):
            raise ValueError("Invalid Stage control token")
        return self


class AlertWebhook(BaseModel):
    endpoint: SecretStr
    format: Literal['generic','wecom','dingtalk','feishu'] = 'generic'
    signing_secret: SecretStr = SecretStr('')
    services: list[Literal["cascade-local", "cascade-api", "minicpm-o", "aura"]] = Field(default_factory=list, max_length=4)
    critical_only: bool = False

    @model_validator(mode="after")
    def check_webhook(self):
        raw = self.endpoint.get_secret_value()
        target = urlsplit(raw)
        if (len(raw) > 2048 or target.scheme != "https" or not target.hostname
                or target.username is not None or target.fragment or target.port == 0):
            raise ValueError("Invalid alert webhook HTTPS endpoint")
        size = len(self.signing_secret.get_secret_value().encode())
        if size > 1024 or (self.format == 'generic' and size < 32) or (self.format in ('dingtalk','feishu') and not size):
            raise ValueError('Invalid alert webhook signing secret')
        hosts = {'wecom': 'qyapi.weixin.qq.com', 'dingtalk': 'oapi.dingtalk.com', 'feishu': 'open.feishu.cn'}
        if self.format != 'generic' and (target.hostname != hosts[self.format] or target.port not in (None,443)):
            raise ValueError('Unexpected robot endpoint host')
        if self.format == 'dingtalk':
            from urllib.parse import parse_qs
            if {'timestamp','sign'} & parse_qs(target.query, keep_blank_values=True).keys():
                raise ValueError('Do not configure precomputed robot signatures')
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
    inference_monitors: dict[str, InferenceMonitor] = Field(default_factory=dict, max_length=8)
    stage_controls: dict[str, StageControlConnection] = Field(default_factory=dict, max_length=8)
    gpu_history_enabled: bool = True
    alert_webhooks: dict[str, AlertWebhook] = Field(default_factory=dict, max_length=8)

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
        for name in self.alert_webhooks:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
                raise ValueError("Invalid alert webhook name")
        monitor_endpoints = set()
        mapped_upstreams = set()
        for name, monitor in self.inference_monitors.items():
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) or monitor.endpoint in monitor_endpoints:
                raise ValueError("Invalid or duplicate inference monitor")
            monitor_endpoints.add(monitor.endpoint)
            if monitor.gateway_upstream is not None:
                allowed = ({route.upstream for route in self.cascade_api_routes.values()}
                           if monitor.service == "cascade-api" else {self.upstream_for(monitor.service)})
                if monitor.gateway_upstream not in allowed or monitor.gateway_upstream in mapped_upstreams:
                    raise ValueError("Invalid or duplicate monitor gateway upstream association")
                mapped_upstreams.add(monitor.gateway_upstream)
        control_endpoints = set()
        for name, control in self.stage_controls.items():
            monitor = self.inference_monitors.get(name)
            if (monitor is None or control.endpoint in control_endpoints
                    or control.token.get_secret_value() == monitor.token.get_secret_value()):
                raise ValueError("Stage control requires a matching monitor and separate credentials")
            control_endpoints.add(control.endpoint)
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
