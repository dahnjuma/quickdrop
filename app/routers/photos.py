from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import config, photos
from ..db import get_db
from ..deps import current_user, require_role
from ..models import Errand, ProofPhoto, User, utcnow
from ..notify import notify

router = APIRouter(prefix="/api", tags=["photos"])
MAX_PER_KIND = 3


@router.post("/errands/{errand_id}/photos", status_code=201)
async def upload_photo(errand_id: int, request: Request, kind: str, user: User = Depends(require_role("runner")),
                       db: Session = Depends(get_db)):
    """Body is the raw image file (no multipart needed). Only the assigned runner can add photos."""
    e = db.get(Errand, errand_id)
    if not e or e.runner_id != user.id:
        raise HTTPException(404, "Errand not found.")
    if kind not in ("pickup", "delivery"):
        raise HTTPException(422, "Photo type must be pickup or delivery.")
    allowed = ("in_progress", "picked_up") if kind == "pickup" else ("picked_up",)
    if e.status not in allowed:
        raise HTTPException(409, "You cannot add this photo at this stage of the errand.")
    if db.scalar(select(func.count(ProofPhoto.id)).where(ProofPhoto.errand_id == e.id, ProofPhoto.kind == kind)) >= MAX_PER_KIND:
        raise HTTPException(409, f"You can add up to {MAX_PER_KIND} {kind} photos.")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > config.MAX_PHOTO_BYTES:
        raise HTTPException(413, "The photo is larger than 6 MB.")
    raw = await request.body()
    try:
        data = photos.clean_image(raw)
    except photos.BadImage as exc:
        raise HTTPException(422, str(exc))
    row = ProofPhoto(errand_id=e.id, uploader_id=user.id, kind=kind, filename=photos.save(data))
    db.add(row)
    notify(db, e.customer_id, "photo", "Photo added", f"A {kind} photo was added to “{e.title}”.", "#/errands")
    db.commit()
    return {"photo_id": row.id, "kind": kind}


def _can_see(db: Session, errand_id: int, user: User) -> Errand:
    e = db.get(Errand, errand_id)
    if not e or (user.id not in (e.customer_id, e.runner_id) and user.role != "admin"):
        raise HTTPException(404, "Errand not found.")
    return e


@router.get("/errands/{errand_id}/photos")
def list_photos(errand_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _can_see(db, errand_id, user)
    rows = db.scalars(select(ProofPhoto).where(ProofPhoto.errand_id == errand_id).order_by(ProofPhoto.id)).all()
    return [{"photo_id": r.id, "kind": r.kind, "taken_at": r.created_at.isoformat() + "Z"} for r in rows]


@router.get("/photos/{photo_id}")
def get_photo(photo_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Photos are never public: only the two people on the errand (and staff) can open them."""
    row = db.get(ProofPhoto, photo_id)
    if not row:
        raise HTTPException(404, "Photo not found.")
    _can_see(db, row.errand_id, user)
    f = photos.path(row.filename)
    if not f.exists():
        raise HTTPException(404, "Photo no longer available.")
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})
