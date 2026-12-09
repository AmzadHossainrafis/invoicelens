"""Accounts, sessions and the per-request tenant context.

Passwords: argon2id. Sessions: a random 256-bit token; the client keeps it (the web app in an
HttpOnly cookie) and the database stores only its SHA-256, so a database leak gives no usable
sessions. Every data endpoint depends on `tenant`, which yields a Ctx: who is asking, in which
workspace, with which role, and a database session restricted to that workspace (see db.py).
"""
import hashlib
import logging
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterator

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import SessionLocal, tenant_session
from .models import AuthSession, Document, Membership, User

log = logging.getLogger("invoicelens.auth")  # user ids only: never emails or passwords

ROLES = ("viewer", "member", "admin", "owner")  # each includes the rights of the ones before it
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD, MAX_PASSWORD = 10, 256
TOUCH_EVERY = timedelta(minutes=10)  # how often last_seen_at is written

_hasher = PasswordHasher()
# verified against when the email is unknown, so a wrong email takes as long as a wrong password
_DUMMY_HASH = _hasher.hash(secrets.token_hex(16))


def now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def valid_email(email: str) -> bool:
    return len(email) <= 320 and bool(EMAIL_RE.match(email))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored: str | None, password: str) -> bool:
    try:
        return _hasher.verify(stored or _DUMMY_HASH, password) and stored is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored: str) -> bool:
    return _hasher.check_needs_rehash(stored)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user_id: str, workspace_id: str) -> str:
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(token_hash=token_hash(token), user_id=user_id, workspace_id=workspace_id,
                       expires_at=now() + timedelta(days=settings.session_days)))
    return token


def role_at_least(role: str | None, minimum: str) -> bool:
    return role in ROLES and ROLES.index(role) >= ROLES.index(minimum)


# ---------- rate limits (Redis; fail open if Redis is down: logins must keep working) ----------

def rate_limited(key: str, limit: int, window_s: int) -> bool:
    """Count one attempt; True once more than `limit` were made in the window."""
    from .jobs import redis_conn
    try:
        r = redis_conn()
        k = f"ratelimit:{key}"
        n = r.incr(k)
        if n == 1:
            r.expire(k, window_s)
        return n > limit
    except Exception:  # noqa: BLE001
        log.warning("rate limiter unavailable (Redis): allowing the request")
        return False


def over_limit(key: str, limit: int) -> bool:
    """True when `limit` failures are already counted for key (counts nothing itself)."""
    from .jobs import redis_conn
    try:
        return int(redis_conn().get(f"ratelimit:{key}") or 0) >= limit
    except Exception:  # noqa: BLE001
        log.warning("rate limiter unavailable (Redis): allowing the request")
        return False


def login_limits(email: str, ip: str) -> list[tuple[str, int]]:
    """Failed sign-ins are limited per (email, IP) pair, so an attacker can't lock someone out
    from everywhere by failing on purpose; per IP, against password spraying; and per email
    at a much higher bound, against slow brute force spread over many addresses."""
    n, e = settings.login_attempts_per_15min, token_hash(email)
    return [(f"login:pair:{e}:{ip}", n), (f"login:ip:{ip}", n * 5), (f"login:email:{e}", n * 10)]


def client_ip(x_client_ip: str | None) -> str:
    # set by the web app's server-side proxy, which overwrites anything the browser sends
    return (x_client_ip or "unknown").strip()[:64]


# ---------- request context ----------

@dataclass
class Auth:
    user_id: str
    email: str
    name: str | None
    workspace_id: str
    role: str
    token_hash: str


@dataclass
class Ctx:
    """One request from a signed-in user: db is scoped to their current workspace."""
    auth: Auth
    db: Session
    _names: dict[str, str] | None = field(default=None, repr=False)

    @property
    def user_id(self) -> str:
        return self.auth.user_id

    @property
    def workspace_id(self) -> str:
        return self.auth.workspace_id

    @property
    def role(self) -> str:
        return self.auth.role

    def require(self, minimum: str) -> None:
        if not role_at_least(self.role, minimum):
            raise HTTPException(403, f"Your role ({self.role}) can't do this")

    def can_edit(self, doc: Document) -> bool:
        """Admins and owners edit everything in the workspace; members edit what they uploaded."""
        if role_at_least(self.role, "admin"):
            return True
        return self.role == "member" and doc.uploaded_by == self.user_id

    def require_edit(self, doc: Document) -> None:
        if not self.can_edit(doc):
            raise HTTPException(403, "Only the person who uploaded this document, or a workspace "
                                     "admin, can change it")

    def member_names(self) -> dict[str, str]:
        """user id -> display name of this workspace's members (for history: who did what)."""
        if self._names is None:
            with SessionLocal() as s:
                rows = s.execute(select(User.id, User.name, User.email).join(
                    Membership, Membership.user_id == User.id).where(
                    Membership.workspace_id == self.workspace_id)).all()
            self._names = {uid: name or email for uid, name, email in rows}
        return self._names


def bearer_token(authorization: str = Header(default="")) -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(401, "Sign in first", headers={"WWW-Authenticate": "Bearer"})
    return token.strip()


def get_auth(token: str = Depends(bearer_token)) -> Auth:
    th = token_hash(token)
    with SessionLocal() as s:
        sess = s.get(AuthSession, th)
        if sess is None or sess.expires_at <= now():
            if sess is not None:
                s.delete(sess)
                s.commit()
            raise HTTPException(401, "Your session has expired: sign in again",
                                headers={"WWW-Authenticate": "Bearer"})
        user = s.get(User, sess.user_id)
        if user is None or not user.is_active:
            raise HTTPException(401, "Sign in first", headers={"WWW-Authenticate": "Bearer"})
        member = s.scalar(select(Membership).where(Membership.user_id == user.id,
                                                   Membership.workspace_id == sess.workspace_id))
        if member is None:
            # removed from that workspace: move the session to another one they belong to
            member = s.scalar(select(Membership).where(Membership.user_id == user.id)
                              .order_by(Membership.created_at).limit(1))
            if member is None:
                raise HTTPException(403, "You are not a member of any workspace")
            sess.workspace_id = member.workspace_id
            s.commit()
        if now() - sess.last_seen_at > TOUCH_EVERY:
            sess.last_seen_at = now()
            s.commit()
        return Auth(user_id=user.id, email=user.email, name=user.name,
                    workspace_id=member.workspace_id, role=member.role, token_hash=th)


def tenant(auth: Auth = Depends(get_auth)) -> Iterator[Ctx]:
    db = tenant_session(auth.workspace_id)
    try:
        yield Ctx(auth=auth, db=db)
    finally:
        db.close()
