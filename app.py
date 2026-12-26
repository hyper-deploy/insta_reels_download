import os, secrets, hashlib, tempfile
from datetime import datetime, timedelta
from functools import wraps
from flask import (Flask, request, jsonify, render_template_string,
                   redirect, url_for, session, flash)
from pymongo import MongoClient, ReturnDocument
from bson.objectid import ObjectId
import yt_dlp

# ============================================================
# CONFIG
# ============================================================
MONGO_URI = os.environ.get(
    "MONGO_URI",
    "mongodb+srv://pratyushmaitra22_db_user:pratyush_300@cluster0.890kxsn.mongodb.net/reelapi?retryWrites=true&w=majority"
)
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")
SECRET_KEY = os.environ.get("SECRET_KEY", "change-this-secret-key-12345")
BASE_URL = os.environ.get("BASE_URL", "https://k5j.onrender.com")

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

client = MongoClient(MONGO_URI)
db = client.get_default_database()
sessions_col = db["sessions"]
api_keys_col = db["api_keys"]
quotas_col = db["quotas"]

try:
    quotas_col.create_index("expires_at", expireAfterSeconds=0)
except Exception:
    pass


# ============================================================
# HELPERS
# ============================================================
def hash_key(k):
    return hashlib.sha256(k.encode()).hexdigest()


def login_required(f):
    @wraps(f)
    def w(*a, **kw):
        if not session.get("logged_in"):
            return redirect(url_for("login"))
        return f(*a, **kw)
    return w


