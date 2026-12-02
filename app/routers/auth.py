import secrets

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..db import get_db
from ..deps import current_user
from ..models import ConsentRecord, User
from ..schemas import LoginIn, RegisterIn
from ..security import (clear_login_failures, create_token, hash_password, login_blocked,
                        record_login_failure, verify_password)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def user_out(u: User) -> dict:
    return {"id": u.id, "name": u.full_name, "display_name": u.display_name, "role": u.role,
            "phone": u.phone, "email": u.email, "runner_verified": u.runner_verified,
            "marketing_email_opt_in": u.marketing_email_opt_in}


@router.post("/register", status_code=201)
def register(body: RegisterIn, db: Session = Depends(get_db)):
    missing = [label for ok, label in [
        (body.accept_terms, "accept the Terms of Service"),
        (body.accept_privacy, "confirm you have read the Privacy Policy"),
        (body.confirm_18_plus, "confirm you are 18 or older"),
    ] if not ok]
    if missing:
        raise HTTPException(422, "To create an account you need to " + ", ".join(missing) + ".")
    if db.scalar(select(User).where(User.phone == body.phone)):
        # Generic wording so the form cannot be used to discover who has an account.
        raise HTTPException(409, "We could not create this account. If you already have one, please log in.")
    user = User(full_name=body.full_name.strip(), phone=body.phone, email=body.email,
                password_hash=hash_password(body.password), role=body.role,
                marketing_email_opt_in=body.marketing_email_opt_in,
                unsubscribe_token=secrets.token_urlsafe(32))
    db.add(user)
    db.flush()
    v = config.DOC_VERSIONS
    for purpose, version, granted in [("terms", v["terms"], True), ("privacy", v["privacy"], True),
                                      ("adult_18_plus", "n/a", True),
                                      ("marketing_email", v["privacy"], body.marketing_email_opt_in)]:
        db.add(ConsentRecord(user_id=user.id, purpose=purpose, document_version=version, granted=granted))
    db.commit()
    return {"token": create_token(user.id), "user": user_out(user)}


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    if login_blocked(body.phone):
        raise HTTPException(429, "Too many attempts. Please wait 15 minutes and try again.")
    user = db.scalar(select(User).where(User.phone == body.phone))
    if not user or user.deleted_at or not verify_password(body.password, user.password_hash):
        record_login_failure(body.phone)
        raise HTTPException(401, "Phone number or password is not correct.")
    clear_login_failures(body.phone)
    return {"token": create_token(user.id), "user": user_out(user)}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return user_out(user)
