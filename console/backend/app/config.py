from urllib.parse import urlsplit
from typing import Literal
import re

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .session_defaults import ServiceSessionDefaults, StageSampling
from .protocol import PUBLIC_MODEL, E2E_MODEL


def trusted_url(value: str, local: bool = False) -> str:
    parsed = urlsplit(value)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if not parsed.hostname or parsed.username is not None or parsed.fragment:
        raise ValueError("Invalid endpoint")
    if parsed.scheme != "https" and not (local and loopback and parsed.scheme == "http"):
        raise ValueError("HTTPS required")
    return value


class McpConnection(BaseModel):
    endpoint: SecretStr
    authorization: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def check_endpoint(self):
        endpoint = self.endpoint.get_secret_value()
        auth = self.authorization.get_secret_value()
        target = urlsplit(endpoint)
        if (not endpoint or len(endpoint) > 4096 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in endpoint)
                or target.scheme not in {"http", "https"} or not target.hostname
                or target.username is not None or target.fragment or target.port == 0):
            raise ValueError("Invalid MCP endpoint")
        if len(auth) > 8192 or any(not 32 <= ord(c) <= 126 for c in auth):
            raise ValueError("Invalid MCP authorization")
        return self


class InferenceMonitor(BaseModel):
    gateway_upstream: str | None = Field(default=None,max_length=1024)
    service: Literal["cascade", "minicpm-o"]
    profile: Literal["cascade_judge_9b", "e2e"]
    endpoint: str = Field(max_length=1024)
    token: SecretStr
    allow_http: bool = False

    @model_validator(mode="after")
    def validate_monitor(self):
        target = urlsplit(self.endpoint)
        if (target.scheme not in ({"http", "https"} if self.allow_http else {"https"})
                or not target.hostname or target.username is not None or target.query
                or target.fragment or target.port == 0 or not re.fullmatch(r"(?:/projects/[a-z0-9][a-z0-9_-]{0,63})?/v1/monitor/snapshot", target.path)):
            raise ValueError("Invalid inference monitor endpoint")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", self.token.get_secret_value()):
            raise ValueError("Invalid inference monitor token")
        if self.gateway_upstream is not None:
            gateway=urlsplit(self.gateway_upstream)
            if (gateway.scheme not in {"ws","wss"} or not gateway.hostname or gateway.username is not None
                    or gateway.query or gateway.fragment or gateway.port==0 or gateway.path!="/v1/realtime"):
                raise ValueError("Invalid dedicated gateway upstream")
        if self.profile != {"cascade":"cascade_judge_9b",
                            "minicpm-o":"e2e"}[self.service]:
            raise ValueError("Inference monitor service/profile mismatch")
        return self


class StageControlConnection(BaseModel):
    endpoint: str = Field(max_length=1024)
    token: SecretStr
    allow_http: bool = False
    allow_logs: bool = False
    allow_release: bool = False

    @model_validator(mode="after")
    def validate_control(self):
        target = urlsplit(self.endpoint)
        if (target.scheme not in ({"https", "http"} if self.allow_http else {"https"})
                or not target.hostname or target.username is not None or target.query
                or target.fragment or target.port == 0 or not re.fullmatch(r"(?:/projects/[a-z0-9][a-z0-9_-]{0,63})?/v1/control", target.path)):
            raise ValueError("Invalid Stage control endpoint")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", self.token.get_secret_value()):
            raise ValueError("Invalid Stage control token")
        return self


