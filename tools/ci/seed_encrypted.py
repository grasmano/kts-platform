"""CI only (job prod-stack): one synthetic user with an encrypted TOTP secret and one synthetic
integration password, so that the restore drill decrypts real records, not zero of them (review of
Gate 5, S14); and one stored file of a Logistics Audit import, so that the backup and the drill
check a stored file against the database, not zero of them. Nothing here is a real person, a real
account or a real invoice: the file is a few bytes of text under an .xlsx name.

Runs inside the web container of the production stack, with its environment:

    sh deploy/prod/kts-compose.sh exec -T web python - < tools/ci/seed_encrypted.py
"""

import hashlib
from datetime import UTC, datetime

from app.cli import keyring, secret_box
from app.core.auth.models import User
from app.core.config import get_settings
from app.core.credentials.models import IntegrationCredential
from app.core.db import create_db_engine, create_session_factory, session_scope
from app.modules.logistics_audit.config import get_settings as audit_settings
from app.modules.logistics_audit.models import ImportFile, ImportStatus, SourceType

content = b"synthetic import file of the restore drill"
digest = hashlib.sha256(content).hexdigest()
audit = audit_settings()
audit.ensure_directories()
(audit.files_dir / f"{digest}.xlsx").write_bytes(content)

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
        db.add(
            ImportFile(
                source_type=SourceType.DPD_INVOICE.value,
                carrier="dpd",
                original_name="synthetic.xlsx",
                sha256=digest,
                size_bytes=len(content),
                status=ImportStatus.IMPORTED.value,
                row_count=0,
            )
        )
finally:
    engine.dispose()
print("seeded: 1 TOTP secret, 1 integration password, 1 stored import file (synthetic)")
