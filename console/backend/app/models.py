from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Index, DateTime, ForeignKey, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("issuer", "subject"),
        CheckConstraint("role IN ('admin','user')"),
        CheckConstraint("status IN ('pending','active','disabled')"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    issuer: Mapped[str] = mapped_column(String(1024))
    subject: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(255))
    username: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(320))
    auth_source: Mapped[str] = mapped_column(String(8), default='oidc', server_default='oidc')
    role: Mapped[str] = mapped_column(default="user")
    status: Mapped[str] = mapped_column(default="pending")
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_login: Mapped[datetime | None]


class LoginSession(Base):
    __tablename__ = "login_sessions"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    expires: Mapped[datetime] = mapped_column(index=True)


class LoginFlow(Base):
    __tablename__ = "login_flows"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    nonce: Mapped[str]
    verifier: Mapped[str]
    expires: Mapped[datetime] = mapped_column(index=True)


class Audit(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(unique=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str]
    before: Mapped[str | None]
    after: Mapped[str]
    result: Mapped[str] = mapped_column(String(8), default='success', server_default='success')
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Application(Base):
    __tablename__ = "apps"
    __table_args__ = (
        UniqueConstraint("owner_id", "name"),
        CheckConstraint("model IN ('cascade','minicpm-o')", name="apps_model_check"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(256))
    model: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(default=True)
    version: Mapped[int] = mapped_column(default=1)
    provider_model_id: Mapped[str | None] = mapped_column(String(36), index=True)
    asr_model_id: Mapped[str | None] = mapped_column(String(36), index=True)
    tts_model_id: Mapped[str | None] = mapped_column(String(36), index=True)
    tts_parameters: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    session_defaults: Mapped[dict] = mapped_column(JSONB, default=dict, server_default='{}')
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    app_id: Mapped[str] = mapped_column(ForeignKey("apps.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    prefix: Mapped[str] = mapped_column(String(20))
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    enabled: Mapped[bool] = mapped_column(default=True, server_default='true')
    generation: Mapped[int] = mapped_column(default=0, server_default='0')


class RealtimeTicket(Base):
    __tablename__ = "realtime_tickets"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_digest: Mapped[str] = mapped_column(
        ForeignKey("login_sessions.digest", ondelete="CASCADE"), unique=True)
    app_id: Mapped[str] = mapped_column(ForeignKey("apps.id", ondelete="CASCADE"), index=True)
    app_version: Mapped[int]
    expires: Mapped[datetime] = mapped_column(index=True)


class RealtimeSession(Base):
    __tablename__ = "realtime_sessions"
    __table_args__ = (
        Index("ix_native_active_lease", "lease_until",
              postgresql_where=text("native_allocation IS NOT NULL AND ended_at IS NULL")),
        CheckConstraint("(source = 'browser' AND key_id IS NULL) OR "
                        "(source = 'sdk' AND key_id IS NOT NULL)"),
        CheckConstraint("browser_user_id IS NULL OR source = 'browser'", name="ck_realtime_browser_identity"),
        CheckConstraint("sdk_user_ref IS NULL OR source = 'sdk'", name="ck_realtime_sdk_identity"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # user_id is the application owner/routing scope, not the Playground actor.
    browser_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    sdk_user_ref: Mapped[str | None] = mapped_column(String(64))
    # Preserve historical identifiers after an app and its keys are deleted.
    app_id: Mapped[str] = mapped_column(String(36), index=True)
    app_version: Mapped[int]
    source: Mapped[str] = mapped_column(String(8))
    key_id: Mapped[str | None] = mapped_column(String(36))
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(32))
    ready_at: Mapped[datetime | None]
    llm_model: Mapped[str | None] = mapped_column(String(120))
    # Historical routing identity: never join the current application binding.
    provider_id: Mapped[str | None] = mapped_column(String(36), index=True)
    provider_model_id: Mapped[str | None] = mapped_column(String(36))
    asr_provider_id: Mapped[str | None] = mapped_column(String(36), index=True)
    asr_provider_model_id: Mapped[str | None] = mapped_column(String(36))
    asr_upstream_model: Mapped[str | None] = mapped_column(String(120))
    trace_enabled: Mapped[bool] = mapped_column(default=False, server_default='false')
    mcp_trace_enabled: Mapped[bool] = mapped_column(default=False, server_default='false')
    lease_until: Mapped[datetime | None] = mapped_column(index=True)
    route_ref: Mapped[str | None] = mapped_column(String(64),index=True)
    connection_parameters: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    native_allocation: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class RealtimeMessage(Base):
    __tablename__ = "realtime_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user','assistant')"),
        Index("ix_realtime_messages_order", "session_id", "observed_at", "id"),
    )
    # Session-scoped input or response reference. Never store the wire ID.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("realtime_sessions.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(12))
    observed_at: Mapped[datetime]
    content: Mapped[str] = mapped_column(Text)
    ignored_judge: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class RealtimeSharedMessage(Base):
    # Separate from the legacy owner-readable storage for safe mixed-version reads.
    __tablename__ = "realtime_shared_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user','assistant')"),
        Index("ix_realtime_shared_messages_order", "session_id", "observed_at", "id"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("realtime_sessions.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(12))
    observed_at: Mapped[datetime]
    content: Mapped[str] = mapped_column(Text)
    ignored_judge: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class ProviderUsageSample(Base):
    __tablename__ = "provider_usage_samples"
    __table_args__ = (
        Index("ix_provider_usage_session_observed", "session_id", "observed_at"),
        CheckConstraint("(input_tokens IS NULL) = (output_tokens IS NULL)"),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0"),
    )
    # Session-salted native request reference, not a response identifier.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("realtime_sessions.id", ondelete="CASCADE"))
    observed_at: Mapped[datetime] = mapped_column(index=True)
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]


class ProviderAsrSample(Base):
    __tablename__ = "provider_asr_samples"
    __table_args__ = (
        Index("ix_provider_asr_session_observed", "session_id", "observed_at"),
        CheckConstraint("status IN ('unknown','succeeded','empty','failed','cancelled')"),
        CheckConstraint("total_ms >= 0 AND total_ms <= 60000"),
        CheckConstraint("status <> 'unknown' OR total_ms IS NULL"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("realtime_sessions.id", ondelete="CASCADE"))
    input_ref: Mapped[str | None] = mapped_column(String(64))
    observed_at: Mapped[datetime] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String(16))
    total_ms: Mapped[int | None]


class GpuHistorySample(Base):
    __tablename__ = "gpu_history_samples"
    # Compact fixed-width keys avoid indexing long endpoint/issuer strings.
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    monitor_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    bucket: Mapped[datetime] = mapped_column(primary_key=True, index=True)
    sampled_at: Mapped[datetime]
    gpus: Mapped[dict] = mapped_column(JSONB)


class HostResourceSample(Base):
    __tablename__ = "host_resource_samples"
    issuer_ref: Mapped[str] = mapped_column(String(64),primary_key=True)
    host_ref: Mapped[str] = mapped_column(String(64),primary_key=True)
    bucket: Mapped[datetime] = mapped_column(primary_key=True,index=True)
    sampled_at: Mapped[datetime]
    metrics: Mapped[dict] = mapped_column(JSONB)


class HostNetworkLatest(Base):
    __tablename__ = "host_network_latest"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    host_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    sampled_at: Mapped[datetime]
    interfaces: Mapped[dict] = mapped_column(JSONB)


class HostNetworkSample(Base):
    __tablename__ = "host_network_samples"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    host_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    interface_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    bucket: Mapped[datetime] = mapped_column(primary_key=True,index=True)
    sampled_at: Mapped[datetime]
    name: Mapped[str] = mapped_column(String(15))
    rx_peak_mbps: Mapped[float]
    tx_peak_mbps: Mapped[float]


class HostMonitorBinding(Base):
    __tablename__ = "host_monitor_bindings"
    issuer_ref: Mapped[str] = mapped_column(String(64),primary_key=True)
    monitor_ref: Mapped[str] = mapped_column(String(64),primary_key=True)
    host_ref: Mapped[str] = mapped_column(String(64))
    observed_at: Mapped[datetime]


class RealtimeMcpCall(Base):
    __tablename__ = "realtime_mcp_calls"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("realtime_sessions.id", ondelete="CASCADE"), index=True)
    response_ref: Mapped[str | None] = mapped_column(String(64))
    tool_name: Mapped[str] = mapped_column(String(64))
    server_id: Mapped[str] = mapped_column(String(36))
    tool_id: Mapped[str] = mapped_column(String(36))
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(32))
    queue_ms: Mapped[int | None]
    execution_ms: Mapped[int | None]
    total_ms: Mapped[int | None]


class RealtimeToolIO(Base):
    """Private, bounded tool content, separate from public MCP metrics."""
    __tablename__ = "realtime_tool_io"
    __table_args__ = (CheckConstraint("status IN ('recorded','partial')"),
                      CheckConstraint("size_bytes > 0 AND size_bytes <= 65536"))
    session_id: Mapped[str] = mapped_column(ForeignKey("realtime_sessions.id", ondelete="CASCADE"), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(8))
    ciphertext: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int]


