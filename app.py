"""
LeadRadar SaaS — Reddit Lead Finder
Full multi-user SaaS with auth, plans, usage limits, Stripe billing
"""

from flask import Flask, render_template, request, jsonify, redirect, url_for, session, flash
from functools import wraps
from datetime import datetime, timezone, timedelta
from werkzeug.security import generate_password_hash, check_password_hash
import sqlite3, json, os, re, requests, secrets, uuid

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(32))

STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
STRIPE_PRO_PRICE_ID = os.environ.get("STRIPE_PRO_PRICE_ID", "price_xxx")
STRIPE_AGENCY_PRICE_ID = os.environ.get("STRIPE_AGENCY_PRICE_ID", "price_yyy")
APP_URL = os.environ.get("APP_URL", "http://localhost:5001")

DB_PATH = "leadradar.db"

# ─────────────────────────────────────────
# PLANS CONFIG
# ─────────────────────────────────────────

PLANS = {
    "free": {
        "name": "Free",
        "price": 0,
        "searches_per_day": 3,
        "leads_per_search": 10,
        "saved_leads_limit": 20,
        "outreach_per_day": 5,
        "ai_outreach": False,
        "export": False,
        "badge": None,
    },
    "pro": {
        "name": "Pro",
        "price": 29,
        "searches_per_day": 30,
        "leads_per_search": 50,
        "saved_leads_limit": 500,
        "outreach_per_day": 100,
        "ai_outreach": True,
        "export": True,
        "badge": "⚡",
    },
    "agency": {
        "name": "Agency",
        "price": 79,
        "searches_per_day": 999,
        "leads_per_search": 100,
        "saved_leads_limit": 9999,
        "outreach_per_day": 999,
        "ai_outreach": True,
        "export": True,
        "badge": "🚀",
    }
}

