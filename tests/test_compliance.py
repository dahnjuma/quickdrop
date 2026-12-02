"""Automated checks for the launch checklist: policies, consent, data minimisation,
third-party code, claims, accessibility and contrast."""
import re
from pathlib import Path

from app import config
from app.db import Base

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"


def static_text(*suffixes):
    return {p.name: p.read_text(encoding="utf-8") for p in STATIC.iterdir() if p.suffix in suffixes}


# ---------- policies, business details ----------
def test_all_four_policies_exist_and_render(client):
    for doc in ("privacy", "terms", "refunds", "cookies"):
        r = client.get(f"/api/legal/{doc}").json()
        assert r["version"] and "<h1" in r["html"]
        assert "{{" not in r["html"], f"unreplaced placeholder in {doc}"
        assert r["draft"] is True  # stays a draft until a lawyer signs off and business details are filled in
    assert client.get("/api/legal/unknown").status_code == 404


def test_policies_cover_required_topics(client):
    privacy = client.get("/api/legal/privacy").json()["html"].lower()
    for topic in ("what we collect", "your rights", "children", "how long we keep", "delete your account", "data protection commissioner"):
        assert topic in privacy
    assert "do not sell" in privacy or "do not sell your personal data" in privacy
    cookies = client.get("/api/legal/cookies").json()["html"]
    assert "qd_session" in cookies and "qd_cookie_choice" in cookies
    refunds = client.get("/api/legal/refunds").json()["html"].lower()
    assert "storage" in refunds and "errands" in refunds and "24 hours" in refunds


def test_business_details_exposed_and_flagged_until_filled(client):
    b = client.get("/api/business").json()
    for key in ("legal_name", "registration_number", "tax_pin", "physical_address", "contact_email", "contact_phone", "privacy_email"):
        assert key in b
    assert client.get("/api/health").json()["business_details_complete"] is False  # placeholders still present
    assert config.business_complete({k: "x" for k in b}) is True


# ---------- consent, dark patterns ----------
def test_no_prechecked_boxes_in_api_or_ui():
    from app.schemas import RegisterIn
    for f in ("accept_terms", "accept_privacy", "confirm_18_plus", "marketing_email_opt_in"):
        assert RegisterIn.model_fields[f].default is False
    js = (STATIC / "app.js").read_text()
    assert not re.search(r"check\('c-[a-z0-9-]+',[^;]*?,\s*true\)", js)


def test_cookie_banner_has_equal_accept_and_reject(client):
    js = (STATIC / "app.js").read_text()
    assert "btn('Accept all'" in js and "btn('Reject optional'" in js
    # Same class (no extra emphasis on accept): both are created with no style argument.
    assert re.search(r"btn\('Accept all', \(\) => \{[^}]*\}\)", js) and re.search(r"btn\('Reject optional', \(\) => \{[^}]*\}\)", js)
    assert "ck-an" in js and "checked: true } : {}" in js  # optional category defaults to off unless previously chosen


def test_no_dark_pattern_wording():
    text = " ".join(static_text(".html", ".js").values()).lower()
    for phrase in ("only 1 left", "hurry", "limited time", "act now", "no thanks, i don't", "don't miss out", "countdown"):
        assert phrase not in text


# ---------- data minimisation ----------
def test_no_unnecessary_personal_data_columns():
    cols = {c.name.lower() for t in Base.metadata.tables.values() for c in t.columns}
    forbidden = {"dob", "date_of_birth", "birthdate", "national_id", "id_number", "passport", "ip", "ip_address", "user_agent",
                 "device_id", "latitude", "longitude", "lat", "lng", "gps", "address", "home_address", "gender", "photo"}
    assert not (cols & forbidden), cols & forbidden


# ---------- third-party code & assets ----------
def test_no_third_party_sdks_or_remote_assets():
    for name, text in static_text(".html", ".js", ".css").items():
        urls = [u for u in re.findall(r"https?://[^\s'\")]+", text) if "www.w3.org" not in u]
        assert not urls, f"{name} references external URLs: {urls}"
    assert "@font-face" not in (STATIC / "styles.css").read_text()


