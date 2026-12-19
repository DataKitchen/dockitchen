"""The audit log. A stub until Task 23 replaces the body of `record` with a write to the audit table (C7): every
caller already passes what will be recorded."""
from __future__ import annotations


def record(session, action: str, account, **fields) -> None:
    """Record `action` (`signin`, `signin_failed`, `signout`, ...) by `account` (None when unknown). Does nothing yet."""
    return None
