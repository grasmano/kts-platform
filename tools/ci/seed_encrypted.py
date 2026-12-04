"""CI only (job prod-stack): one synthetic user with an encrypted TOTP secret and one synthetic
integration password, so that the restore drill decrypts real records, not zero of them (review of
Gate 5, S14). Nothing here is a real person or a real account.

Runs inside the web container of the production stack, with its environment:

    sh deploy/prod/kts-compose.sh exec -T web python - < tools/ci/seed_encrypted.py
"""

from datetime import UTC, datetime

from app.cli import keyring, secret_box
from app.core.auth.models import User
from app.core.config import get_settings
from app.core.credentials.models import IntegrationCredential
from app.core.db import create_db_engine, create_session_factory, session_scope

settings = get_settings()
engine = create_db_engine(settings, "web")
try:
    with session_scope(create_session_factory(engine)) as db:
        totp_secret, totp_key = keyring(settings).encrypt("JBSWY3DPEHPK3PXP")
        db.add(
            User(
                login="ci.synthetic",
                display_name="CI synthetic",
                is_active=True,
                failed_attempts=0,
                failures_since_login=0,
                totp_secret_enc=totp_secret,
                totp_key_id=totp_key,
            )
        )
        password, password_key = secret_box(settings).encrypt("synthetic-password")
        db.add(
            IntegrationCredential(
                integration="erply",
                version=1,
                status="active",
                account="000000",
                username="ci-synthetic",
                secret_enc=password,
                key_id=password_key,
                created_by_login="ci",
                checked_at=datetime.now(UTC),
            )
        )
finally:
    engine.dispose()
print("seeded: 1 TOTP secret, 1 integration password (synthetic)")