# ─────────────────────────────────────────
# DATABASE
# ─────────────────────────────────────────

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()

    c.execute("""CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        email TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        plan TEXT DEFAULT 'free',
        stripe_customer_id TEXT,
        stripe_subscription_id TEXT,
        subscription_status TEXT DEFAULT 'inactive',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        last_login TEXT
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS searches (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        profession TEXT NOT NULL,
        leads_found INTEGER DEFAULT 0,
        hot_leads INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS saved_leads (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        profession TEXT,
        title TEXT,
        url TEXT,
        subreddit TEXT,
        lead_score INTEGER,
        is_hot INTEGER DEFAULT 0,
        budget TEXT,
        author TEXT,
        age_hours REAL,
        text TEXT,
        status TEXT DEFAULT 'new',
        notes TEXT,
        outreach_sent INTEGER DEFAULT 0,
        saved_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS usage_log (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        action TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS password_resets (
        token TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        used INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS login_attempts (
        id TEXT PRIMARY KEY,
        ip TEXT NOT NULL,
        email TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")

    conn.commit()
    conn.close()

# ─────────────────────────────────────────
# AUTH HELPERS
# ─────────────────────────────────────────

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login', next=request.url))
        return f(*args, **kwargs)
    return decorated

def get_current_user():
    if 'user_id' not in session:
        return None
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE id=?", (session['user_id'],)).fetchone()
    conn.close()
    return dict(user) if user else None

def get_plan(user):
    plan_key = user.get('plan', 'free') if user else 'free'
    return PLANS.get(plan_key, PLANS['free'])

# ─────────────────────────────────────────
# USAGE TRACKING
# ─────────────────────────────────────────

def get_usage_today(user_id, action):
    conn = get_db()
    today = datetime.now().strftime('%Y-%m-%d')
    count = conn.execute(
        "SELECT COUNT(*) as c FROM usage_log WHERE user_id=? AND action=? AND created_at LIKE ?",
        (user_id, action, f"{today}%")
    ).fetchone()['c']
    conn.close()
    return count

def log_usage(user_id, action):
    conn = get_db()
    conn.execute(
        "INSERT INTO usage_log (id, user_id, action) VALUES (?,?,?)",
        (str(uuid.uuid4()), user_id, action)
    )
    conn.commit()
    conn.close()

def check_limit(user_id, action, limit):
    used = get_usage_today(user_id, action)
    return used < limit, used, limit

def check_brute_force(ip, email=None):
    """Block IPs with too many failed login attempts"""
    conn = get_db()
    window = (datetime.now() - timedelta(minutes=15)).strftime('%Y-%m-%d %H:%M:%S')
    count = conn.execute(
        "SELECT COUNT(*) as c FROM login_attempts WHERE ip=? AND created_at > ?",
        (ip, window)
    ).fetchone()['c']
    conn.close()
    return count >= 10  # block after 10 attempts in 15 min

def log_login_attempt(ip, email=None):
    conn = get_db()
    conn.execute("INSERT INTO login_attempts (id, ip, email) VALUES (?,?,?)",
        (str(uuid.uuid4()), ip, email))
    conn.commit()
    conn.close()

# ─────────────────────────────────────────
# REDDIT SCRAPER (universal)
# ─────────────────────────────────────────

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

HIRING_INTENT = [
    "looking for", "need a", "need an", "need someone", "hire", "hiring",
    "required", "seeking", "want to hire", "looking to hire", "join our team",
    "we are looking", "we need", "open role", "job opening", "help wanted",
    "contractor needed", "freelancer needed", "paid position", "work with us",
    "anyone available", "recommend a", "recommendations for", "suggest a",
    "looking to pay", "willing to pay", "budget for", "paying for",
    "in need of", "searching for", "who can", "who does", "would like to hire",
]

OFFERING_SIGNALS = [
    "i am a ", "i'm a ", "i offer", "my services", "hire me",
    "i can do", "available for work", "offering my", "check out my work",
    "[for hire]", "(for hire)", "i am available", "i'm available",
    "dm me for", "message me for work", "i specialize in",
]

NOISE_WORDS = [
    "girlfriend", "boyfriend", "dating", "romantic", "crush", "breakup",
    "marriage", "wedding", "relationship advice", "rant",
    "am i the only one", "does anyone else", "unpopular opinion",
    "eli5", "change my view", "therapy", "depression", "anxiety", "suicide",
    "homework", "assignment", "exam", "gpa", "bitcoin", "crypto", "nft",
    "weekly thread", "mod post", "megathread", "pinned",
]

MONEY_SIGNALS = [
    '$', 'usd', 'eur', 'gbp', 'inr', 'budget', 'rate', 'pay', 'paid',
    'compensation', 'salary', 'hourly', 'per hour', 'per project',
    'fixed price', 'negotiable', 'willing to pay', 'urgent', 'asap',
    'immediately', 'rush job', 'deadline', 'quick turnaround',
]

UNIVERSAL_SUBREDDITS = [
    "forhire", "freelance_forhire", "slavelabour", "jobbit", "jobopenings",
    "freelance", "forhire_creative", "hireawriter", "designjobs",
    "techjobs", "remotework", "hiring", "smallbusiness", "entrepreneur",
    "needafreelancer", "hireafreelancer",
]

NICHE_EXTRAS = {
    "developer": ["webdev", "remotejs", "reactjobs", "nodejobs", "pythonjobs"],
    "designer": ["graphic_design", "logodesign", "UI_Design", "web_design"],
    "writer": ["freelanceWriters", "copywriting", "hireawriter"],
    "video editor": ["videoediting", "editors", "VideoEditingRequests", "NewTubers"],
    "marketer": ["marketing", "SEO", "PPC", "socialmedia"],
    "photographer": ["photography", "weddingphotography"],
    "virtual assistant": ["VirtualAssistant", "vajobs"],
    "accountant": ["accounting", "smallbusiness"],
}

def build_urls(profession):
    q = profession.strip().replace(' ', '+')
    urls = [
        f"https://www.reddit.com/search.json?q={q}&sort=new&limit=100&t=week",
        f"https://www.reddit.com/r/forhire/search.json?q={q}&sort=new&restrict_sr=1&limit=50",
        f"https://www.reddit.com/r/freelance_forhire/search.json?q={q}&sort=new&restrict_sr=1&limit=50",
        f"https://www.reddit.com/r/slavelabour/search.json?q={q}&sort=new&restrict_sr=1&limit=50",
        f"https://www.reddit.com/r/hiring/search.json?q={q}&sort=new&restrict_sr=1&limit=50",
    ]
    for key, subs in NICHE_EXTRAS.items():
        if key in profession.lower():
            for sub in subs[:2]:
                urls.append(f"https://www.reddit.com/r/{sub}/search.json?q={q}&sort=new&restrict_sr=1&limit=30")
            break
    return urls

def extract_budget(text):
    for pat in [r'\$[\d,]+(?:k)?', r'[\d,]+\s*(?:usd|eur|gbp|inr)', r'budget[:\s]+[\$\d,]+']:
        m = re.search(pat, text, re.IGNORECASE)
        if m: return m.group()
    return None

def validate_post(post, profession):
    title = post.get('title', '')
    body = post.get('selftext', '') or ''
    combined = (title + ' ' + body).lower()

    if any(s in combined for s in OFFERING_SIGNALS): return False, "offering"
    if any(n in combined for n in NOISE_WORDS): return False, "noise"
    if not any(i in combined for i in HIRING_INTENT): return False, "no_intent"

    words = [w for w in profession.lower().split() if len(w) > 2]
    if not any(w in combined for w in words): return False, "not_relevant"

    return True, "valid"

def score_post(post, profession):
    title = post.get('title', '')
    body = post.get('selftext', '') or ''
    combined = (title + ' ' + body).lower()
    age_hours = post.get('_age_hours', 999)
    subreddit = post.get('subreddit', '').lower()

    score = 5
    if any(i in combined for i in ["looking for", "need a", "hiring", "seeking"]): score += 2
    if any(m in combined for m in MONEY_SIGNALS): score += 2
    if age_hours < 6: score += 2
    elif age_hours < 24: score += 1
    if post.get('num_comments', 0) > 3: score += 1
    if subreddit in UNIVERSAL_SUBREDDITS: score += 1
    if profession.lower() in combined: score += 1
    return min(10, score)

def fetch_leads(profession, limit=50):
    urls = build_urls(profession)
    posts, seen = [], set()
    stats = dict(total=0, offering=0, noise=0, no_intent=0, not_relevant=0, hot=0)

    for url in urls:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            if resp.status_code != 200: continue
            children = resp.json().get('data', {}).get('children', [])

            for child in children:
                p = child['data']
                pid = p.get('id')
                if pid in seen: continue
                seen.add(pid)
                stats['total'] += 1

                created = p.get('created_utc', 0)
                age_hours = round((datetime.now(timezone.utc) - datetime.fromtimestamp(created, timezone.utc)).total_seconds() / 3600, 1) if created else 999
                p['_age_hours'] = age_hours

                valid, reason = validate_post(p, profession)
                if not valid:
                    stats[reason if reason in stats else 'not_relevant'] += 1
                    continue

                title = p.get('title', '')
                body = p.get('selftext', '') or ''
                combined = title + ' ' + body
                hot = any(m in combined.lower() for m in MONEY_SIGNALS)
                if hot: stats['hot'] += 1

                posts.append({
                    'id': pid,
                    'title': title,
                    'text': body[:400] + '...' if len(body) > 400 else body,
                    'url': 'https://reddit.com' + p.get('permalink', ''),
                    'subreddit': p.get('subreddit', ''),
                    'reddit_score': p.get('score', 0),
                    'comments': p.get('num_comments', 0),
                    'age_hours': age_hours,
                    'created': datetime.fromtimestamp(created).strftime('%b %d, %Y %H:%M') if created else 'Unknown',
                    'lead_score': score_post(p, profession),
                    'is_hot': hot,
                    'budget': extract_budget(combined),
                    'author': p.get('author', '[deleted]')
                })

                if len(posts) >= limit * 2: break
        except Exception as e:
            print(f"Error: {e}")

    unique = list({p['id']: p for p in posts}.values())
    unique.sort(key=lambda x: (x['lead_score'], -x['age_hours']), reverse=True)
    return unique[:limit], stats

def generate_outreach(lead, profession, name="", portfolio="", style="professional"):
    budget = lead.get('budget', '')
    hot = lead.get('is_hot', False)
    sub = lead.get('subreddit', '')
    budget_line = f"\n\nI noticed you mentioned {budget} — I can work within that." if budget else ""
    urgency_line = "\n\nI'm available to start immediately." if hot else ""
    portfolio_line = f"\n\nPortfolio: {portfolio}" if portfolio else ""
    sign = f"\n\nBest,\n{name}" if name else "\n\nBest,"

    if style == "casual":
        return f"Hey! Saw your post in r/{sub} — I might be exactly what you're looking for.\n\nI'm a {profession} and I've worked on similar projects.{budget_line}{urgency_line}\n\nHappy to send samples or jump on a quick call!{portfolio_line}{sign}"
    elif style == "value_first":
        return f"Hi! Your post caught my attention — I specialize in {profession} and this aligns with my work.\n\nWhat I'd bring:\n• Relevant hands-on experience\n• Fast turnaround\n• Clear communication{budget_line}{urgency_line}\n\nOpen to a quick chat?{portfolio_line}{sign}"
    else:
        return f"Hello,\n\nI came across your post looking for a {profession} and wanted to reach out. I have experience with exactly this kind of project and am confident I can deliver.\n\nI'd love to learn more about the scope and timeline.{budget_line}{urgency_line}{portfolio_line}{sign}"

# ─────────────────────────────────────────
# ROUTES — PUBLIC
# ─────────────────────────────────────────

@app.route("/")
def landing():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return render_template("landing.html", plans=PLANS)

@app.route("/register", methods=["GET", "POST"])
def register():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not name or not email or not password:
            return render_template("register.html", error="All fields required")
        if len(password) < 8:
            return render_template("register.html", error="Password must be at least 8 characters", name=name, email=email)

        conn = get_db()
        existing = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if existing:
            conn.close()
            return render_template("register.html", error="Email already registered", name=name, email=email)

        user_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO users (id, email, name, password_hash) VALUES (?,?,?,?)",
            (user_id, email, name, generate_password_hash(password))
        )
        conn.commit()
        conn.close()

        session['user_id'] = user_id
        session['user_name'] = name
        return redirect(url_for('dashboard'))

    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    if request.method == "POST":
        ip = request.remote_addr or '0.0.0.0'
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if check_brute_force(ip, email):
            return render_template("login.html", error="Too many failed attempts. Please wait 15 minutes.", email=email)

        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        conn.close()

        if not user or not check_password_hash(user['password_hash'], password):
            log_login_attempt(ip, email)
            return render_template("login.html", error="Invalid email or password", email=email)

        conn = get_db()
        conn.execute("UPDATE users SET last_login=CURRENT_TIMESTAMP WHERE id=?", (user['id'],))
        conn.commit()
        conn.close()

        session['user_id'] = user['id']
        session['user_name'] = user['name']
        return redirect(request.args.get('next') or url_for('dashboard'))

    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for('landing'))

# ─────────────────────────────────────────
# ROUTES — APP
# ─────────────────────────────────────────

@app.route("/dashboard")
@login_required
def dashboard():
    user = get_current_user()
    plan = get_plan(user)

    conn = get_db()
    recent_searches = conn.execute(
        "SELECT * FROM searches WHERE user_id=? ORDER BY created_at DESC LIMIT 10",
        (user['id'],)
    ).fetchall()
    saved_count = conn.execute(
        "SELECT COUNT(*) as c FROM saved_leads WHERE user_id=?", (user['id'],)
    ).fetchone()['c']
    searches_today = get_usage_today(user['id'], 'search')
    outreach_today = get_usage_today(user['id'], 'outreach')
    conn.close()

    now_hour = datetime.now().hour
    return render_template("dashboard.html", now_hour=now_hour,
        user=user, plan=plan, plans=PLANS,
        recent_searches=[dict(r) for r in recent_searches],
        saved_count=saved_count,
        searches_today=searches_today,
        outreach_today=outreach_today
    )

@app.route("/search")
@login_required
def search_page():
    user = get_current_user()
    plan = get_plan(user)
    searches_today = get_usage_today(user['id'], 'search')
    return render_template("search.html", user=user, plan=plan, plans=PLANS, searches_today=searches_today)

@app.route("/saved")
@login_required
def saved_page():
    user = get_current_user()
    plan = get_plan(user)
    conn = get_db()
    leads = conn.execute(
        "SELECT * FROM saved_leads WHERE user_id=? ORDER BY saved_at DESC",
        (user['id'],)
    ).fetchall()
    conn.close()
    return render_template("saved.html", user=user, plan=plan, leads=[dict(l) for l in leads])

@app.route("/settings")
@login_required
def settings():
    user = get_current_user()
    plan = get_plan(user)
    return render_template("settings.html", user=user, plan=plan, plans=PLANS)

@app.route("/pricing")
def pricing():
    user = get_current_user()
    return render_template("pricing.html", plans=PLANS, user=user)

# ─────────────────────────────────────────
# API ROUTES
# ─────────────────────────────────────────

@app.route("/api/search", methods=["POST"])
@login_required
def api_search():
    user = get_current_user()
    plan = get_plan(user)
    data = request.get_json()
    profession = (data.get('profession') or '').strip()

    if not profession:
        return jsonify({"success": False, "error": "Enter a profession to search for"})

    # Check daily search limit
    allowed, used, limit = check_limit(user['id'], 'search', plan['searches_per_day'])
    if not allowed:
        return jsonify({
            "success": False,
            "limit_reached": True,
            "error": f"Daily search limit reached ({limit}/day on {plan['name']} plan). Upgrade for more searches.",
            "upgrade_url": url_for('pricing')
        })

    per_search_limit = plan['leads_per_search']
    leads, stats = fetch_leads(profession, limit=per_search_limit)

    # Log usage + save search record
    log_usage(user['id'], 'search')
    conn = get_db()
    conn.execute(
        "INSERT INTO searches (id, user_id, profession, leads_found, hot_leads) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), user['id'], profession, len(leads), stats.get('hot', 0))
    )
    conn.commit()
    conn.close()

    return jsonify({
        "success": True,
        "leads": leads,
        "stats": stats,
        "count": len(leads),
        "usage": {"used": used + 1, "limit": limit}
    })

@app.route("/api/outreach", methods=["POST"])
@login_required
def api_outreach():
    user = get_current_user()
    plan = get_plan(user)

    allowed, used, limit = check_limit(user['id'], 'outreach', plan['outreach_per_day'])
    if not allowed:
        return jsonify({
            "success": False,
            "limit_reached": True,
            "error": f"Daily outreach limit reached ({limit}/day on {plan['name']} plan).",
            "upgrade_url": url_for('pricing')
        })

    data = request.get_json()
    lead = data.get('lead', {})
    msg = generate_outreach(
        lead,
        data.get('profession', 'freelancer'),
        data.get('name', ''),
        data.get('portfolio', ''),
        data.get('style', 'professional')
    )

    log_usage(user['id'], 'outreach')
    return jsonify({"success": True, "message": msg})

@app.route("/api/save_lead", methods=["POST"])
@login_required
def api_save_lead():
    user = get_current_user()
    plan = get_plan(user)
    data = request.get_json()
    lead = data.get('lead', {})

    conn = get_db()
    count = conn.execute("SELECT COUNT(*) as c FROM saved_leads WHERE user_id=?", (user['id'],)).fetchone()['c']
    if count >= plan['saved_leads_limit']:
        conn.close()
        return jsonify({"success": False, "error": f"Saved lead limit ({plan['saved_leads_limit']}) reached for your plan."})

    existing = conn.execute("SELECT id FROM saved_leads WHERE user_id=? AND url=?", (user['id'], lead.get('url'))).fetchone()
    if existing:
        conn.close()
        return jsonify({"success": False, "error": "Already saved"})

    conn.execute("""INSERT INTO saved_leads
        (id, user_id, profession, title, url, subreddit, lead_score, is_hot, budget, author, age_hours, text)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (str(uuid.uuid4()), user['id'], data.get('profession', ''),
         lead.get('title',''), lead.get('url',''), lead.get('subreddit',''),
         lead.get('lead_score',0), 1 if lead.get('is_hot') else 0,
         lead.get('budget',''), lead.get('author',''), lead.get('age_hours',0),
         lead.get('text',''))
    )
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/saved_leads")
@login_required
def api_saved_leads():
    user = get_current_user()
    conn = get_db()
    leads = conn.execute(
        "SELECT * FROM saved_leads WHERE user_id=? ORDER BY saved_at DESC",
        (user['id'],)
    ).fetchall()
    conn.close()
    return jsonify({"success": True, "leads": [dict(l) for l in leads]})

