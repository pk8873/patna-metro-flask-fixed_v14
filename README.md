# Patna Metro Rail Recruitment Portal — Flask

**⚠ UNOFFICIAL DEMO** — Educational project. Not affiliated with PMRCL or
any government body. Do not submit real personal data or real payments.

A production-ready Flask web application that visually clones the Patna Metro
recruitment portal and implements the full backend workflow: candidate
registration, login, online application form with file uploads, **Razorpay
payment integration**, candidate dashboard, downloadable PDF receipts, and an
admin dashboard with search/filter/pagination.

## Tech Stack

- **Flask 3** + Flask-SQLAlchemy + Flask-Migrate
- **Flask-Login** for authentication, **Flask-WTF** for CSRF + form validation
- **Razorpay Python SDK** with HMAC signature verification
- **ReportLab** for server-side PDF receipt generation
- **Gunicorn** for production WSGI
- SQLite for local dev, **PostgreSQL** for production
- Hand-crafted CSS — Government of Bihar tricolor theme (no JS framework)

## Features

- 🎨 **Official-style UI** — navy / saffron / India-green palette, tricolor
  strip, scrolling announcements ticker, hero, vacancy cards
- 👤 **Candidate auth** — register / login / logout with bcrypt-hashed passwords
- 📝 **Online application** — personal details, education, post selection,
  photo / signature / certificate uploads (validated, size-limited)
- 💳 **Razorpay payment** — order creation → checkout modal → server-side
  signature verification → status update
- 🧾 **PDF receipt** — generated on demand after successful payment
- 📊 **Admin dashboard** — search, status filter, pagination
- 🔒 **Security** — CSRF on every form, server-side validation, file-type +
  10 MB upload limit, secure cookies in production, signed-payment verification

## Quick Start (local)

```bash
git clone <your-repo>
cd patna-metro-flask
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # then edit values
flask --app wsgi.py init-db
flask --app wsgi.py create-admin
flask --app wsgi.py run --debug
```

Open http://127.0.0.1:5000

**Default admin** (set via env): `admin@pmrcl.local` / `ChangeMe@2026`
→ change `ADMIN_PASSWORD` in `.env` before running `create-admin`.

## Razorpay

Test keys are pre-wired in `.env.example`:

```
RAZORPAY_KEY_ID=rzp_test_Sd51WQkDjA9pRY
RAZORPAY_KEY_SECRET=7adnowh2vhFq9z7W0SDwMz88
```

⚠ **Rotate these keys before going to production** — they were shared in chat.
Use Razorpay test cards (e.g. `4111 1111 1111 1111`, any future expiry, any CVV).

The payment flow:
1. User submits application → `Application` row saved with status `Pending`.
2. `/checkout/<id>` creates a Razorpay **Order** via the SDK.
3. Browser opens Razorpay Checkout (Card / UPI / Netbanking).
4. On success, Razorpay returns `order_id`, `payment_id`, `signature` →
   posted to `/payment/verify`, which calls
   `client.utility.verify_payment_signature` (HMAC-SHA256) before marking the
   application `Completed`.
5. PDF receipt becomes downloadable.

## Deployment

### Render / Railway / Heroku-style

Set env vars from `.env.example`. The included `Procfile` runs:

```
web: gunicorn -w 4 -k gthread --threads 4 -b 0.0.0.0:$PORT wsgi:app
```

`runtime.txt` pins **Python 3.11.9**. The app auto-fixes `postgres://` →
`postgresql://` URI schemes for SQLAlchemy 2.

### Docker

```bash
docker build -t patna-metro .
docker run -p 8000:8000 --env-file .env patna-metro
```

(See `Dockerfile`.)

### First deploy checklist

1. Set a strong `SECRET_KEY` (e.g. `python -c "import secrets; print(secrets.token_hex(32))"`).
2. Set `DATABASE_URL` to a managed Postgres.
3. Set `FLASK_ENV=production` (enables secure cookies).
4. Set fresh `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET`.
5. Run `flask --app wsgi.py init-db && flask --app wsgi.py create-admin`.