def check_daily_quota(key, limit):
    if limit == 0:
        return True, None
    today = (datetime.utcnow() + timedelta(hours=6)).strftime("%Y-%m-%d")
    doc = quotas_col.find_one_and_update(
        {"key_id": str(key["_id"]), "date": today},
        {
            "$inc": {"count": 1},
            "$setOnInsert": {"expires_at": datetime.utcnow() + timedelta(days=2)}
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    used = doc["count"]
    if used > limit:
        return False, 0
    return True, limit - used


def get_api_key_from_request():
    k = (
        request.headers.get("X-API-Key")
        or request.args.get("key")
        or request.args.get("api_key")
        or request.args.get("apikey")
        or ""
    )
    if not k and request.method == "POST":
        payload = request.get_json(silent=True) or {}
        k = payload.get("key") or payload.get("api_key") or ""
    return (k or "").strip()


def resolve_reel_url():
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        u = (payload.get("url") or "").strip()
        if u:
            return u
    url = (request.args.get("url") or "").strip()
    if url:
        return url
    reel = (request.args.get("reel") or "").strip()
    if not reel and request.view_args:
        reel = request.view_args.get("reel") or ""
    if reel:
        return f"https://www.instagram.com/reel/{reel}/"
    return ""


# ============================================================
# HTML TEMPLATES
# ============================================================
COMMON_STYLE = """
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<script src="https://cdn.tailwindcss.com"></script>
<style>
  html, body { width:100%; max-width:100%; overflow-x:hidden; box-sizing:border-box; }
  *, *::before, *::after { box-sizing:border-box; }
</style>
"""

BASE_NAV = """
<nav class="sticky top-0 z-50 bg-black/50 backdrop-blur-xl border-b border-white/10">
  <div class="w-full max-w-4xl mx-auto px-3 py-2.5 flex items-center justify-between gap-2">
    <div class="flex items-center gap-1.5 shrink-0">
      <span class="text-xl">📸</span>
      <span class="font-bold text-sm sm:text-base">Reel API</span>
    </div>
    <div class="flex items-center gap-1.5 sm:gap-2 text-xs sm:text-sm flex-wrap justify-end">
      <a href="{{ url_for('dashboard') }}"
         class="px-2.5 py-1.5 rounded-lg {{ 'bg-gradient-to-r from-purple-600 to-pink-600 font-semibold' if active_page=='dash' else 'bg-white/10' }}">
        Dashboard
      </a>
      <a href="{{ url_for('admin') }}"
         class="px-2.5 py-1.5 rounded-lg bg-gradient-to-r from-amber-500 to-orange-600 font-semibold">
        ⚙️ Admin
      </a>
      <a href="{{ url_for('logout') }}" class="px-2.5 py-1.5 rounded-lg bg-white/10">Logout</a>
    </div>
  </div>
</nav>
"""

COPY_SCRIPT = """
<script>
function copyText(elId, btn) {
  const el = document.getElementById(elId);
  const text = (el.innerText || el.textContent || '').trim();
  const done = () => {
    const orig = btn.innerText;
    btn.innerText = '✅ Copied';
    setTimeout(() => btn.innerText = orig, 1500);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
  } else {
    fallbackCopy(text, done);
  }
}
function fallbackCopy(text, done) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); done(); } catch (e) { alert('Copy failed'); }
  document.body.removeChild(ta);
}
</script>
"""

LOGIN_HTML = """
<!DOCTYPE html>
<html lang="bn">
<head><title>Login</title>""" + COMMON_STYLE + """</head>
<body class="min-h-screen w-full bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 flex items-center justify-center px-4 py-6 text-white">
  <div class="w-full max-w-sm">
    <div class="bg-white/10 backdrop-blur-xl rounded-3xl p-6 shadow-2xl border border-white/20">
      <h1 class="text-2xl font-bold text-center mb-1">🔐 Admin Login</h1>
      <p class="text-slate-300 text-center mb-5 text-xs">Instagram Reels API</p>
      {% with messages = get_flashed_messages(with_categories=true) %}
        {% for cat, msg in messages %}
          <div class="mb-3 p-2.5 rounded-lg text-xs bg-red-500/20 text-red-200 border border-red-500/30">{{ msg }}</div>
        {% endfor %}
      {% endwith %}
      <form method="POST" class="space-y-3">
        <input type="password" name="password" required placeholder="Enter password"
          class="w-full min-w-0 px-3.5 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white placeholder-slate-400 text-sm focus:outline-none focus:ring-2 focus:ring-purple-500">
        <button type="submit" class="w-full py-2.5 rounded-xl bg-gradient-to-r from-purple-600 to-pink-600 text-white font-semibold text-sm">Login</button>
      </form>
    </div>
  </div>
</body>
</html>
"""

DASHBOARD_HTML = """
<!DOCTYPE html>
<html lang="bn">
<head><title>Dashboard</title>""" + COMMON_STYLE + """</head>
<body class="min-h-screen w-full bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 text-white">
  {{ nav|safe }}
  <main class="w-full max-w-4xl mx-auto px-3 sm:px-6 py-5 sm:py-8">

    {% with messages = get_flashed_messages(with_categories=true) %}
      {% for cat, msg in messages %}
        <div class="mb-3 p-3 rounded-xl text-xs sm:text-sm break-all
          {% if cat=='error' %}bg-red-500/20 text-red-200 border border-red-500/30
          {% else %}bg-emerald-500/20 text-emerald-200 border border-emerald-500/30{% endif %}">
          {{ msg }}
        </div>
      {% endfor %}
    {% endwith %}

    <!-- ===== NEW KEY DISPLAY (persistent until dismiss) ===== -->
    {% if new_key %}
    <div class="bg-gradient-to-br from-emerald-500/25 to-teal-500/15 border-2 border-emerald-400 rounded-2xl p-4 sm:p-5 mb-5">
      <div class="flex items-start justify-between gap-2 mb-2.5">
        <div>
          <h3 class="font-bold text-emerald-100 text-sm sm:text-base">🎉 Your New API Key</h3>
          <p class="text-[11px] text-emerald-100/70 mt-0.5">এখনই কপি করে সংরক্ষণ করুন — Dismiss করলে আর দেখাবে না</p>
        </div>
        <form method="POST" action="{{ url_for('dismiss_key') }}">
          <button type="submit" class="text-[11px] px-2.5 py-1 rounded-lg bg-black/40 text-emerald-100 border border-emerald-400/40 shrink-0">✕ Dismiss</button>
        </form>
      </div>
      <div class="flex flex-col sm:flex-row items-stretch gap-2">
        <code id="new-key-val" class="flex-1 bg-black/50 rounded-lg p-2.5 text-[11px] sm:text-xs font-mono text-emerald-100 break-all">{% raw %}{% endraw %}{{ new_key }}</code>
        <button onclick="copyText('new-key-val', this)"
          class="shrink-0 px-4 py-2.5 rounded-lg bg-emerald-500 hover:bg-emerald-600 text-white text-xs font-bold">
          📋 Copy Key
        </button>
      </div>
    </div>
    {% endif %}

    <div class="flex flex-wrap items-center justify-between gap-2 mb-5">
      <div>
        <h1 class="text-xl sm:text-2xl font-bold">API Key Manager</h1>
        <p class="text-slate-300 text-xs sm:text-sm">Generate, view, and delete API keys</p>
      </div>
      <div class="bg-white/10 rounded-xl px-3 py-2 border border-white/20 text-xs">Sessions: <b>{{ sessions_count }}</b></div>
    </div>

    <!-- Generate Form -->
    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20 mb-5">
      <h2 class="text-base sm:text-lg font-semibold mb-3">➕ Generate New API Key</h2>
      <form method="POST" action="{{ url_for('generate') }}" class="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <div class="min-w-0">
          <label class="block text-xs text-slate-300 mb-1">Expiry (days)</label>
          <input type="number" name="expiry_days" value="0" min="0" step="1"
            class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm">
          <p class="text-[11px] text-slate-400 mt-1">0 = Permanent • যেকোনো সংখ্যা = সেই দিন</p>
        </div>
        <div class="min-w-0">
          <label class="block text-xs text-slate-300 mb-1">Daily Download Limit</label>
          <input type="number" name="daily_limit" value="0" min="0" step="1"
            class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm">
          <p class="text-[11px] text-slate-400 mt-1">0 = Unlimited • 500 = 500/day</p>
        </div>
        <div class="flex items-end min-w-0">
          <button type="submit" class="w-full py-2.5 rounded-xl bg-gradient-to-r from-purple-600 to-pink-600 font-semibold text-sm">Generate Key</button>
        </div>
      </form>
    </div>

    <!-- Active Keys -->
    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20 mb-5">
      <h2 class="text-base sm:text-lg font-semibold mb-3">🔑 Active API Keys</h2>
      {% if keys %}
        <div class="space-y-2.5">
          {% for k in keys %}
          <div class="bg-black/30 rounded-xl p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5">
            <div class="min-w-0 flex-1">
              <div class="font-mono text-xs sm:text-sm break-all">{{ k['key_preview'] }}</div>
              <div class="text-[11px] text-slate-400 mt-1">
                Limit: {% if k['daily_limit'] == 0 %}Unlimited{% else %}{{ k['daily_limit'] }}/day{% endif %}
                • {% if k['expires_at'] %}Expires {{ k['expires_at'].strftime('%Y-%m-%d') }}{% else %}Permanent{% endif %}
              </div>
            </div>
            <form method="POST" action="{{ url_for('delete_key', oid=k['_id']|string) }}" class="shrink-0">
              <button type="submit" class="w-full sm:w-auto px-3 py-1.5 rounded-lg bg-red-500/25 text-red-200 text-xs font-medium border border-red-400/30">Delete</button>
            </form>
          </div>
          {% endfor %}
        </div>
      {% else %}
        <p class="text-slate-400 text-xs sm:text-sm">No API keys yet.</p>
      {% endif %}
    </div>

    <!-- ===== SETUP & USAGE (with copy buttons) ===== -->
    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20">
      <h2 class="text-base sm:text-lg font-semibold mb-1">🚀 API Setup & Usage</h2>
      <p class="text-[11px] text-slate-400 mb-3">{% if new_key %}নতুন key স্বয়ংক্রিয়ভাবে বসানো আছে 👇{% else %}নিচে <code>YOUR_API_KEY</code>-এর জায়গায় আপনার key বসান{% endif %}</p>

      {% set K = new_key if new_key else 'YOUR_API_KEY' %}

      <!-- 1. Direct Link -->
      <div class="mb-4">
        <div class="flex items-center justify-between mb-1.5">
          <span class="text-xs font-semibold text-slate-200">1️⃣ Direct Link (ব্রাউজারে খুললেই ভিডিও)</span>
          <button onclick="copyText('setup-link', this)" class="px-2.5 py-1 rounded-lg bg-purple-600 text-white text-[11px] font-medium">Copy</button>
        </div>
        <pre id="setup-link" class="bg-black/40 rounded-lg p-2.5 text-[11px] sm:text-xs text-emerald-200 overflow-x-auto whitespace-pre-wrap break-all">{{ BASE_URL }}/dl/REEL_ID?key={{ K }}</pre>
      </div>

      <!-- 2. cURL -->
      <div class="mb-4">
        <div class="flex items-center justify-between mb-1.5">
          <span class="text-xs font-semibold text-slate-200">2️⃣ cURL (JSON response)</span>
          <button onclick="copyText('setup-curl', this)" class="px-2.5 py-1 rounded-lg bg-purple-600 text-white text-[11px] font-medium">Copy</button>
        </div>
        <pre id="setup-curl" class="bg-black/40 rounded-lg p-2.5 text-[11px] sm:text-xs text-emerald-200 overflow-x-auto whitespace-pre-wrap break-all">curl -X GET "{{ BASE_URL }}/api/download?url=https://www.instagram.com/reel/REEL_ID/" \
  -H "X-API-Key: {{ K }}"</pre>
      </div>

      <!-- 3. Python script -->
      <div>
        <div class="flex items-center justify-between mb-1.5">
          <span class="text-xs font-semibold text-slate-200">3️⃣ Python script (রিল ডাউনলোড)</span>
          <button onclick="copyText('setup-py', this)" class="px-2.5 py-1 rounded-lg bg-purple-600 text-white text-[11px] font-medium">Copy</button>
        </div>
        <pre id="setup-py" class="bg-black/40 rounded-lg p-2.5 text-[11px] sm:text-xs text-emerald-200 overflow-x-auto whitespace-pre-wrap break-all">import requests

API_KEY = "{{ K }}"
REEL_URL = "https://www.instagram.com/reel/REEL_ID/"

r = requests.get(
    "{{ BASE_URL }}/api/download",
    params={"url": REEL_URL},
    headers={"X-API-Key": API_KEY},
    timeout=90,
)
data = r.json()
if data.get("success"):
    video = requests.get(data["download_url"], timeout=90)
    with open("reel.mp4", "wb") as f:
        f.write(video.content)
    print("✅ Downloaded: reel.mp4")
else:
    print("❌ Error:", data)</pre>
      </div>
    </div>
  </main>
  """ + COPY_SCRIPT + """
</body>
</html>
"""

ADMIN_HTML = """
<!DOCTYPE html>
<html lang="bn">
<head><title>Admin Panel</title>""" + COMMON_STYLE + """</head>
<body class="min-h-screen w-full bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 text-white">
  {{ nav|safe }}
  <main class="w-full max-w-4xl mx-auto px-3 sm:px-6 py-5 sm:py-8">

    {% with messages = get_flashed_messages(with_categories=true) %}
      {% for cat, msg in messages %}
        <div class="mb-3 p-3 rounded-xl text-xs sm:text-sm
          {% if cat=='error' %}bg-red-500/20 text-red-200 border border-red-500/30
          {% else %}bg-emerald-500/20 text-emerald-200 border border-emerald-500/30{% endif %}">
          {{ msg }}
        </div>
      {% endfor %}
    {% endwith %}

    <h1 class="text-xl sm:text-2xl font-bold mb-1">Instagram Session Manager</h1>
    <p class="text-slate-300 text-xs sm:text-sm mb-5">Session IDs MongoDB-তে সেভ হয়।</p>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20 mb-5">
      <h2 class="text-base sm:text-lg font-semibold mb-3">➕ Add Session ID</h2>
      <form method="POST" action="{{ url_for('add_session') }}" class="space-y-3">
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div class="min-w-0">
            <label class="block text-xs text-slate-300 mb-1">Label (optional)</label>
            <input type="text" name="label" placeholder="e.g. account_1"
              class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm placeholder-slate-500">
          </div>
          <div class="min-w-0">
            <label class="block text-xs text-slate-300 mb-1">Session ID (required)</label>
            <input type="text" name="sessionid" required placeholder="paste sessionid cookie"
              class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm placeholder-slate-500">
          </div>
        </div>
        <button type="submit" class="w-full sm:w-auto px-5 py-2.5 rounded-xl bg-gradient-to-r from-purple-600 to-pink-600 font-semibold text-sm">💾 Save Session</button>
      </form>
    </div>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20">
      <h2 class="text-base sm:text-lg font-semibold mb-3">📋 Saved Sessions ({{ sessions|length }})</h2>
      {% if sessions %}
        <div class="space-y-2.5">
          {% for s in sessions %}
          <div class="bg-black/30 rounded-xl p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5">
            <div class="min-w-0 flex-1">
              <div class="font-semibold text-sm">{{ s.get('label') or "Session" }}</div>
              <div class="text-[11px] text-slate-400 font-mono break-all">{{ s['sessionid'][:70] }}...</div>
            </div>
            <form method="POST" action="{{ url_for('delete_session', oid=s['_id']|string) }}" class="shrink-0">
              <button type="submit" class="w-full sm:w-auto px-3 py-1.5 rounded-lg bg-red-500/25 text-red-200 text-xs font-medium border border-red-400/30">Delete</button>
            </form>
          </div>
          {% endfor %}
        </div>
      {% else %}
        <p class="text-slate-400 text-xs sm:text-sm">No session IDs saved yet.</p>
      {% endif %}
    </div>
  </main>
</body>
</html>
"""


def render(page_html, active_page, **ctx):
    nav = render_template_string(BASE_NAV, active_page=active_page)
    return render_template_string(page_html, nav=nav, **ctx)


# ============================================================
# AUTH
# ============================================================
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET" and session.get("logged_in"):
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        if request.form.get("password") == ADMIN_PASSWORD:
            session["logged_in"] = True
            session.permanent = True
            return redirect(url_for("dashboard"))
        flash("Wrong password", "error")
    return render_template_string(LOGIN_HTML)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ============================================================
# DASHBOARD
# ============================================================
@app.route("/")
@login_required
def dashboard():
    keys = list(api_keys_col.find().sort("created_at", -1))
    sessions_count = sessions_col.count_documents({})
    new_key = session.get("new_key")   # persists until dismiss
    return render(
        DASHBOARD_HTML, "dash",
        keys=keys,
        sessions_count=sessions_count,
        new_key=new_key,
        BASE_URL=BASE_URL,
    )


@app.route("/generate", methods=["POST"])
@login_required
def generate():
    try:
        expiry_days = int(request.form.get("expiry_days", "0"))
        limit = int(request.form.get("daily_limit", "0"))
    except ValueError:
        flash("Invalid number", "error")
        return redirect(url_for("dashboard"))
    if expiry_days < 0 or limit < 0:
        flash("Values must be 0 or positive", "error")
        return redirect(url_for("dashboard"))

    expires = None if expiry_days == 0 else datetime.utcnow() + timedelta(days=expiry_days)
    raw = "ig_" + secrets.token_urlsafe(32)

    api_keys_col.insert_one({
        "key_hash": hash_key(raw),
        "key_preview": raw[:14] + "..." + raw[-4:],
        "expires_at": expires,
        "daily_limit": limit,
        "active": True,
        "created_at": datetime.utcnow(),
    })

    # Save raw key in session so it stays visible across reloads
    session["new_key"] = raw

    expiry_label = "Permanent" if expiry_days == 0 else f"{expiry_days} day(s)"
    limit_label = "Unlimited" if limit == 0 else f"{limit}/day"
    flash(f"✅ API Key generated [{expiry_label} • {limit_label}]", "success")
    return redirect(url_for("dashboard"))


@app.route("/key/dismiss", methods=["POST"])
@login_required
def dismiss_key():
    session.pop("new_key", None)
    flash("New key dismissed", "success")
    return redirect(url_for("dashboard"))


@app.route("/key/delete/<oid>", methods=["POST"])
@login_required
def delete_key(oid):
    try:
        oid_obj = ObjectId(oid)
        res = api_keys_col.delete_one({"_id": oid_obj})
        quotas_col.delete_many({"key_id": str(oid_obj)})
        if res.deleted_count:
            flash("API Key deleted ✅", "success")
        else:
            flash("API Key not found", "error")
    except Exception as e:
        flash(f"Delete failed: {e}", "error")
    return redirect(url_for("dashboard"))


# ============================================================
# ADMIN PANEL
# ============================================================
@app.route("/admin")
@login_required
def admin():
    sessions_list = list(sessions_col.find().sort("created_at", -1))
    return render(ADMIN_HTML, "admin", sessions=sessions_list)


@app.route("/admin/session/add", methods=["POST"])
@login_required
def add_session():
    sid = (request.form.get("sessionid") or "").strip()
    label = (request.form.get("label") or "").strip()
    if not sid:
        flash("Session ID required", "error")
        return redirect(url_for("admin"))
    sessions_col.insert_one({"label": label, "sessionid": sid, "created_at": datetime.utcnow()})
    flash("Session ID saved ✅", "success")
    return redirect(url_for("admin"))


@app.route("/admin/session/delete/<oid>", methods=["POST"])
@login_required
def delete_session(oid):
    try:
        res = sessions_col.delete_one({"_id": ObjectId(oid)})
        if res.deleted_count:
            flash("Session deleted ✅", "success")
        else:
            flash("Session not found", "error")
    except Exception as e:
        flash(f"Delete failed: {e}", "error")
    return redirect(url_for("admin"))


# ============================================================
# PUBLIC API
# ============================================================
def _process_request(redirect_to_file=False):
    raw_key = get_api_key_from_request()
    if not raw_key:
        return jsonify(error="missing_api_key"), 401

    key = api_keys_col.find_one({"key_hash": hash_key(raw_key), "active": True})
    if not key:
        return jsonify(error="invalid_api_key"), 401

    if key.get("expires_at") and key["expires_at"] < datetime.utcnow():
        return jsonify(error="api_key_expired"), 401

    allowed, remaining = check_daily_quota(key, key["daily_limit"])
    if not allowed:
        return jsonify(error="daily_limit_exceeded", limit=key["daily_limit"]), 429

    url = resolve_reel_url()
    if not url:
        return jsonify(error="missing_url_or_reel"), 400

    picked = list(sessions_col.aggregate([{"$sample": {"size": 1}}]))
    if not picked:
        return jsonify(error="no_session_configured"), 500

    try:
        direct = extract_direct_url(url, picked[0]["sessionid"])
        if redirect_to_file:
            return redirect(direct)
        return jsonify(success=True, download_url=direct, remaining_quota=remaining)
    except Exception as e:
        return jsonify(error=f"extract_failed: {e}"), 500


@app.route("/api/download", methods=["GET", "POST"])
def api_download():
    return _process_request(redirect_to_file=False)


@app.route("/dl")
def direct_dl_query():
    return _process_request(redirect_to_file=True)


@app.route("/dl/<reel>")
def direct_dl_reel(reel):
    return _process_request(redirect_to_file=True)


def extract_direct_url(url, sessionid):
    cookie_content = (
        "# Netscape HTTP Cookie File\n"
        f".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\t{sessionid}\n"
    )
    fd, cookie_path = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(cookie_content)
        opts = {
            "cookiefile": cookie_path,
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        return info.get("url")
    finally:
        try:
            os.unlink(cookie_path)
        except OSError:
            pass


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
