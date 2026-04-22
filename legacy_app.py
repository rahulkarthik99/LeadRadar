"""
🎯 Reddit Lead Finder - Universal Edition
Find leads for ANY profession, service, or niche on Reddit
"""

from flask import Flask, render_template, request, jsonify
import requests
from datetime import datetime, timezone
import json
import os
import sys
import re

app = Flask(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# ============================================
# UNIVERSAL INTENT SIGNALS
# ============================================

HIRING_INTENT = [
    "looking for", "need a", "need an", "need someone", "hire", "hiring",
    "required", "seeking", "want to hire", "looking to hire", "join our team",
    "we are looking", "we need", "open role", "job opening", "help wanted",
    "contractor needed", "freelancer needed", "paid position", "work with us",
    "immediately", "urgent hire", "anyone available", "recommend a",
    "recommendations for", "suggest a", "looking to pay", "willing to pay",
    "budget for", "paying for", "can someone", "would like to hire",
    "in need of", "on the hunt for", "searching for", "who can", "who does"
]

OFFERING_SIGNALS = [
    "i am a ", "i'm a ", "i offer", "my services", "hire me",
    "i do ", "i can do", "available for work", "offering my",
    "check out my work", "portfolio link", "i specialize in",
    "[for hire]", "(for hire)", "i am available",
    "i'm available", "dm me for", "message me for work"
]

NOISE_WORDS = [
    "girlfriend", "boyfriend", "dating", "romantic", "crush", "breakup",
    "wife", "husband", "marriage", "wedding", "relationship advice",
    "rant", "am i the only one", "does anyone else", "unpopular opinion",
    "eli5", "change my view", "cmv",
    "therapy", "depression", "anxiety", "suicide", "self harm",
    "homework", "assignment", "exam", "gpa",
    "bitcoin", "crypto", "ethereum", "nft", "stock tips",
    "movie review", "netflix", "celebrity gossip",
    "weekly thread", "mod post", "megathread", "pinned"
]

MONEY_SIGNALS = [
    '$', 'usd', 'eur', 'gbp', 'inr',
    'budget', 'rate', 'pay', 'paid', 'compensation', 'salary',
    'hourly', 'per hour', 'per project', 'fixed price', 'negotiable',
    'willing to pay', 'urgent', 'asap', 'immediately', 'rush job',
    'deadline', 'start tomorrow', 'need fast', 'quick turnaround'
]

UNIVERSAL_SUBREDDITS = [
    "forhire", "freelance_forhire", "slavelabour", "jobbit", "jobopenings",
    "freelance", "forhire_creative", "hireawriter", "designjobs",
    "techjobs", "sysadminjobs", "devopsjobs", "pythonjobs", "webdevjobs",
    "reactjobs", "nodejobs", "graphicdesignjobs", "writingjobs",
    "contentwritingjobs", "marketingjobs", "salesjobs", "vajobs",
    "needafreelancer", "hireafreelancer", "remotework", "hiring",
    "smallbusiness", "entrepreneur", "startups", "business"
]

NICHE_PRESETS = {
    "developer": {
        "subreddits": ["webdev", "learnprogramming", "cscareerquestions", "remotejs"]
    },
    "designer": {
        "subreddits": ["graphic_design", "logodesign", "UI_Design", "web_design"]
    },
    "writer": {
        "subreddits": ["freelanceWriters", "writing", "copywriting", "hireawriter"]
    },
    "video editor": {
        "subreddits": ["videoediting", "editors", "VideoEditingRequests", "NewTubers", "youtubers"]
    },
    "marketer": {
        "subreddits": ["marketing", "SEO", "PPC", "socialmedia", "content_marketing"]
    },
    "photographer": {
        "subreddits": ["photography", "PhotoEditing", "weddingphotography"]
    },
    "virtual assistant": {
        "subreddits": ["VirtualAssistant", "vajobs", "remotework"]
    },
    "accountant": {
        "subreddits": ["accounting", "smallbusiness", "entrepreneur"]
    },
    "lawyer": {
        "subreddits": ["legaladvice", "smallbusiness", "entrepreneur"]
    },
    "tutor": {
        "subreddits": ["tutoring", "learnmath", "languagelearning"]
    }
}

# ============================================
# LEAD VALIDATION
# ============================================

def is_offering_services(text):
    text_lower = text.lower()
    for signal in OFFERING_SIGNALS:
        if signal in text_lower:
            return True
    return False

def has_hiring_intent(text):
    text_lower = text.lower()
    for intent in HIRING_INTENT:
        if intent in text_lower:
            return True
    return False

def has_noise(text):
    text_lower = text.lower()
    for noise in NOISE_WORDS:
        if noise in text_lower:
            return True
    return False

def is_hot_lead(text):
    text_lower = text.lower()
    for signal in MONEY_SIGNALS:
        if signal in text_lower:
            return True
    return False

def extract_budget(text):
    patterns = [r'\$[\d,]+(?:k)?', r'[\d,]+\s*(?:usd|eur|gbp|inr)', r'budget[:\s]+[\$\d,]+']
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group()
    return None

def score_lead(post, profession):
    title = post.get('title', '')
    body = post.get('selftext', '') or ''
    combined = (title + ' ' + body).lower()
    subreddit = post.get('subreddit', '').lower()
    age_hours = post.get('_age_hours', 999)

    score = 5
    strong_intents = ["looking for", "need a", "hiring", "want to hire", "seeking"]
    if any(i in combined for i in strong_intents):
        score += 2
    if is_hot_lead(combined):
        score += 2
    if age_hours < 6:
        score += 2
    elif age_hours < 24:
        score += 1
    if post.get('num_comments', 0) > 3:
        score += 1
    if subreddit in UNIVERSAL_SUBREDDITS:
        score += 1
    if profession.lower() in combined:
        score += 1
    return min(10, score)

def validate_lead(post, profession):
    title = post.get('title', '')
    body = post.get('selftext', '') or ''
    combined = title + ' ' + body

    if is_offering_services(combined):
        return False, "offering_services"
    if has_noise(combined):
        return False, "noise"
    if not has_hiring_intent(combined):
        return False, "no_intent"

    profession_words = [w for w in profession.lower().split() if len(w) > 2]
    if not any(word in combined.lower() for word in profession_words):
        return False, "not_relevant"

    return True, "valid"

# ============================================
# FETCH LEADS
# ============================================

def build_search_urls(profession):
    q = profession.strip().replace(' ', '+')
    q_quoted = f'%22{q}%22'

    urls = [
        f"https://www.reddit.com/search.json?q={q}&sort=new&limit=100&t=week",
        f"https://www.reddit.com/search.json?q={q_quoted}&sort=new&limit=100&t=week",
        f"https://www.reddit.com/r/forhire/search.json?q={q}&sort=new&restrict_sr=1&limit=50",
        f"https://www.reddit.com/r/freelance_forhire/search.json?q={q}&sort=new&restrict_sr=1&limit=50",
        f"https://www.reddit.com/r/slavelabour/search.json?q={q}&sort=new&restrict_sr=1&limit=50",
        f"https://www.reddit.com/r/hiring/search.json?q={q}&sort=new&restrict_sr=1&limit=50",
    ]

    profession_lower = profession.lower().strip()
    for key, preset in NICHE_PRESETS.items():
        if key in profession_lower or profession_lower in key:
            for sub in preset.get("subreddits", [])[:3]:
                urls.append(f"https://www.reddit.com/r/{sub}/search.json?q={q}&sort=new&restrict_sr=1&limit=50")
            break

    return urls

def fetch_leads(profession, filters=None):
    if not profession or profession.isspace():
        return [], {}

    profession = profession.strip()
    filters = filters or {}
    urls = build_search_urls(profession)
    all_posts = []
    seen_ids = set()

    stats = {
        'urls_tried': len(urls),
        'total_scanned': 0,
        'offering_rejected': 0,
        'noise_rejected': 0,
        'no_intent_rejected': 0,
        'not_relevant_rejected': 0,
        'leads_found': 0,
        'hot_leads': 0
    }

    for url in urls:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            if resp.status_code != 200:
                continue

            data = resp.json()
            posts = data.get('data', {}).get('children', [])

            for post in posts:
                p = post['data']
                pid = p.get('id')
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                stats['total_scanned'] += 1

                created = p.get('created_utc', 0)
                age_hours = round((datetime.now(timezone.utc) - datetime.fromtimestamp(created, timezone.utc)).total_seconds() / 3600, 1) if created else 999
                p['_age_hours'] = age_hours

                if age_hours > filters.get('max_age_hours', 168):
                    continue

                valid, reason = validate_lead(p, profession)

                if not valid:
                    stats[f'{reason}_rejected' if f'{reason}_rejected' in stats else 'no_intent_rejected'] += 1
                    if reason == 'offering_services': stats['offering_rejected'] += 1
                    elif reason == 'noise': stats['noise_rejected'] += 1
                    elif reason == 'no_intent': stats['no_intent_rejected'] += 1
                    elif reason == 'not_relevant': stats['not_relevant_rejected'] += 1
                    continue

                title = p.get('title', '')
                body = p.get('selftext', '') or ''
                combined = title + ' ' + body

                hot = is_hot_lead(combined)
                budget = extract_budget(combined)
                lead_score = score_lead(p, profession)

                if hot:
                    stats['hot_leads'] += 1

                if lead_score < filters.get('min_score', 1):
                    continue

                stats['leads_found'] += 1

                all_posts.append({
                    'id': pid,
                    'title': title,
                    'text': body[:400] + '...' if len(body) > 400 else body,
                    'url': 'https://reddit.com' + p.get('permalink', ''),
                    'subreddit': p.get('subreddit', ''),
                    'reddit_score': p.get('score', 0),
                    'comments': p.get('num_comments', 0),
                    'age_hours': age_hours,
                    'created': datetime.fromtimestamp(created).strftime('%b %d, %Y %H:%M') if created else 'Unknown',
                    'lead_score': lead_score,
                    'is_hot': hot,
                    'budget': budget,
                    'author': p.get('author', '[deleted]')
                })

        except Exception as e:
            print(f"Error: {e}")
            continue

    unique = {l['id']: l for l in all_posts}
    leads = sorted(unique.values(), key=lambda x: (x['lead_score'], -x['age_hours']), reverse=True)
    return leads, stats

# ============================================
# OUTREACH GENERATOR
# ============================================

def generate_outreach(lead, profession, your_name="", your_portfolio="", style="professional"):
    budget = lead.get('budget', '')
    is_hot = lead.get('is_hot', False)
    subreddit = lead.get('subreddit', '')

    budget_line = f"\n\nI noticed you mentioned a budget of {budget} — I can work within that." if budget else ""
    urgency_line = "\n\nI'm available to start immediately if timing is critical." if is_hot else ""
    portfolio_line = f"\n\nPortfolio: {your_portfolio}" if your_portfolio else ""
    name_line = f"\n\nBest,\n{your_name}" if your_name else "\n\nBest,"

    if style == "casual":
        msg = f"Hey! Saw your post in r/{subreddit} — I might be exactly what you're looking for.\n\nI'm a {profession} and I've helped clients with exactly this kind of project.{budget_line}{urgency_line}\n\nHappy to send some relevant samples or jump on a quick call to see if we're a fit.{portfolio_line}{name_line}"
    elif style == "value_first":
        msg = f"Hi! Your post caught my attention — I specialize in {profession} work and this is squarely in my wheelhouse.\n\nHere's what I'd bring:\n• Relevant experience with similar projects\n• Fast turnaround without cutting corners\n• Clear communication throughout{budget_line}{urgency_line}\n\nWould you be open to a quick chat?{portfolio_line}{name_line}"
    else:
        msg = f"Hello,\n\nI came across your post looking for a {profession} and wanted to reach out.\n\nI have hands-on experience with projects like this and am confident I can deliver what you need. I'd love to learn more about the scope and timeline.{budget_line}{urgency_line}{portfolio_line}{name_line}"

    return msg

# ============================================
# ROUTES
# ============================================

@app.route("/", methods=["GET"])
def home():
    return render_template("index.html", presets=list(NICHE_PRESETS.keys()))

@app.route("/api/search", methods=["POST"])
def api_search():
    data = request.get_json()
    profession = data.get('profession', '').strip()
    filters = {
        'max_age_hours': int(data.get('max_age_hours', 168)),
        'min_score': int(data.get('min_score', 1)),
    }

    if not profession:
        return jsonify({'success': False, 'error': 'Please enter a profession or service'})

    leads, stats = fetch_leads(profession, filters)
    return jsonify({'success': True, 'leads': leads, 'stats': stats, 'count': len(leads)})

@app.route("/api/generate_outreach", methods=["POST"])
def api_generate_outreach():
    data = request.get_json()
    lead = data.get('lead', {})
    profession = data.get('profession', 'freelancer')
    your_name = data.get('your_name', '')
    your_portfolio = data.get('your_portfolio', '')
    style = data.get('style', 'professional')
    message = generate_outreach(lead, profession, your_name, your_portfolio, style)
    return jsonify({'success': True, 'message': message})

@app.route("/api/save_lead", methods=["POST"])
def api_save_lead():
    data = request.get_json()
    lead = data.get('lead')
    filename = 'saved_leads.json'
    try:
        saved = []
        if os.path.exists(filename):
            with open(filename, 'r') as f:
                saved = json.load(f)
        if any(s['url'] == lead['url'] for s in saved):
            return jsonify({'success': False, 'message': 'Already saved'})
        lead['saved_at'] = datetime.now().isoformat()
        lead['status'] = 'new'
        saved.append(lead)
        with open(filename, 'w') as f:
            json.dump(saved, f, indent=2)
        return jsonify({'success': True, 'message': 'Lead saved'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})

@app.route("/api/saved_leads", methods=["GET"])
def api_saved_leads():
    filename = 'saved_leads.json'
    try:
        saved = json.load(open(filename)) if os.path.exists(filename) else []
        return jsonify({'success': True, 'leads': saved})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})

if __name__ == "__main__":
    print("\n🎯 REDDIT LEAD FINDER - Universal Edition")
    print(f"  {len(HIRING_INTENT)} intent signals | {len(NOISE_WORDS)} noise blockers | {len(NICHE_PRESETS)} presets")
    print("📡 http://localhost:5001\n")
    app.run(debug=True, port=5001)