class RealtimeResponse(Base):
    __tablename__ = "realtime_responses"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("realtime_sessions.id", ondelete="CASCADE"), index=True)
    input_ref: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[str | None] = mapped_column(String(8))
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(String(16))
    ttft_ms: Mapped[int | None]
    ttfa_ms: Mapped[int | None]
    endpoint_to_audio_ms: Mapped[int | None]
    browser_packet_to_playback_ms: Mapped[int | None]
    browser_asr_to_playback_ms: Mapped[int | None]
    browser_endpoint_to_playback_ms: Mapped[int | None]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    token_source: Mapped[str | None] = mapped_column(String(16))
    stages: Mapped[dict] = mapped_column(JSONB, default=dict, server_default='{}')
    trace_detail: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class RealtimeStageIO(Base):
    """Private encrypted Stage content, never included in response metrics."""
    __tablename__ = "realtime_stage_io"
    __table_args__ = (CheckConstraint("status IN ('recorded','partial')"),
                      CheckConstraint("size_bytes > 0 AND size_bytes <= 65536"))
    session_id: Mapped[str] = mapped_column(ForeignKey("realtime_sessions.id", ondelete="CASCADE"), primary_key=True)
    request_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    stage_id: Mapped[str] = mapped_column(String(2), primary_key=True)
    status: Mapped[str] = mapped_column(String(8))
    ciphertext: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int]