def test_dependencies_are_the_audited_set():
    reqs = {re.split(r"[<>=\[]", l.strip())[0].lower() for l in (ROOT / "requirements.txt").read_text().splitlines()
            if l.strip() and not l.startswith("#")}
    assert reqs == {"fastapi", "uvicorn", "sqlalchemy", "psycopg", "pyjwt", "httpx", "pillow", "cryptography", "alembic", "pytest"}


def test_security_headers_and_csp(client):
    for path in ("/", "/api/health"):
        h = client.get(path).headers
        csp = h["content-security-policy"]
        assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "unsafe-eval" not in csp
        assert "frame-ancestors 'none'" in csp
        assert h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "no-referrer"
        assert "geolocation=()" in h["permissions-policy"]


def test_no_inline_script_or_style_in_html():
    html = (STATIC / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html) and "style=" not in html
    assert "style:" not in (STATIC / "app.js").read_text()  # inline styles would be blocked by CSP


def test_only_one_innerhtml_and_it_is_server_text():
    js = (STATIC / "app.js").read_text()
    assert js.count("innerHTML") == 2 and "content.innerHTML = d.html" in js  # (second hit is the explanatory comment)


# ---------- claims ----------
def test_no_unsupported_claims(client):
    text = " ".join(static_text(".html", ".js").values())
    for doc in ("privacy", "terms", "refunds", "cookies"):
        text += client.get(f"/api/legal/{doc}").json()["html"]
    for word in ("fastest", "best ", "guaranteed", "100%", "cheapest", "safest", "#1", "number one", "risk-free", "insured", "award"):
        assert word not in text.lower(), word


def test_no_testimonials_or_fake_review_content():
    text = " ".join(static_text(".html", ".js").values()).lower()
    assert "testimonial" not in text and "what our customers say" not in text
    assert "demo" not in text.replace("demographic", "")  # demo data never ships in the UI


# ---------- accessibility ----------
def test_images_have_alt_text():
    html = (STATIC / "index.html").read_text()
    imgs = re.findall(r"<img\b[^>]*>", html)
    assert len(imgs) >= 2
    for tag in imgs:
        assert re.search(r'\balt="[^"]+"', tag), tag
        assert "width=" in tag and "height=" in tag


def test_footer_uses_quickdrop_brand():
    html = (STATIC / "index.html").read_text()
    footer = html.split("<footer", 1)[1].split("</footer>", 1)[0]
    assert 'src="/static/img/quickdrop-logo.png"' in footer
    assert "LogiCore" not in footer and "A service of" not in footer


def test_page_landmarks_and_skip_link():
    html = (STATIC / "index.html").read_text()
    assert '<html lang="en">' in html and '<main id="main"' in html and 'class="skip-link" href="#main"' in html
    assert 'aria-label="Main"' in html and 'role="status"' in html and 'role="alert"' in html
    assert html.index("skip-link") < html.index("cookie-banner") < html.index("site-header")  # keyboard users reach the banner early


def test_keyboard_focus_styles_and_touch_targets():
    css = (STATIC / "styles.css").read_text()
    assert ":focus-visible" in css and "outline: 3px" in css
    assert "min-height: 44px" in css and "prefers-reduced-motion" in css
    assert "outline: none" not in css.replace("main:focus, h1:focus { outline: none; }", "")


def test_every_form_control_is_labelled_in_js():
    js = (STATIC / "app.js").read_text()
    assert "h('label', { for: id }, text)" in js  # field() always pairs label and input
    assert "<div" not in js  # no hand-written markup strings


