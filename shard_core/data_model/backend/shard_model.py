# DO NOT MODIFY - copied from freeshard-controller

from datetime import datetime
from enum import StrEnum, auto
from typing import List

from pydantic import BaseModel, Field, field_validator

from .permission_model import PermissionHolder
from .subscription_model import SubscriptionStatus
from .telemetry_model import Telemetry


class ShardStatus(StrEnum):
    CREATING = auto()
    BLANK = auto()
    PREPARING = auto()
    PREPARED = auto()
    IMAGING = auto()
    STOPPING = auto()
    STOPPED = auto()
    STARTING = auto()
    STANDBY = auto()
    ASSIGNED = auto()
    DELETING = auto()
    EXPANDING_VOLUME = auto()
    UPGRADING = auto()
    RESIZING = auto()
    CUTTING_OVER = auto()
    ERROR = auto()


_VM_SIZE_ORDER = ["xs", "s", "m", "l", "xl"]


class VmSize(StrEnum):
    XS = auto()
    S = auto()
    M = auto()
    L = auto()
    XL = auto()

    def _idx(self) -> int:
        return _VM_SIZE_ORDER.index(self.value)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, VmSize):
            return NotImplemented
        return self._idx() < other._idx()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, VmSize):
            return NotImplemented
        return self._idx() <= other._idx()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, VmSize):
            return NotImplemented
        return self._idx() > other._idx()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, VmSize):
            return NotImplemented
        return self._idx() >= other._idx()

    def __eq__(self, other: object) -> bool:
        return str.__eq__(self, other)

    def __hash__(self) -> int:
        return str.__hash__(self)


class Cloud(StrEnum):
    DEFAULT = auto()
    AZURE = auto()
    OVHCLOUD = auto()
    IONOS = auto()


# A Cube's templateUuid is fixed at creation and IONOS offers no in-place resize in
# either direction, so IonosManager.resize_instance raises. The API consults this to
# refuse with a 409 rather than leave a shard in ERROR.
CLOUDS_WITHOUT_INSTANCE_RESIZE = frozenset({Cloud.IONOS})


class ShardBase(BaseModel):
    machine_id: str | None
    hash_id: str | None = None
    domain: str | None = None
    address: str | None = None
    public_key_pem: str | None = None
    status: ShardStatus
    owner_name: str | None = None
    owner_email: str | None = None
    vm_size: VmSize
    max_vm_size: VmSize | None = None
    time_created: datetime
    time_assigned: datetime | None = None
    expiration_warning_24h_sent: datetime | None = None
    expiration_warning_1h_sent: datetime | None = None
    delete_after: datetime | None = None
    shared_secret: str | None = None
    cloud: Cloud
    # Where within the cloud the VM lives; None until a VM is created.
    location: str | None = None
    volume_id: str | None = None
    volume_size_gb: int | None = None
    auto_managed: bool = True
    core_version: str | None = None
    last_seen_backup: datetime | None = None
    subscription_id: int | None = None
    price_cents: int | None = None
    pending_vm_size: VmSize | None = None
    pending_price_cents: int | None = None
    config_overrides_desired: dict[str, str] = {}
    config_overrides_applied: dict[str, str] = {}

    @property
    def short_id(self) -> str:
        return self.hash_id[:6]


class ShardDb(ShardBase):
    id: int


class ShardWithPermissions(ShardDb, PermissionHolder):
    """ShardDb enriched with permissions loaded from the DB."""

    pass


class ShardSubscriptionSummary(BaseModel):
    status: SubscriptionStatus
    price_cents: int
    currency: str
    next_billing_date: datetime | None = None
    last_payment_failed_at: datetime | None = None
    ended: datetime | None = None
    payer_email: str | None = None
    pending_vm_size: VmSize | None = None
    pending_price_cents: int | None = None
    paypal_manage_url: str


class ShardResponse(ShardWithPermissions):
    telemetry: List[Telemetry]
    telemetry_start: datetime
    telemetry_end: datetime
    subscription: ShardSubscriptionSummary | None = None
    billing_enabled: bool = False
    paypal_client_id: str | None = None
    paypal_environment: str | None = None  # "sandbox" | "live"


class ShardUpdate(BaseModel):
    owner_name: str | None = None
    max_vm_size: VmSize | None = None
    delete_after: datetime | None = None
    status: ShardStatus | None = None
    core_version: str | None = None


class ShardCreateDb(BaseModel):
    machine_id: str | None
    status: ShardStatus
    vm_size: VmSize
    time_created: datetime
    delete_after: datetime | None = None
    cloud: Cloud
    auto_managed: bool = True


