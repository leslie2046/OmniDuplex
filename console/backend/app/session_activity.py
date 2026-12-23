"""Namespace claimed SDK identities away from verified Console identities."""
import re

from sqlalchemy import String, case, cast, distinct, func, literal

SDK_USER_HEADER = "x-omniduplex-user-id"
SDK_DEFAULT_USER = "defaultUser"
SDK_USER_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def sdk_display_user(row):
    return SDK_DEFAULT_USER if row.source == "sdk" and row.sdk_user_ref is None else None


def active_user_count(log):
    actor = cast(func.coalesce(log.browser_user_id, log.user_id), String)
    identity = case((log.source == "browser", literal("console:") + actor),
                    (log.sdk_user_ref.is_not(None), literal("sdk:") + log.sdk_user_ref),
                    else_=literal("sdk-default:") + log.app_id)
    return func.count(distinct(identity))


def sdk_default_groups(log):
    return func.count(distinct(log.app_id)).filter(log.source == "sdk", log.sdk_user_ref.is_(None))