## Project Layout

```
patna-metro-flask/
├── app.py              # App factory, routes, CLI
├── wsgi.py             # Gunicorn entry point
├── config.py           # Config classes
├── extensions.py       # db, login_manager, csrf
├── models.py           # User, Application
├── forms.py            # WTForms with server-side validation
├── receipts.py         # ReportLab PDF generation
├── requirements.txt
├── runtime.txt
├── Procfile
├── Dockerfile
├── .env.example
├── templates/          # Jinja2 templates
└── static/
    ├── css/style.css
    ├── js/checkout.js
    └── uploads/
```

## Bug fixes vs. previous iteration

- ✅ Replaced deprecated `<marquee>` with CSS keyframe ticker
- ✅ Added CSRF protection on all forms (Flask-WTF)
- ✅ Enforced 8-char minimum password length + bcrypt hash
- ✅ Strict file-extension whitelist + 10 MB total request limit
- ✅ Razorpay payment now verified server-side via HMAC signature
- ✅ Admin dashboard: search + status filter + pagination
- ✅ Postgres URI normalisation for cloud platforms
- ✅ Error pages for 403/404/413/500
- ✅ `Pending` / `Completed` / `Failed` status flow

## License

Educational use only. Do not deploy as a real recruitment portal.

---

## What's New (v8) — Receipt Verification + Email

This version adds an end-to-end **payment receipt verification + email** flow on top
of the existing portal — *no other functionality is removed or moved to a new site*.

### Flow

1. Candidate fills the application form and is taken to the checkout page.
2. They pay via the Razorpay link (or any UPI / card method).
3. On the same checkout page, they upload the **payment receipt** (screenshot
   or PDF), enter the **transaction reference ID**, and the **amount paid**.
4. The server runs OCR (`pytesseract`) on the uploaded receipt:
   - If the receipt amount is **less than `APPLICATION_FEE` (default ₹250)**,
     the form is **rejected** and the application is **NOT submitted**.
   - If the amount is `>= APPLICATION_FEE`, the application is marked
     **Submitted + Payment Verified**.
5. A professional **HTML email** with the same details is sent to the
   candidate's email, with the **PDF receipt attached**. The PDF includes
   the candidate photo, signature, full personal/education details and
   payment metadata.

### Setup

1. Install dependencies: `pip install -r requirements.txt`
2. Install **Tesseract OCR** (system binary):
   - Ubuntu/Debian: `sudo apt-get install tesseract-ocr poppler-utils`
   - macOS (brew): `brew install tesseract poppler`
   - Windows: download installer from the Tesseract project; add it to PATH.
3. Configure SMTP in `.env` (see `.env.example`). For Gmail, create an
   *App Password* and use that as `MAIL_PASSWORD`.
4. (Optional) Set `SKIP_RECEIPT_OCR=true` if you cannot install tesseract —
   in that case the system trusts the candidate-declared amount only.

---

## PayVerify integration (added)

The checkout flow now enforces three additional rules without changing any existing behavior:

1. **Generated Payment Reference** — when the candidate first opens the checkout page, a unique `PAY-XXXXXXXXXXXX` reference is generated and stored on the application. The candidate must type this **exact** reference back during verification.
2. **Mandatory screenshot** — the receipt screenshot/PDF upload is required. Without it the application is **not** submitted and the user is redirected back to the payment page.
3. **Insufficient amount → redirect** — if the entered (or OCR-detected) amount is less than the application fee, the user sees “You did not pay the sufficient amount” and is sent back to the payment page. The receipt page is only reachable after a fully verified payment (`payment_verified=True`), exactly as before.

The checkout page is also fully responsive on mobile, tablet, and desktop.

All other features (registration, login, application form, OCR receipt verification, email confirmation, PDF receipt download, admin) are unchanged.
