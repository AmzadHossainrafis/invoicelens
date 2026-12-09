"""Sign up, sign in, sessions, and workspace membership."""
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .. import auth as A
from ..auth import Auth, get_auth
from ..config import settings
from ..db import SessionLocal
from ..models import AuthSession, Membership, User, Workspace
from .common import require_api_key

router = APIRouter(dependencies=[Depends(require_api_key)], tags=["accounts"])
log = logging.getLogger("invoicelens.accounts")  # user and workspace ids only

WRONG_LOGIN = "Wrong email or password"


class SignupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=320)
    password: str = Field(max_length=A.MAX_PASSWORD)
    name: str | None = Field(None, max_length=200)


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=320)
    password: str = Field(max_length=A.MAX_PASSWORD)


class SwitchIn(BaseModel):
    workspace_id: str = Field(max_length=36)


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class MemberIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=320)
    role: str = "member"


class RoleIn(BaseModel):
    role: str


def _user_out(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name}


def _me(s, user: User, workspace_id: str) -> dict:
    rows = s.execute(select(Workspace, Membership.role).join(Membership).where(
        Membership.user_id == user.id).order_by(Workspace.name)).all()
    current = next(((w, r) for w, r in rows if w.id == workspace_id), rows[0] if rows else (None, None))
    return {"user": _user_out(user),
            "workspace": {"id": current[0].id, "name": current[0].name} if current[0] else None,
            "role": current[1],
            "workspaces": [{"id": w.id, "name": w.name, "role": r} for w, r in rows]}


@router.post("/auth/signup", status_code=201, summary="Create an account and its personal workspace")
def signup(body: SignupIn, x_client_ip: str | None = Header(default=None)):
    email = A.normalize_email(body.email)
    if not A.valid_email(email):
        raise HTTPException(422, "Enter a valid email address")
    if len(body.password) < A.MIN_PASSWORD:
        raise HTTPException(422, f"Use a password of at least {A.MIN_PASSWORD} characters")
    if A.rate_limited(f"signup:ip:{A.client_ip(x_client_ip)}", settings.signups_per_hour_per_ip, 3600):
        raise HTTPException(429, "Too many sign-ups from this network: try again later")
    name = (body.name or "").strip() or None
    with SessionLocal() as s:
        user = User(email=email, name=name, password_hash=A.hash_password(body.password))
        ws = Workspace(name=f"{name or email.split('@')[0]}'s workspace")
        s.add_all([user, ws])
        try:
            s.flush()
        except IntegrityError:
            s.rollback()
            raise HTTPException(409, "An account with this email already exists: sign in instead") from None
        s.add(Membership(workspace_id=ws.id, user_id=user.id, role="owner"))
        token = A.create_session(s, user.id, ws.id)
        s.commit()
        log.info("signup: user %s, workspace %s", user.id, ws.id)
        return {"token": token, **_me(s, user, ws.id)}


@router.post("/auth/login", summary="Sign in: returns a session token")
def login(body: LoginIn, x_client_ip: str | None = Header(default=None)):
    email = A.normalize_email(body.email)
    limits = A.login_limits(email, A.client_ip(x_client_ip))
    if any(A.over_limit(key, n) for key, n in limits):
        raise HTTPException(429, "Too many failed sign-in attempts: wait 15 minutes and try again")
    with SessionLocal() as s:
        user = s.scalar(select(User).where(User.email == email))
        ok = A.verify_password(user.password_hash if user else None, body.password)
        if not ok or user is None or not user.is_active:
            for key, n in limits:  # only failures count: signing in successfully never locks anyone out
                A.rate_limited(key, n, 900)
            log.info("login failed")
            raise HTTPException(401, WRONG_LOGIN)
        if A.needs_rehash(user.password_hash):
            user.password_hash = A.hash_password(body.password)
        ws_id = s.scalar(select(Membership.workspace_id).where(Membership.user_id == user.id)
                         .order_by(Membership.created_at).limit(1))
        if ws_id is None:  # every account gets a workspace at signup; recreate one if it was lost
            ws = Workspace(name=f"{user.name or email.split('@')[0]}'s workspace")
            s.add(ws)
            s.flush()
            s.add(Membership(workspace_id=ws.id, user_id=user.id, role="owner"))
            ws_id = ws.id
        token = A.create_session(s, user.id, ws_id)
        s.commit()
        log.info("login: user %s", user.id)
        return {"token": token, **_me(s, user, ws_id)}


@router.post("/auth/logout", status_code=204, summary="End this session")
def logout(auth: Auth = Depends(get_auth)):
    with SessionLocal() as s:
        sess = s.get(AuthSession, auth.token_hash)
        if sess:
            s.delete(sess)
            s.commit()
    return Response(status_code=204)


@router.get("/auth/me", summary="The signed-in user, the current workspace and role")
def me(auth: Auth = Depends(get_auth)):
    with SessionLocal() as s:
        return _me(s, s.get(User, auth.user_id), auth.workspace_id)


