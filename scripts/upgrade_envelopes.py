"""Offline v2 conversion. The deployer supplies the verified previous release's decoder."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import AppSettings, OAuthTransaction
from app.security.crypto import decrypt_secret, encrypt_secret


def upgrade_envelopes(
    db: Session, settings: Settings, *, read_legacy: Callable[..., str | None]
) -> int:
    changed = 0

    def convert(row: AppSettings | OAuthTransaction, field: str, key: str) -> None:
        nonlocal changed
        value = getattr(row, field)
        if not value:
            return
        if value.startswith("enc:v2:"):
            decrypt_secret(value, secret=key)
            return
        if value.startswith("enc:v1:"):
            clear = read_legacy(value, secret=key)
        elif isinstance(row, AppSettings) and not value.startswith("enc:"):
            clear = value
        else:
            raise ValueError("Neznámý formát údaje.")
        if not clear:
            raise ValueError("Nelze načíst původní údaj.")
        setattr(row, field, encrypt_secret(clear, secret=key))
        db.flush()
        db.refresh(row)
        if decrypt_secret(getattr(row, field), secret=key) != clear:
            raise ValueError("Kontrola převodu selhala.")
        changed += 1

    for config in db.scalars(select(AppSettings).with_for_update()):
        convert(config, "smtp_password", settings.smtp_password_secret or settings.session_secret)
    pending = select(OAuthTransaction).where(OAuthTransaction.result_payload.is_not(None))
    for transaction in db.scalars(pending.with_for_update()):
        convert(transaction, "result_payload", settings.session_secret)
    return changed
