import hashlib
import secrets
from datetime import datetime, timezone

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from .models import Audit, LoginSession, User


def now():
    return datetime.now(timezone.utc)


def digest(value: str):
    return hashlib.sha256(value.encode()).hexdigest()


def lock_access(db: Session):
    # Serialize bootstrap, callback and access changes across API workers.
    db.execute(text("SELECT pg_advisory_xact_lock(704332109)"))


def account_label(username, user_id):
    """Current display identifier; not an authentication or authorization key."""
    return username or f"未同步 (#{user_id})"


def snapshot(user):
    return f"{user.status}/{user.role}"


def record(db, user, action, before=None, actor=None):
    db.flush()
    db.add(Audit(actor_id=actor, user_id=user.id, action=action, before=before,
                 after=snapshot(user), request_id=secrets.token_hex(16)))


def revoke(db, user):
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))


def identity(db, issuer, subject):
    return db.scalar(select(User).filter_by(issuer=issuer, subject=subject).with_for_update())


def bootstrap(db: Session, issuer: str, subject: str):
    if not subject or not subject.isascii() or len(subject) > 255:
        raise ValueError("Expected the exact OIDC subject")
    lock_access(db)
    if db.scalar(select(User.id).filter_by(issuer=issuer, role="admin", status="active", auth_source="oidc").limit(1)):
        return False
    user = identity(db, issuer, subject)
    if user is not None and user.auth_source != 'oidc':
        raise ValueError('Subject belongs to a protected local administrator')
    before = snapshot(user) if user else None
    if user is None:
        user = User(issuer=issuer, subject=subject, name="管理员")
        db.add(user)
    else:
        revoke(db, user)
        user.version += 1
    user.status, user.role = "active", "admin"
    record(db, user, "bootstrap", before)
    return True


if __name__ == "__main__":
    import argparse
    from sqlalchemy import create_engine
    from .config import Settings

    parser = argparse.ArgumentParser(description="Initialize the first admin for the configured issuer")
    parser.add_argument("--subject", required=True)
    args = parser.parse_args()
    config = Settings()
    with Session(create_engine(config.database_url.get_secret_value())) as session, session.begin():
        created = bootstrap(session, config.oidc_issuer, args.subject)
    print("Administrator initialized" if created else "Existing administrator unchanged")