@router.post("/auth/workspace", summary="Switch this session to another workspace you belong to")
def switch_workspace(body: SwitchIn, auth: Auth = Depends(get_auth)):
    with SessionLocal() as s:
        if not s.scalar(select(Membership.id).where(Membership.user_id == auth.user_id,
                                                    Membership.workspace_id == body.workspace_id)):
            raise HTTPException(404, "Workspace not found")
        s.get(AuthSession, auth.token_hash).workspace_id = body.workspace_id
        s.commit()
        return _me(s, s.get(User, auth.user_id), body.workspace_id)


# ---------- the current workspace ----------

def _require(auth: Auth, minimum: str) -> None:
    if not A.role_at_least(auth.role, minimum):
        raise HTTPException(403, f"Your role ({auth.role}) can't do this")


def _owners(s, workspace_id: str) -> int:
    """Owners of the workspace, with their rows locked until commit: two owners demoting or
    removing each other at the same moment are serialized, so one of them is refused."""
    return len(s.scalars(select(Membership.id).where(
        Membership.workspace_id == workspace_id, Membership.role == "owner").with_for_update()).all())


@router.patch("/workspace", summary="Rename the current workspace (admins)")
def rename_workspace(body: WorkspaceIn, auth: Auth = Depends(get_auth)):
    _require(auth, "admin")
    with SessionLocal() as s:
        ws = s.get(Workspace, auth.workspace_id)
        ws.name = body.name.strip()
        s.commit()
        return {"id": ws.id, "name": ws.name}


@router.get("/workspace/members", summary="Members of the current workspace")
def list_members(auth: Auth = Depends(get_auth)):
    with SessionLocal() as s:
        rows = s.execute(select(User, Membership).join(Membership, Membership.user_id == User.id).where(
            Membership.workspace_id == auth.workspace_id).order_by(Membership.created_at)).all()
        return {"members": [{**_user_out(u), "role": m.role, "joined_at": m.created_at} for u, m in rows]}


@router.post("/workspace/members", status_code=201, summary="Add an existing account (admins)")
def add_member(body: MemberIn, auth: Auth = Depends(get_auth)):
    _require(auth, "admin")
    if body.role not in A.ROLES:
        raise HTTPException(422, f"role must be one of {', '.join(A.ROLES)}")
    if body.role == "owner" and auth.role != "owner":
        raise HTTPException(403, "Only an owner can add another owner")
    with SessionLocal() as s:
        user = s.scalar(select(User).where(User.email == A.normalize_email(body.email)))
        if user is None:
            raise HTTPException(404, "No account uses this email: ask them to sign up first")
        if s.scalar(select(Membership.id).where(Membership.workspace_id == auth.workspace_id,
                                                Membership.user_id == user.id)):
            raise HTTPException(409, "Already a member of this workspace")
        s.add(Membership(workspace_id=auth.workspace_id, user_id=user.id, role=body.role))
        s.commit()
        log.info("member added: user %s to workspace %s as %s", user.id, auth.workspace_id, body.role)
        return {**_user_out(user), "role": body.role}


@router.patch("/workspace/members/{user_id}", summary="Change a member's role (admins)")
def change_role(user_id: str, body: RoleIn, auth: Auth = Depends(get_auth)):
    _require(auth, "admin")
    if body.role not in A.ROLES:
        raise HTTPException(422, f"role must be one of {', '.join(A.ROLES)}")
    with SessionLocal() as s:
        owners = _owners(s, auth.workspace_id)  # locks first, then reads the member
        m = s.scalar(select(Membership).where(Membership.workspace_id == auth.workspace_id,
                                              Membership.user_id == user_id))
        if m is None:
            raise HTTPException(404, "Member not found")
        if "owner" in (m.role, body.role) and auth.role != "owner":
            raise HTTPException(403, "Only an owner can make or change an owner")
        if m.role == "owner" and body.role != "owner" and owners == 1:
            raise HTTPException(409, "A workspace needs at least one owner")
        m.role = body.role
        s.commit()
        log.info("role changed: user %s in workspace %s to %s", user_id, auth.workspace_id, body.role)
        return {"user_id": user_id, "role": m.role}


@router.delete("/workspace/members/{user_id}", status_code=204,
               summary="Remove a member (admins), or leave the workspace (yourself)")
def remove_member(user_id: str, auth: Auth = Depends(get_auth)):
    if user_id != auth.user_id:
        _require(auth, "admin")
    with SessionLocal() as s:
        owners = _owners(s, auth.workspace_id)
        m = s.scalar(select(Membership).where(Membership.workspace_id == auth.workspace_id,
                                              Membership.user_id == user_id))
        if m is None:
            raise HTTPException(404, "Member not found")
        if m.role == "owner" and user_id != auth.user_id and auth.role != "owner":
            raise HTTPException(403, "Only an owner can remove an owner")
        if m.role == "owner" and owners == 1:
            raise HTTPException(409, "A workspace needs at least one owner")
        s.delete(m)
        s.commit()
        log.info("member removed: user %s from workspace %s", user_id, auth.workspace_id)
    return Response(status_code=204)
