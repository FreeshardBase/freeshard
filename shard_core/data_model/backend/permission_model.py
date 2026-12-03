# DO NOT MODIFY - copied from freeshard-controller

from enum import StrEnum, auto
from typing import Set

from pydantic import BaseModel, Field


# Always keep this enum in sync with the SQL enum "permission"
# noinspection PyEnum
class Permission(StrEnum):
    LIST_SHARDS = auto()
    READ_SHARD = auto()
    MODIFY_SHARD = auto()
    DELETE_SHARD = auto()
    # Unused: the revenue-share program is paused and its code was removed (migration
    # 0040). Kept here because Postgres can't drop a value from an enum type without
    # recreating it.
    READ_REVENUE_SHARE = auto()
    MODIFY_REVENUE_SHARE = auto()
    ISSUE_BACKUP_RESTORE_TOKEN = auto()
    LIST_PROMO_CODES = auto()
    CREATE_PROMO_CODE = auto()
    MODIFY_PROMO_CODE = auto()
    READ_SETTING = auto()
    MODIFY_SETTING = auto()
    SUPPORT_SHARD = auto()
    SSH_SHARD = auto()
    OPEN_DIAGNOSTIC = auto()
    RUN_DIAGNOSTIC = auto()
    MIGRATE_SHARD = auto()
    SEND_EMAIL = auto()


class PermissionHolder(BaseModel):
    permissions: Set[Permission] = Field(default_factory=set)
