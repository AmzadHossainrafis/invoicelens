"""Operator commands (run inside the api container).

  python -m app.admin claim-orphans <email>
      Documents uploaded before accounts existed belong to no workspace, so nobody can see them.
      This moves all of them, with their pages and invoices, into the workspace that <email>
      owns (their first one). Run it once after upgrading an existing installation.
"""
import sys

from sqlalchemy import select, update

from .db import SessionLocal, init_db
from .models import Document, DocumentPage, Invoice, Membership, User


def claim_orphans(email: str) -> int:
    init_db()
    with SessionLocal() as s:
        user = s.scalar(select(User).where(User.email == email.strip().lower()))
        if user is None:
            raise SystemExit(f"No account uses {email}: sign up in the web app first")
        ws = s.scalar(select(Membership.workspace_id).where(
            Membership.user_id == user.id, Membership.role == "owner").order_by(Membership.created_at).limit(1))
        if ws is None:
            raise SystemExit("That account owns no workspace")
        n = s.execute(update(Document).where(Document.workspace_id.is_(None))
                      .values(workspace_id=ws, uploaded_by=user.id)).rowcount
        for model in (DocumentPage, Invoice):
            s.execute(update(model).where(model.workspace_id.is_(None)).values(workspace_id=ws))
        s.commit()
        return n


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "claim-orphans":
        print(f"{claim_orphans(argv[1])} document(s) moved into the workspace")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