class ModelProvider(Base):
    __tablename__ = "model_providers"
    __table_args__ = (UniqueConstraint("issuer", "name"),
                      UniqueConstraint("issuer", "preset_id", name="uq_model_providers_issuer_preset"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(1024), index=True)
    name: Mapped[str] = mapped_column(String(64))
    base_url: Mapped[str] = mapped_column(String(1024))
    connection_ref: Mapped[str | None] = mapped_column(String(64))  # Cleared when a legacy provider is reconfigured.
    preset_id: Mapped[str | None] = mapped_column(String(32))
    credential_ciphertext: Mapped[str | None] = mapped_column(Text)
    voice_catalog_ciphertext: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(default=True)
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ProviderModel(Base):
    __tablename__ = "provider_models"
    __table_args__ = (
        UniqueConstraint("provider_id", "alias"),
        UniqueConstraint("provider_id", "kind", "model_id"),
        CheckConstraint("kind IN ('llm','asr','tts')", name="provider_models_kind_check"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    provider_id: Mapped[str] = mapped_column(
        ForeignKey("model_providers.id", ondelete="CASCADE"), index=True)
    model_id: Mapped[str] = mapped_column(String(120))
    alias: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(8))
    credential_ciphertext: Mapped[str | None] = mapped_column(Text)
    tts_voice_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    enable_thinking: Mapped[bool | None] = mapped_column()
    enabled: Mapped[bool] = mapped_column(default=True)
    version: Mapped[int] = mapped_column(default=1)


class ProviderVoice(Base):
    __tablename__ = "provider_voices"
    model_id: Mapped[str] = mapped_column(ForeignKey("provider_models.id", ondelete="CASCADE"), primary_key=True)
    voice_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    hidden: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class McpServer(Base):
    __tablename__ = "mcp_servers"
    __table_args__ = (UniqueConstraint("issuer", "name"), UniqueConstraint("issuer", "label"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(1024), index=True)
    name: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(32))
    connection_ciphertext: Mapped[str | None] = mapped_column(Text)
    endpoint_host: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    has_authorization: Mapped[bool] = mapped_column(default=False, server_default="false")
    icon_data: Mapped[str | None] = mapped_column(Text)
    discovered_at: Mapped[datetime | None]
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    enabled: Mapped[bool] = mapped_column(default=True)
    version: Mapped[int] = mapped_column(default=1)


class McpTool(Base):
    __tablename__ = "mcp_tools"
    __table_args__ = (UniqueConstraint("server_id", "name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    server_id: Mapped[str] = mapped_column(ForeignKey("mcp_servers.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(default=False)
    description: Mapped[str | None] = mapped_column(Text)
    schema_json: Mapped[str | None] = mapped_column(Text)


class AppMcpGrant(Base):
    __tablename__ = "app_mcp_grants"
    app_id: Mapped[str] = mapped_column(ForeignKey("apps.id", ondelete="CASCADE"), primary_key=True)
    tool_id: Mapped[str] = mapped_column(ForeignKey("mcp_tools.id", ondelete="CASCADE"), primary_key=True, index=True)


class PlatformSettings(Base):
    __tablename__ = 'platform_settings'
    issuer: Mapped[str] = mapped_column(String(1024), primary_key=True)
    site_name: Mapped[str] = mapped_column(String(48))
    auto_approve: Mapped[bool]
    version: Mapped[int]
    max_sessions: Mapped[int] = mapped_column(default=0, server_default='0')
    retention_days: Mapped[int] = mapped_column(default=0, server_default='0')
    time_zone: Mapped[str] = mapped_column(String(32), default='UTC+08:00', server_default='UTC+08:00')


class LocalAdmin(Base):
    __tablename__ = 'local_admins'
    issuer: Mapped[str] = mapped_column(String(1024), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), unique=True)
    username: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(256))
    attempts: Mapped[int] = mapped_column(default=0, server_default='0')
    window_started: Mapped[datetime | None]



class InferenceAlertState(Base):
    __tablename__ = "inference_alert_states"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    alert_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    service: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(String(120))
    rule: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(8))
    active: Mapped[bool]
    streak: Mapped[int]
    last_observation: Mapped[datetime]
    last_evaluation: Mapped[datetime]


class InferenceAlertEvent(Base):
    __tablename__ = "inference_alert_events"
    __table_args__ = (Index("ix_inference_alert_events_issuer_time", "issuer_ref", "created_at"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issuer_ref: Mapped[str] = mapped_column(String(64))
    alert_key: Mapped[str] = mapped_column(String(64))
    service: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(String(120))
    rule: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(8))
    transition: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime]


class InferenceAlertPolicy(Base):
    __tablename__ = "inference_alert_policies"
    __table_args__ = (CheckConstraint("version >= 1 AND gpu_percent BETWEEN 1 AND 100 AND ttfa_ms BETWEEN 1 AND 600000 AND failure_percent BETWEEN 1 AND 100 AND min_samples BETWEEN 1 AND 10000 AND consecutive BETWEEN 2 AND 10", name="alert_policy_bounds"),)
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    service: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int]
    gpu_percent: Mapped[int]
    ttfa_ms: Mapped[int]
    failure_percent: Mapped[int]
    min_samples: Mapped[int]
    consecutive: Mapped[int]


