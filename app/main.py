from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config
from .db import Base, engine, get_db
from .models import ConsentRecord, User
from .routers import admin, auth, chat, errands, mpesa, notifications, photos, privacy, public, storage

STATIC = Path(__file__).resolve().parent.parent / "static"

# Everything is served from our own origin: no third-party scripts, fonts, trackers or CDNs.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; font-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if config.AUTO_CREATE_TABLES:
        Base.metadata.create_all(engine)  # development and tests; production sets AUTO_CREATE_TABLES=false and runs Alembic
    if not config.business_complete():
        config.log.warning("business.json still has placeholder values. Fill them in before launch.")
    yield


app = FastAPI(title="QuickDrop", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=(), payment=()"
    resp.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith("/api"):
        resp.headers.setdefault("Cache-Control", "no-store")
    if config.FORCE_HTTPS:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return resp


for r in (auth.router, public.router, errands.router, photos.router, chat.router, storage.router, mpesa.router,
          notifications.router, privacy.router, admin.router):
    app.include_router(r)


def _unsubscribe(token: str, db: Session) -> bool:
    user = db.scalar(select(User).where(User.unsubscribe_token == token))
    if not user or user.deleted_at:
        return False
    if user.marketing_email_opt_in:
        user.marketing_email_opt_in = False
        db.add(ConsentRecord(user_id=user.id, purpose="marketing_email",
                             document_version=config.DOC_VERSIONS["privacy"], granted=False))
        db.commit()
    return True


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><link rel="icon" type="image/png" href="/static/img/quickdrop-logo.png"><link rel="stylesheet" href="/static/styles.css"></head><body><main id="main" class="narrow">
<h1 tabindex="-1">{title}</h1><p>{text}</p><p><a href="/">Back to QuickDrop</a></p></main></body></html>"""


@app.get("/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe_page(token: str, db: Session = Depends(get_db)):
    ok = _unsubscribe(token, db)
    return PAGE.format(title="You are unsubscribed" if ok else "Link not recognised",
                       text="We will not send you marketing emails. You will still get receipts and security notices about your orders."
                       if ok else "This unsubscribe link is not valid. You can also change your choice any time under Account in the app.")


@app.post("/unsubscribe/{token}")
def unsubscribe_one_click(token: str, db: Session = Depends(get_db)):
    """RFC 8058 one-click unsubscribe, used by mail apps via the List-Unsubscribe-Post header."""
    return {"unsubscribed": _unsubscribe(token, db)}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")