@app.route("/api/saved_leads/<lead_id>", methods=["DELETE"])
@login_required
def api_delete_lead(lead_id):
    user = get_current_user()
    conn = get_db()
    conn.execute("DELETE FROM saved_leads WHERE id=? AND user_id=?", (lead_id, user['id']))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/saved_leads/<lead_id>/status", methods=["PATCH"])
@login_required
def api_update_lead_status(lead_id):
    user = get_current_user()
    data = request.get_json()
    status = data.get('status', 'new')
    conn = get_db()
    conn.execute("UPDATE saved_leads SET status=? WHERE id=? AND user_id=?", (status, lead_id, user['id']))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/export_leads")
@login_required
def api_export_leads():
    user = get_current_user()
    plan = get_plan(user)
    if not plan['export']:
        flash("CSV export is a Pro/Agency feature. Please upgrade.", "error")
        return redirect(url_for('pricing'))

    conn = get_db()
    leads = conn.execute(
        "SELECT * FROM saved_leads WHERE user_id=? ORDER BY saved_at DESC", (user['id'],)
    ).fetchall()
    conn.close()

    import csv, io
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Title', 'URL', 'Subreddit', 'Score', 'Hot', 'Budget', 'Author', 'Status', 'Saved At'])
    for l in leads:
        writer.writerow([l['title'], l['url'], l['subreddit'], l['lead_score'],
                         'Yes' if l['is_hot'] else 'No', l['budget'] or '', l['author'], l['status'], l['saved_at']])

    from flask import Response
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={"Content-Disposition": "attachment; filename=leadradar_export.csv"}
    )