def _lum(hex_):
    hex_ = hex_.lstrip("#")
    r, g, b = [int(hex_[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_colour_contrast_meets_wcag_aa():
    css = (STATIC / "styles.css").read_text()
    v = dict(re.findall(r"--([a-z-]+):\s*(#[0-9a-fA-F]{6})", css))
    text_pairs = [("ink", "bg"), ("ink", "surface"), ("muted", "bg"), ("muted", "surface"), ("link", "bg"), ("link", "surface"),
                  ("on-dark", "primary"), ("on-dark", "primary-hover"), ("on-dark", "danger"), ("danger", "bg"), ("success", "bg"),
                  ("on-dark", "dark"), ("ink", "bg")]
    for fg, bg in text_pairs:
        assert ratio(v[fg], v[bg]) >= 4.5, (fg, bg, ratio(v[fg], v[bg]))
    for fg, bg in [("border", "bg"), ("focus", "bg")]:  # non-text UI components need 3:1
        assert ratio(v[fg], v[bg]) >= 3.0, (fg, bg)
    # the logo colours alone are NOT used for text, because they are too light:
    assert ratio(v["brand-cyan"], v["bg"]) < 4.5
    for cls in ("color: var(--brand-cyan)", "color: var(--brand-red)"):
        assert cls not in css


# ---------- additions for photos, chat, notifications, payments ----------
def test_policies_describe_photos_chat_notifications_and_retention(client):
    privacy = client.get("/api/legal/privacy").json()["html"].lower()
    for topic in ("proof photos", "chat messages", "notifications", "location and camera details are removed", "safaricom",
                  f"{config.PHOTO_RETENTION_DAYS} days", f"{config.CHAT_RETENTION_DAYS} days"):
        assert topic in privacy, topic
    terms = client.get("/api/legal/terms").json()["html"].lower()
    assert "photograph the item only" in terms and "delivery pin" in terms and "chat" in terms
    refunds = client.get("/api/legal/refunds").json()["html"].lower()
    assert "after cancelling" in refunds and "refund the full amount automatically" in refunds


def test_js_created_images_have_alt_text_and_file_inputs_are_labelled():
    js = (STATIC / "app.js").read_text()
    for tag in re.findall(r"h\('img',\s*\{[^}]*\}", js):
        assert "alt:" in tag, tag
    assert "h('label', { for: id }, kind === 'delivery'" in js  # photo input has a visible label


def test_chat_and_notification_regions_are_announced_to_screen_readers():
    js = (STATIC / "app.js").read_text()
    assert "role: 'log'" in js and "'aria-live': 'polite'" in js and "'aria-label': aria" in js


def test_photos_are_not_served_from_the_static_folder():
    assert not any(p.suffix in (".jpg", ".jpeg") for p in STATIC.rglob("*"))
    assert "photos" in str(config.UPLOAD_DIR) or config.UPLOAD_DIR.name != "static"


def test_no_secrets_in_repo_defaults():
    env = (ROOT / ".env.example").read_text()
    assert "MPESA_CONSUMER_SECRET=" in env and not re.search(r"MPESA_[A-Z_]+=\S", env.replace("MPESA_PROVIDER=mock", "").replace("MPESA_ENV=sandbox", "").replace("MPESA_B2C_PATH=/mpesa/b2c/v1/paymentrequest", "").replace("MPESA_TRANSACTION_TYPE=CustomerPayBillOnline", ""))


def test_dotenv_loader_is_safe(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text('# comment\nQD_TEST_A=hello\nQD_TEST_B="quoted value"\nQD_TEST_EMPTY=\nQD_TEST_KEEP=from-file\nnot a line\n', encoding="utf-8")
    monkeypatch.setenv("QD_TEST_KEEP", "from-environment")
    for k in ("QD_TEST_A", "QD_TEST_B", "QD_TEST_EMPTY"):
        monkeypatch.delenv(k, raising=False)
    applied = config.load_dotenv(f)
    import os
    assert os.environ["QD_TEST_A"] == "hello" and os.environ["QD_TEST_B"] == "quoted value"
    assert "QD_TEST_EMPTY" not in os.environ and os.environ["QD_TEST_KEEP"] == "from-environment" and set(applied) == {"QD_TEST_A", "QD_TEST_B"}
    for k in ("QD_TEST_A", "QD_TEST_B"):
        os.environ.pop(k, None)
    assert config.load_dotenv(tmp_path / "missing.env") == {}