class InferenceAlertHeartbeat(Base):
    __tablename__ = "inference_alert_heartbeats"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_success: Mapped[datetime]
    observations: Mapped[int]


class InferenceAlertDelivery(Base):
    __tablename__ = "inference_alert_deliveries"
    __table_args__ = (
        UniqueConstraint("issuer_ref", "event_id", "channel", name="alert_delivery_unique"),
        Index("ix_alert_delivery_due", "issuer_ref", "status", "next_attempt"),
        Index("ix_alert_delivery_created", "issuer_ref", "created_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issuer_ref: Mapped[str] = mapped_column(String(64))
    event_id: Mapped[int | None] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(8), default="alert", server_default="alert")
    channel: Mapped[str] = mapped_column(String(64))
    target_ref: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int]
    created_at: Mapped[datetime]
    next_attempt: Mapped[datetime]
    lease_until: Mapped[datetime | None]
    lease_token: Mapped[str | None] = mapped_column(String(32))
    finished_at: Mapped[datetime | None]
    error_code: Mapped[str | None] = mapped_column(String(32))


class ManagedAlertWebhook(Base):
    __tablename__ = "managed_alert_webhooks"
    __table_args__ = (UniqueConstraint("issuer_ref", "name", name="managed_alert_channel_unique"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    issuer_ref: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(64))
    format: Mapped[str] = mapped_column(String(16))
    credential_ciphertext: Mapped[str] = mapped_column(Text)
    host: Mapped[str] = mapped_column(String(253))
    signed: Mapped[bool]
    version: Mapped[int]
    generation: Mapped[str] = mapped_column(String(64))
    shadowed: Mapped[bool] = mapped_column(default=False,server_default="false")
    enabled: Mapped[bool]
    services: Mapped[list] = mapped_column(JSONB)
    critical_only: Mapped[bool]


class AlertWebhookBinding(Base):
    __tablename__ = "alert_webhook_bindings"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    channel: Mapped[str] = mapped_column(String(64), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    generation: Mapped[str] = mapped_column(String(64))


class InferenceWebhookPreference(Base):
    __tablename__ = "inference_webhook_preferences"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    channel: Mapped[str] = mapped_column(String(64), primary_key=True)
    target_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int]
    enabled: Mapped[bool]
    services: Mapped[list] = mapped_column(JSONB)
    critical_only: Mapped[bool]


class StageOperation(Base):
    __tablename__ = "stage_operations"
    __table_args__ = (Index("ix_stage_operations_issuer_time","issuer_ref","created_at"),)
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    monitor_id: Mapped[str] = mapped_column(String(64))
    target_ref: Mapped[str] = mapped_column(String(64))
    service: Mapped[str] = mapped_column(String(32))
    replica: Mapped[str] = mapped_column(String(12))
    started_at: Mapped[datetime]
    state: Mapped[str] = mapped_column(String(24))
    code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class ServiceMaintenance(Base):
    __tablename__ = "service_maintenance"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    service: Mapped[str] = mapped_column(String(66), primary_key=True)
    paused: Mapped[bool]
    version: Mapped[int]
    updated_at: Mapped[datetime]


class GatewayRouteHealth(Base):
    __tablename__ = "gateway_route_health"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    route_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    healthy: Mapped[bool]
    sampled_at: Mapped[datetime]
    healthy_since: Mapped[datetime | None]


class NativeProbe(Base):
    __tablename__ = "native_probes"
    issuer_ref: Mapped[str] = mapped_column(String(64),primary_key=True)
    monitor_id: Mapped[str] = mapped_column(String(64),primary_key=True)
    target_ref: Mapped[str] = mapped_column(String(64))
    id: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    mode: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16))
    code: Mapped[str | None] = mapped_column(String(40))
    started_at: Mapped[datetime]
    deadline: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    ttft_ms: Mapped[int | None]
    ttfa_ms: Mapped[int | None]
    total_ms: Mapped[int | None]