class ShardUpdateDb(BaseModel):
    machine_id: str | None = None
    cloud: Cloud | None = None
    location: str | None = None
    hash_id: str | None = None
    domain: str | None = None
    address: str | None = None
    owner_name: str | None = None
    owner_email: str | None = None
    vm_size: VmSize | None = None
    max_vm_size: VmSize | None = None
    expiration_warning_24h_sent: datetime | None = None
    expiration_warning_1h_sent: datetime | None = None
    delete_after: datetime | None = None
    public_key_pem: str | None = None
    status: ShardStatus | None = None
    volume_id: str | None = None
    volume_size_gb: int | None = None
    time_assigned: datetime | None = None
    core_version: str | None = None
    last_seen_backup: datetime | None = None
    subscription_id: int | None = None
    price_cents: int | None = None
    pending_vm_size: VmSize | None = None
    pending_price_cents: int | None = None


class AppUsageReport(BaseModel):
    id: int
    shard_id: int
    year: int
    month: int
    usage: dict[str, int]


class AppUsageReportIn(BaseModel):
    # Bounds reject nonsense from a compromised-but-keyed shard before it fans
    # out into one INSERT per app; legitimate data never approaches them (a
    # month is 1..12, a day count is 0..31, a shard has tens of apps).
    year: int = Field(ge=2020, le=2100)
    month: int = Field(ge=1, le=12)
    usage: dict[str, int]

    @field_validator("usage")
    @classmethod
    def _bound_usage(cls, usage: dict[str, int]) -> dict[str, int]:
        if len(usage) > 1000:
            raise ValueError("too many apps in usage")
        for app_name, days_used in usage.items():
            if len(app_name) > 255:
                raise ValueError("app_name too long")
            if not 0 <= days_used <= 1000:
                raise ValueError("days_used out of range")
        return usage


class SasUrlResponse(BaseModel):
    sas_url: str
    container_name: str


class AssignShardRequest(BaseModel):
    promo_code: str | None = None
    owner_name: str | None = None
    owner_email: str | None = None


class AssignTrialRequest(BaseModel):
    owner_email: str | None = None


class AssignShardResponse(BaseModel):
    hash_id: str
    domain: str
    code: str
    created: datetime
    valid_until: datetime


class PairingCodeResponse(BaseModel):
    code: str
    created: datetime
    valid_until: datetime


class ConfigOverrideKey(StrEnum):
    """Allowlist of override keys an operator may set. Typing the request key as
    this enum is the single source of truth: it rejects unknown keys with 422 and
    surfaces the allowed set in the OpenAPI schema, so the frontend dropdown is
    generated from it. Adding an override key = one entry here. Each value is a
    valid env-var name by construction, so no separate format validation is
    needed."""

    PAUSE_ENABLED = "PAUSE_ENABLED"
    SUNDIAL_ENABLED = "SUNDIAL_ENABLED"
    OIDC_ENABLED = "OIDC_ENABLED"


def _reject_newline(v: str | None) -> str | None:
    if v is not None and ("\n" in v or "\r" in v):
        raise ValueError("value must not contain newlines")
    return v


class ConfigOverrideRequest(BaseModel):
    key: ConfigOverrideKey
    value: str

    @field_validator("value")
    @classmethod
    def _value_has_no_newline(cls, v: str) -> str:
        return _reject_newline(v)


class DefaultConfigOverrideRequest(ConfigOverrideRequest):
    cloud: Cloud


class DefaultConfigOverride(BaseModel):
    cloud: Cloud
    key: str
    value: str
    updated_at: datetime


class BulkConfigOverrideRequest(BaseModel):
    shard_ids: list[int]
    key: ConfigOverrideKey
    value: str | None = None  # None clears the key on every selected shard
    apply: bool = True  # also start an apply_config on each shard whose override was written

    @field_validator("value")
    @classmethod
    def _value_has_no_newline(cls, v: str | None) -> str | None:
        return _reject_newline(v)


class BulkConfigOverrideResult(BaseModel):
    shard_id: int
    override_written: bool
    apply_started: bool
    error: str | None = None


class BulkConfigOverrideResponse(BaseModel):
    results: list[BulkConfigOverrideResult]


class CoreUpdateRequest(BaseModel):
    target_version: str


class RollbackRequest(BaseModel):
    target_version: str


class ExpandVolumeRequest(BaseModel):
    new_size_gb: int


class ResizeRequest(BaseModel):
    new_vm_size: VmSize


class AddPubkeyRequest(BaseModel):
    pubkey: str


class BulkUpgradeCoreRequest(BaseModel):
    shard_ids: list[int]


class BulkUpgradeCoreResponse(BaseModel):
    upgraded: int
    skipped: int


class InvalidShardStatus(Exception):
    pass


class ShardLifecycleEventDb(BaseModel):
    id: int
    shard_id: int
    timestamp: datetime
    status_to: ShardStatus
    actor: str
    details: str | None = None
    error_message: str | None = None
    error_traceback: str | None = None


class ShardLifecycleEventResponse(ShardLifecycleEventDb):
    actor_owner_name: str | None = None
    actor_db_id: int | None = None
