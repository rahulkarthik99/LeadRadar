# LeadRadar — Reddit Lead Finder SaaS

Find clients on Reddit automatically. Universal — works for any profession.

## Stack
Flask + SQLite + Stripe. No frontend framework — pure HTML/CSS/JS.

## Quick Start

```bash
pip install -r requirements.txt
cp .env.example .env   # edit SECRET_KEY and ADMIN_PASSWORD
python app.py          # → http://localhost:5001
```

## Plans
| Plan | Price | Searches/day | Leads/search |
|---|---|---|---|
| Free | $0 | 3 | 10 |
| Pro | $29/mo | 30 | 50 |
| Agency | $79/mo | ∞ | 100 |

## Stripe Setup
1. Create Pro ($29) and Agency ($79) recurring products in Stripe
2. Copy Price IDs to .env
3. Webhook endpoint: POST /webhooks/stripe
4. Events: checkout.session.completed, customer.subscription.deleted, customer.subscription.updated

## Deploy (Railway/Render)
Push to GitHub, connect repo, set env vars — Procfile handles the rest.

## VPS Deploy
```bash
gunicorn wsgi:app --workers 4 --bind 0.0.0.0:5001 --timeout 120
```
Point Nginx to port 5001, add SSL with certbot.

## Admin Panel
Visit /admin — password set via ADMIN_PASSWORD env var. Change before going live.

## Security Checklist
- Strong SECRET_KEY (32+ chars)
- Strong ADMIN_PASSWORD
- HTTPS / SSL on production
- Live Stripe keys (not test)
- debug=False in production (wsgi.py handles this)