@app.route("/api/update_profile", methods=["POST"])
@login_required
def api_update_profile():
    user = get_current_user()
    data = request.get_json()
    name = data.get('name', '').strip()
    if not name:
        return jsonify({"success": False, "error": "Name required"})
    conn = get_db()
    conn.execute("UPDATE users SET name=? WHERE id=?", (name, user['id']))
    conn.commit()
    conn.close()
    session['user_name'] = name
    return jsonify({"success": True})

# ─────────────────────────────────────────
# STRIPE BILLING
# ─────────────────────────────────────────

@app.route("/billing/checkout/<plan_key>")
@login_required
def billing_checkout(plan_key):
    if plan_key not in ('pro', 'agency'):
        return redirect(url_for('pricing'))

    user = get_current_user()
    price_id = STRIPE_PRO_PRICE_ID if plan_key == 'pro' else STRIPE_AGENCY_PRICE_ID

    if not STRIPE_SECRET_KEY:
        flash("Stripe is not configured. Set STRIPE_SECRET_KEY in your .env file.", "error")
        return redirect(url_for('pricing'))

    try:
        import stripe
        stripe.api_key = STRIPE_SECRET_KEY

        customer_id = user.get('stripe_customer_id')
        if not customer_id:
            customer = stripe.Customer.create(email=user['email'], name=user['name'])
            customer_id = customer.id
            conn = get_db()
            conn.execute("UPDATE users SET stripe_customer_id=? WHERE id=?", (customer_id, user['id']))
            conn.commit()
            conn.close()

        checkout = stripe.checkout.Session.create(
            customer=customer_id,
            payment_method_types=['card'],
            line_items=[{'price': price_id, 'quantity': 1}],
            mode='subscription',
            success_url=f"{APP_URL}/billing/success?session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{APP_URL}/pricing",
            metadata={"user_id": user['id'], "plan": plan_key}
        )
        return redirect(checkout.url)
    except Exception as e:
        flash(f"Billing error: {str(e)}", "error")
        return redirect(url_for('pricing'))

