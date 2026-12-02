from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from .db import get_db
from .models import User
from .security import decode_token


def current_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Please log in.")
    uid = decode_token(authorization[7:].strip())
    user = db.get(User, uid) if uid else None
    if not user or user.deleted_at:
        raise HTTPException(401, "Your session has ended. Please log in again.")
    return user


def require_role(*roles: str):
    def dep(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, "This action is not available for your account type.")
        return user
    return dep
