"""Create depots, storage units and (optionally) staff / demo accounts.

Usage:
  python scripts/seed.py --admin-phone 0712345678 --admin-password 'a-long-password'
  python scripts/seed.py --demo        # local testing only: adds clearly-labelled demo users

Demo data never includes ratings, reviews or testimonials."""
import argparse
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import Depot, StorageUnit, User  # noqa: E402
from app.schemas import normalize_phone  # noqa: E402
from app.security import hash_password  # noqa: E402

DEPOTS = [
    ("QuickDrop Depot 1 (Zone A)", "A", "[ADDRESS TO BE CONFIRMED], near Railways and bus stations"),
    ("QuickDrop Depot 2 (Zone B)", "B", "[ADDRESS TO BE CONFIRMED], near Kencom and Tom Mboya Street"),
]
UNITS_PER_DEPOT = {"small": 20, "medium": 14, "large": 6}


def add_user(db, name, phone, password, role, verified=False):
    phone = normalize_phone(phone)
    if db.scalar(select(User).where(User.phone == phone)):
        print(f"exists: {phone}")
        return
    db.add(User(full_name=name, phone=phone, password_hash=hash_password(password), role=role, runner_verified=verified,
                verification_ref="demo" if verified else None, unsubscribe_token=secrets.token_urlsafe(32)))
    print(f"created {role}: {phone}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin-phone")
    ap.add_argument("--admin-password")
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if not db.scalar(select(Depot)):
            for name, zone, addr in DEPOTS:
                d = Depot(name=name, zone=zone, address_text=addr)
                db.add(d)
                db.flush()
                for size, n in UNITS_PER_DEPOT.items():
                    for i in range(1, n + 1):
                        db.add(StorageUnit(depot_id=d.id, size=size, label=f"{size[0].upper()}{i:02d}"))
            print("depots and units created")
        if a.admin_phone and a.admin_password:
            add_user(db, "Administrator", a.admin_phone, a.admin_password, "admin")
        if a.demo:
            pw = "demo-password-123"
            add_user(db, "Demo Customer", "0700000001", pw, "customer")
            add_user(db, "Demo Runner", "0700000002", pw, "runner", verified=True)
            add_user(db, "Demo Attendant", "0700000003", pw, "attendant")
            add_user(db, "Demo Admin", "0700000004", pw, "admin")
            print("DEMO ACCOUNTS (password: demo-password-123). Never use --demo in production.")
        db.commit()


if __name__ == "__main__":
    main()