@app.route("/billing/success")
@login_required
def billing_success():
    flash("🎉 Subscription activated! Welcome to the upgraded plan.", "success")
    return redirect(url_for('dashboard'))

@app.route("/billing/portal")
@login_required
def billing_portal():
    user = get_current_user()
    if not user.get('stripe_customer_id') or not STRIPE_SECRET_KEY:
        flash("No active subscription found.", "error")
        return redirect(url_for('settings'))
    try:
        import stripe
        stripe.api_key = STRIPE_SECRET_KEY
        portal = stripe.billing_portal.Session.create(
            customer=user['stripe_customer_id'],
            return_url=f"{APP_URL}/settings"
        )
        return redirect(portal.url)
    except Exception as e:
        flash(f"Portal error: {str(e)}", "error")
        return redirect(url_for('settings'))

@app.route("/webhooks/stripe", methods=["POST"])
def stripe_webhook():
    if not STRIPE_SECRET_KEY:
        return '', 400
    try:
        import stripe
        stripe.api_key = STRIPE_SECRET_KEY
        payload = request.get_data()
        sig = request.headers.get('Stripe-Signature')
        event = stripe.Webhook.construct_event(payload, sig, STRIPE_WEBHOOK_SECRET)

        if event['type'] == 'checkout.session.completed':
            meta = event['data']['object'].get('metadata', {})
            user_id = meta.get('user_id')
            plan = meta.get('plan', 'pro')
            sub_id = event['data']['object'].get('subscription')
            if user_id:
                conn = get_db()
                conn.execute(
                    "UPDATE users SET plan=?, stripe_subscription_id=?, subscription_status='active' WHERE id=?",
                    (plan, sub_id, user_id)
                )
                conn.commit()
                conn.close()

        elif event['type'] in ('customer.subscription.deleted', 'customer.subscription.paused'):
            sub = event['data']['object']
            conn = get_db()
            conn.execute(
                "UPDATE users SET plan='free', subscription_status='inactive' WHERE stripe_subscription_id=?",
                (sub['id'],)
            )
            conn.commit()
            conn.close()

        elif event['type'] == 'customer.subscription.updated':
            sub = event['data']['object']
            status = sub.get('status', 'inactive')
            conn = get_db()
            conn.execute(
                "UPDATE users SET subscription_status=? WHERE stripe_subscription_id=?",
                (status, sub['id'])
            )
            conn.commit()
            conn.close()

    except Exception as e:
        print(f"Webhook error: {e}")
        return '', 400

    return '', 200