class ProviderModelProbe(Base):
    __tablename__ = "provider_model_probes"
    issuer_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("provider_models.id", ondelete="CASCADE"), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), primary_key=True)
    target_ref: Mapped[str] = mapped_column(String(64))
    id: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    provider_version: Mapped[int]
    model_version: Mapped[int]
    state: Mapped[str] = mapped_column(String(16))
    code: Mapped[str | None] = mapped_column(String(40))
    started_at: Mapped[datetime]
    deadline: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    first_output_ms: Mapped[int | None]
    total_ms: Mapped[int | None]


class RollingJob(Base):
    __tablename__ = "rolling_jobs"
    __table_args__ = (Index("ix_rolling_jobs_issuer_time","issuer_ref","created_at"),)
    issuer_ref: Mapped[str] = mapped_column(String(64),primary_key=True)
    id: Mapped[str] = mapped_column(String(32),primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    service: Mapped[str] = mapped_column(String(32))
    stage: Mapped[str] = mapped_column(String(16))
    plan: Mapped[list] = mapped_column(JSONB)
    cursor: Mapped[int]
    state: Mapped[str] = mapped_column(String(16))
    code: Mapped[str | None] = mapped_column(String(64))
    stop_requested: Mapped[bool]
    gate_version: Mapped[int | None]
    operation_id: Mapped[str | None] = mapped_column(String(32))
    probe_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    deadline: Mapped[datetime]