class AlertWebhook(BaseModel):
    endpoint: SecretStr
    format: Literal['generic','wecom','dingtalk','feishu'] = 'generic'
    signing_secret: SecretStr = SecretStr('')
    services: list[Literal["cascade", "minicpm-o"]] = Field(default_factory=list, max_length=4)
    critical_only: bool = False

    @model_validator(mode="after")
    def check_webhook(self):
        raw = self.endpoint.get_secret_value()
        target = urlsplit(raw)
        if (len(raw) > 2048 or target.scheme != "https" or not target.hostname
                or target.username is not None or target.fragment or target.port == 0):
            raise ValueError("Invalid alert webhook HTTPS endpoint")
        size = len(self.signing_secret.get_secret_value().encode())
        if size > 1024 or (self.format == 'generic' and 0 < size < 32):
            raise ValueError('Invalid alert webhook signing secret')
        hosts = {'wecom': 'qyapi.weixin.qq.com', 'dingtalk': 'oapi.dingtalk.com', 'feishu': 'open.feishu.cn'}
        if self.format != 'generic' and target.hostname != hosts[self.format]:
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
    session_defaults: dict[Literal["cascade"], ServiceSessionDefaults] = Field(default_factory=dict)
    # Separate sampling defaults preserve existing local vs hosted behavior.
    cascade_hosted_session_defaults: ServiceSessionDefaults | None = None
    asr_defaults: StageSampling = StageSampling(temperature=0, max_tokens=256)
    judge_defaults: StageSampling = StageSampling(temperature=0, max_tokens=1)

    shared_cascade: bool = False
    shared_cascade_max_sessions: int = Field(default=4, ge=1, le=65535)
    cascade_upstream: str | None = None
    cascade_route_secret: SecretStr = SecretStr('')
    cascade_managed_upstream: str | None = None
    api_llm_resolve_token: SecretStr = SecretStr('')
    api_asr_resolve_token: SecretStr = SecretStr('')
    api_tts_resolve_token: SecretStr = SecretStr('')
    e2e_upstream: str | None = None
    cluster_cascade_key: SecretStr = SecretStr("")
    cluster_e2e_key: SecretStr = SecretStr("")
    e2e_max_sessions: int = Field(default=1, ge=1, le=65535)
    mcp_executor_enabled: bool = True
    provider_key_dir: str = "keys"
    inference_monitors: dict[str, InferenceMonitor] = Field(default_factory=dict, max_length=8)
    stage_controls: dict[str, StageControlConnection] = Field(default_factory=dict, max_length=8)
    gateway_route_pools: dict[Literal['cascade'],list[str]] = Field(default_factory=dict,max_length=2)
    rolling_releases: dict[Literal['cascade'],str] = Field(default_factory=dict,max_length=2)
    gpu_history_enabled: bool = True
    alert_webhooks: dict[str, AlertWebhook] = Field(default_factory=dict, max_length=8)

    @model_validator(mode="after")
    def validate_defaults(self):
        hosted = self.cascade_hosted_session_defaults
        if hosted and any(getattr(hosted, key) is not None for key in ("top_k", "min_p", "repetition_penalty")):
            raise ValueError("Unsupported hosted LLM session defaults")
        for mode, defaults in self.session_defaults.items():
            if not defaults.supported_for(mode):
                raise ValueError(f"Unsupported session defaults for {mode}")
        return self

    def upstream_for(self, model: str) -> str | None:
        return {PUBLIC_MODEL: self.cascade_upstream, E2E_MODEL: self.e2e_upstream}.get(model)

    def upstreams_for(self,model: str) -> tuple[str,...]:
        if model in self.gateway_route_pools:
            return tuple(self.inference_monitors[name].gateway_upstream for name in self.gateway_route_pools[model])
        endpoint=self.upstream_for(model)
        return (endpoint,) if endpoint else ()

    def api_upstreams(self) -> tuple[str, ...]:
        return (self.cascade_managed_upstream,) if self.cascade_managed_upstream else ()

    @model_validator(mode="after")
    def validate_urls(self):
        for field in ("cascade_upstream", "cascade_managed_upstream", "e2e_upstream"):
            value = getattr(self, field)
            if value is None:
                continue
            target = urlsplit(value)
            if (target.scheme not in {"ws", "wss"} or not target.hostname or
                    target.username is not None or target.query or target.fragment or
                    target.path != "/v1/realtime" or target.port == 0):
                raise ValueError(f"Invalid OD_{field.upper()}")
        for service,names in self.gateway_route_pools.items():
            if not 1<=len(names)<=8 or len(set(names))!=len(names):
                raise ValueError("Route pool requires unique monitor IDs (1-8)")
            for name in names:
                monitor=self.inference_monitors.get(name)
                if not monitor or monitor.service!=service or not monitor.gateway_upstream:
                    raise ValueError("Route pool requires explicit matching dedicated monitor endpoints")
            legacy=self.upstream_for(service)
            if legacy and legacy not in self.upstreams_for(service):
                raise ValueError("Legacy upstream must be absent or belong to its route pool")
        for service,image in self.rolling_releases.items():
            names=self.gateway_route_pools.get(service,[])
            if (len(image)>512 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}",image)
                    or len(names)<2 or any(not self.stage_controls.get(name) or not self.stage_controls[name].allow_release for name in names)):
                raise ValueError("Rolling release requires a pinned digest and release-enabled controls for every pool member")
        local=set(self.upstreams_for(PUBLIC_MODEL))
        if self.e2e_upstream and self.e2e_upstream in (local | set(self.api_upstreams())):
            raise ValueError("OD_E2E_UPSTREAM must use a dedicated endpoint")
        key = self.cascade_route_secret.get_secret_value()
        resolver_tokens = {
            "OD_API_LLM_RESOLVE_TOKEN": self.api_llm_resolve_token.get_secret_value(),
            "OD_API_ASR_RESOLVE_TOKEN": self.api_asr_resolve_token.get_secret_value(),
            "OD_API_TTS_RESOLVE_TOKEN": self.api_tts_resolve_token.get_secret_value(),
        }
        cluster_keys = {PUBLIC_MODEL: self.cluster_cascade_key.get_secret_value(),
                        E2E_MODEL: self.cluster_e2e_key.get_secret_value()}
        used_keys = {key, *resolver_tokens.values()}
        for pipeline, admission_key in cluster_keys.items():
            if not admission_key:
                continue
            if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", admission_key) or admission_key in used_keys:
                raise ValueError("Use independent 32–256 character cluster admission keys")
            used_keys.add(admission_key)
            upstream = self.upstream_for(pipeline)
            if not upstream or pipeline in self.gateway_route_pools:
                raise ValueError("A cluster requires one dedicated Native Head")
            target = urlsplit(upstream)
            if target.scheme != "wss" and target.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("Cluster Gateway connections require TLS outside loopback")
            if pipeline == PUBLIC_MODEL and self.cascade_managed_upstream and not self.shared_cascade:
                raise ValueError("A managed cluster requires shared Cascade")
        if self.shared_cascade:
            if (not self.cascade_upstream or self.cascade_managed_upstream != self.cascade_upstream
                    or PUBLIC_MODEL in self.gateway_route_pools):
                raise ValueError("Shared cascade requires the same local and managed Cascade endpoint")
        if self.cascade_managed_upstream:
            if not self.shared_cascade and self.cascade_managed_upstream in local:
                raise ValueError("OD_CASCADE_MANAGED_UPSTREAM must use a distinct endpoint outside shared cascade")
            if len(key.encode()) < 32:
                raise ValueError("Managed Cascade requires OD_CASCADE_ROUTE_SECRET of at least 32 bytes")
            used = {key}
            for name, token in resolver_tokens.items():
                if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
                    raise ValueError(f"Managed Cascade requires {name} with 32–256 URL-safe characters")
                if token in used:
                    raise ValueError(f"{name} must differ from the signing secret and other resolver tokens")
                used.add(token)
        elif any(resolver_tokens.values()):
            raise ValueError("Resolver tokens require OD_CASCADE_MANAGED_UPSTREAM")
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
                allowed = (set(self.upstreams_for(monitor.service)) | set(self.api_upstreams())
                           if monitor.service == "cascade" else set(self.upstreams_for(monitor.service)))
                if (monitor.gateway_upstream not in allowed or monitor.gateway_upstream in mapped_upstreams):
                    raise ValueError("Invalid or duplicate monitor gateway upstream association")
                mapped_upstreams.add(monitor.gateway_upstream)
        control_endpoints = set()
        for name, control in self.stage_controls.items():
            monitor = self.inference_monitors.get(name)
            if (monitor is None or monitor.profile == "e2e" or control.endpoint in control_endpoints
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