@app.route("/api/change_password", methods=["POST"])
@login_required
def api_change_password():
    user = get_current_user()
    data = request.get_json()
    current = data.get('current_password', '')
    new_pw = data.get('new_password', '')

    if not check_password_hash(user['password_hash'], current):
        return jsonify({"success": False, "error": "Current password is incorrect"})
    if len(new_pw) < 8:
        return jsonify({"success": False, "error": "New password must be at least 8 characters"})

    conn = get_db()
    conn.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new_pw), user['id']))
    conn.commit()
    conn.close()
    return jsonify({"success": True})

@app.route("/api/delete_account", methods=["POST"])
@login_required
def api_delete_account():
    user = get_current_user()
    data = request.get_json()
    password = data.get('password', '')

    if not check_password_hash(user['password_hash'], password):
        return jsonify({"success": False, "error": "Incorrect password"})

    conn = get_db()
    uid = user['id']
    conn.execute("DELETE FROM saved_leads WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM searches WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM usage_log WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM password_resets WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM users WHERE id=?", (uid,))
    conn.commit()
    conn.close()
    session.clear()
    return jsonify({"success": True})

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        conn = get_db()
        user = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        if user:
            token = secrets.token_urlsafe(32)
            expires = (datetime.now() + timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')
            conn.execute("INSERT INTO password_resets (token, user_id, expires_at) VALUES (?,?,?)",
                (token, user['id'], expires))
            conn.commit()
            reset_url = f"{APP_URL}/reset-password/{token}"
            print(f"\n[PASSWORD RESET] URL for {email}: {reset_url}\n")
        conn.close()
        return render_template("forgot_password.html", sent=True, email=email)
    return render_template("forgot_password.html")

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    conn = get_db()
    reset = conn.execute(
        "SELECT * FROM password_resets WHERE token=? AND used=0 AND expires_at > ?",
        (token, datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    ).fetchone()

    if not reset:
        conn.close()
        return render_template("reset_password.html", error="This link is invalid or has expired.")

    if request.method == "POST":
        new_pw = request.form.get("password", "")
        if len(new_pw) < 8:
            conn.close()
            return render_template("reset_password.html", token=token, error="Password must be at least 8 characters")
        conn.execute("UPDATE users SET password_hash=? WHERE id=?",
            (generate_password_hash(new_pw), reset['user_id']))
        conn.execute("UPDATE password_resets SET used=1 WHERE token=?", (token,))
        conn.commit()
        conn.close()
        return render_template("reset_password.html", success=True)

    conn.close()
    return render_template("reset_password.html", token=token)

# ─────────────────────────────────────────
# ADMIN (simple, password-protected)
# ─────────────────────────────────────────

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "changeme123")

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('is_admin'):
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return decorated

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if request.form.get("password") == ADMIN_PASSWORD:
            session['is_admin'] = True
            return redirect(url_for('admin_dashboard'))
        return render_template("admin_login.html", error="Wrong password")
    return render_template("admin_login.html")

@app.route("/admin")
@admin_required
def admin_dashboard():
    conn = get_db()
    users = conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
    total_searches = conn.execute("SELECT COUNT(*) as c FROM searches").fetchone()['c']
    total_saved = conn.execute("SELECT COUNT(*) as c FROM saved_leads").fetchone()['c']
    plan_counts = conn.execute("SELECT plan, COUNT(*) as c FROM users GROUP BY plan").fetchall()
    recent = conn.execute("SELECT u.email, u.name, u.plan, s.profession, s.created_at FROM searches s JOIN users u ON s.user_id=u.id ORDER BY s.created_at DESC LIMIT 20").fetchall()
    conn.close()
    return render_template("admin.html",
        users=[dict(u) for u in users],
        total_searches=total_searches,
        total_saved=total_saved,
        plan_counts={r['plan']: r['c'] for r in plan_counts},
        recent=[dict(r) for r in recent]
    )

@app.route("/admin/logout")
def admin_logout():
    session.pop('is_admin', None)
    return redirect(url_for('admin_login'))

# ─────────────────────────────────────────
# STATIC PAGES
# ─────────────────────────────────────────

@app.route("/terms")
def terms():
    return render_template("terms.html")

@app.route("/privacy")
def privacy():
    return render_template("privacy.html")

@app.route("/robots.txt")
def robots():
    from flask import Response
    return Response("User-agent: *\nAllow: /\nDisallow: /admin/\nDisallow: /api/\nSitemap: {APP_URL}/sitemap.xml".format(APP_URL=APP_URL),
        mimetype="text/plain")

@app.route("/sitemap.xml")
def sitemap():
    from flask import Response
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{APP_URL}/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>
  <url><loc>{APP_URL}/pricing</loc><changefreq>monthly</changefreq><priority>0.8</priority></url>
  <url><loc>{APP_URL}/register</loc><changefreq>monthly</changefreq><priority>0.7</priority></url>
  <url><loc>{APP_URL}/terms</loc><changefreq>yearly</changefreq><priority>0.3</priority></url>
  <url><loc>{APP_URL}/privacy</loc><changefreq>yearly</changefreq><priority>0.3</priority></url>
</urlset>"""
    return Response(xml, mimetype="application/xml")

# ─────────────────────────────────────────
# ERROR HANDLERS
# ─────────────────────────────────────────

@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, message="Page not found"), 404

@app.errorhandler(500)
def server_error(e):
    return render_template("error.html", code=500, message="Something went wrong on our end. We're looking into it."), 500

@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, message="You don't have permission to access this page."), 403

# ─────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────

if __name__ == "__main__":
    init_db()
    print("\n🎯 LeadRadar SaaS")
    print("  http://localhost:5001")
    print("  DB:", DB_PATH)
    print()
    app.run(debug=True, port=5001)
