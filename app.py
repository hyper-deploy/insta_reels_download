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

app = Flask(__name__)
app.secret_key = SECRET_KEY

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
    """হেডার অথবা URL query (?key= / ?api_key= / ?apikey=) থেকে key নেয়।"""
    return (
        request.headers.get("X-API-Key")
        or request.args.get("key")
        or request.args.get("api_key")
        or request.args.get("apikey")
        or ""
    ).strip()


def resolve_reel_url():
    url = (request.args.get("url") or "").strip()
    if not url:
        reel = (request.args.get("reel") or "").strip()
        if reel:
            url = f"https://www.instagram.com/reel/{reel}/"
    if not url and request.view_args and request.view_args.get("reel"):
        url = f"https://www.instagram.com/reel/{request.view_args['reel']}/"
    return url


# ============================================================
# HTML TEMPLATES
# ============================================================
BASE_NAV = """
<nav class="sticky top-0 z-50 bg-black/40 backdrop-blur-xl border-b border-white/10">
  <div class="max-w-6xl mx-auto px-6 py-4 flex items-center justify-between">
    <div class="flex items-center gap-2">
      <span class="text-2xl">📸</span>
      <span class="font-bold text-lg">Reel API</span>
    </div>
    <div class="flex gap-3 text-sm">
      <a href="{{ url_for('dashboard') }}" class="px-4 py-2 rounded-lg {{ 'bg-gradient-to-r from-purple-600 to-pink-600 font-semibold' if active_page=='dash' else 'bg-white/10 hover:bg-white/20' }}">Dashboard</a>
      <a href="{{ url_for('admin') }}" class="px-4 py-2 rounded-lg bg-gradient-to-r from-amber-500 to-orange-600 font-semibold">⚙️ Admin Panel</a>
      <a href="{{ url_for('logout') }}" class="px-4 py-2 rounded-lg bg-white/10 hover:bg-white/20">Logout</a>
    </div>
  </div>
</nav>
"""

LOGIN_HTML = """
<!DOCTYPE html>
<html>
<head><title>Login</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="min-h-screen bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 flex items-center justify-center p-4">
  <div class="w-full max-w-md">
    <div class="bg-white/10 backdrop-blur-xl rounded-3xl p-8 shadow-2xl border border-white/20">
      <h1 class="text-3xl font-bold text-white text-center mb-2">🔐 Admin Login</h1>
      <p class="text-slate-300 text-center mb-6 text-sm">Instagram Reels API</p>
      {% with messages = get_flashed_messages(with_categories=true) %}
        {% for cat, msg in messages %}
          <div class="mb-4 p-3 rounded-lg text-sm bg-red-500/20 text-red-200 border border-red-500/30">{{ msg }}</div>
        {% endfor %}
      {% endwith %}
      <form method="POST" class="space-y-4">
        <input type="password" name="password" required placeholder="Enter password"
          class="w-full px-4 py-3 rounded-xl bg-white/10 border border-white/20 text-white placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-purple-500">
        <button type="submit" class="w-full py-3 rounded-xl bg-gradient-to-r from-purple-600 to-pink-600 text-white font-semibold hover:opacity-90 transition">Login</button>
      </form>
    </div>
  </div>
</body>
</html>
"""

DASHBOARD_HTML = """
<!DOCTYPE html>
<html>
<head><title>Dashboard</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="min-h-screen bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 text-white">
  {{ nav|safe }}
  <main class="max-w-6xl mx-auto px-6 py-10">
    {% with messages = get_flashed_messages(with_categories=true) %}
      {% for cat, msg in messages %}
        <div class="mb-4 p-4 rounded-xl text-sm break-all
          {% if cat=='key' %}bg-emerald-500/30 text-emerald-100 border-2 border-emerald-400 font-medium
          {% elif cat=='error' %}bg-red-500/20 text-red-200 border border-red-500/30
          {% else %}bg-blue-500/20 text-blue-200 border border-blue-500/30{% endif %}">{{ msg }}</div>
      {% endfor %}
    {% endwith %}

    <div class="flex items-center justify-between mb-8">
      <div>
        <h1 class="text-3xl font-bold mb-1">API Key Manager</h1>
        <p class="text-slate-300">Generate, view, and revoke API keys</p>
      </div>
      <div class="bg-white/10 rounded-xl px-5 py-3 border border-white/20 text-sm">Sessions configured: <b>{{ sessions_count }}</b></div>
    </div>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-6 border border-white/20 mb-8">
      <h2 class="text-xl font-semibold mb-4">➕ Generate New API Key</h2>
      <form method="POST" action="{{ url_for('generate') }}" class="grid md:grid-cols-3 gap-4">
        <div>
          <label class="block text-sm text-slate-300 mb-2">Expiry (days)</label>
          <input type="number" name="expiry_days" value="0" min="0" step="1" class="w-full px-4 py-3 rounded-xl bg-white/10 border border-white/20 text-white">
          <p class="text-xs text-slate-400 mt-1">0 = Permanent • যেকোনো সংখ্যা = সেই দিন</p>
        </div>
        <div>
          <label class="block text-sm text-slate-300 mb-2">Daily Download Limit</label>
          <input type="number" name="daily_limit" value="0" min="0" step="1" class="w-full px-4 py-3 rounded-xl bg-white/10 border border-white/20 text-white">
          <p class="text-xs text-slate-400 mt-1">0 = Unlimited • 500 = 500/day (midnight reset)</p>
        </div>
        <div class="flex items-end">
          <button type="submit" class="w-full py-3 rounded-xl bg-gradient-to-r from-purple-600 to-pink-600 font-semibold hover:opacity-90">Generate Key</button>
        </div>
      </form>
    </div>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-6 border border-white/20 mb-8">
      <h2 class="text-xl font-semibold mb-4">🔑 Active API Keys</h2>
      {% if keys %}
        <div class="space-y-3">
          {% for k in keys %}
          <div class="bg-black/30 rounded-xl p-4 flex items-center justify-between">
            <div>
              <div class="font-mono text-sm">{{ k['key_preview'] }}</div>
              <div class="text-xs text-slate-400 mt-1">
                Limit: {% if k['daily_limit'] == 0 %}Unlimited{% else %}{{ k['daily_limit'] }}/day{% endif %}
                • {% if k['expires_at'] %}Expires {{ k['expires_at'].strftime('%Y-%m-%d') }}{% else %}Permanent{% endif %}
              </div>
            </div>
            <form method="POST" action="{{ url_for('delete_key', oid=k['_id']|string) }}" onsubmit="return confirm('Delete this key?')">
              <button class="px-3 py-1 rounded-lg bg-red-500/20 text-red-200 text-sm hover:bg-red-500/30">Delete</button>
            </form>
          </div>
          {% endfor %}
        </div>
      {% else %}
        <p class="text-slate-400">No API keys yet.</p>
      {% endif %}
    </div>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-6 border border-white/20">
      <h2 class="text-xl font-semibold mb-3">📘 Direct Link Usage (Key in URL)</h2>
      <pre class="bg-black/40 rounded-xl p-4 text-xs overflow-x-auto text-emerald-200">https://YOUR-APP.onrender.com/dl/REEL_ID?key=YOUR_API_KEY

উদাহরণ:
https://k5j.onrender.com/dl/DaXXXXXX/?key=ig_xxxxxxxxxxxx</pre>
      <p class="text-slate-300 text-sm mt-3">ব্রাউজারে এই লিংক খুললেই সরাসরি ভিডিও ডাউনলোড/ওপেন হবে।</p>
    </div>
  </main>
</body>
</html>
"""

ADMIN_HTML = """
<!DOCTYPE html>
<html>
<head><title>Admin Panel</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="min-h-screen bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 text-white">
  {{ nav|safe }}
  <main class="max-w-6xl mx-auto px-6 py-10">
    {% with messages = get_flashed_messages(with_categories=true) %}
      {% for cat, msg in messages %}
        <div class="mb-4 p-4 rounded-xl text-sm {% if cat=='error' %}bg-red-500/20 text-red-200 border border-red-500/30{% else %}bg-emerald-500/20 text-emerald-200 border border-emerald-500/30{% endif %}">{{ msg }}</div>
      {% endfor %}
    {% endwith %}

    <h1 class="text-3xl font-bold mb-2">Instagram Session Manager</h1>
    <p class="text-slate-300 mb-8">Session IDs MongoDB-তে সেভ হয়।</p>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-6 border border-white/20 mb-8">
      <h2 class="text-xl font-semibold mb-4">➕ Add Session ID</h2>
      <form method="POST" action="{{ url_for('add_session') }}" class="space-y-4">
        <div class="grid md:grid-cols-2 gap-4">
          <div>
            <label class="block text-sm text-slate-300 mb-2">Label (optional)</label>
            <input type="text" name="label" placeholder="e.g. account_1" class="w-full px-4 py-3 rounded-xl bg-white/10 border border-white/20 text-white">
          </div>
          <div>
            <label class="block text-sm text-slate-300 mb-2">Session ID (required)</label>
            <input type="text" name="sessionid" required placeholder="paste sessionid cookie value" class="w-full px-4 py-3 rounded-xl bg-white/10 border border-white/20 text-white">
          </div>
        </div>
        <button type="submit" class="px-6 py-3 rounded-xl bg-gradient-to-r from-purple-600 to-pink-600 font-semibold">💾 Save Session</button>
      </form>
    </div>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-6 border border-white/20">
      <h2 class="text-xl font-semibold mb-4">📋 Saved Sessions ({{ sessions|length }})</h2>
      {% if sessions %}
        <div class="space-y-3">
          {% for s in sessions %}
          <div class="bg-black/30 rounded-xl p-4 flex items-center justify-between gap-4">
            <div class="min-w-0 flex-1">
              <div class="font-semibold">{{ s.get('label') or "Session" }}</div>
              <div class="text-xs text-slate-400 font-mono truncate">{{ s['sessionid'][:60] }}...</div>
            </div>
            <form method="POST" action="{{ url_for('delete_session', oid=s['_id']|string) }}" onsubmit="return confirm('Delete this session?')">
              <button class="px-3 py-1 rounded-lg bg-red-500/20 text-red-200 text-sm hover:bg-red-500/30">Delete</button>
            </form>
          </div>
          {% endfor %}
        </div>
      {% else %}
        <p class="text-slate-400">No session IDs saved yet.</p>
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
    if request.method == "POST":
        if request.form.get("password") == ADMIN_PASSWORD:
            session["logged_in"] = True
            return redirect(url_for("dashboard"))
        flash("Wrong password", "error")
    return render_template_string(LOGIN_HTML)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ============================================================
# DASHBOARD & ADMIN
# ============================================================
@app.route("/")
@login_required
def dashboard():
    keys = list(api_keys_col.find().sort("created_at", -1))
    sessions_count = sessions_col.count_documents({})
    return render(DASHBOARD_HTML, "dash", keys=keys, sessions_count=sessions_count)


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
    expiry_label = "Permanent" if expiry_days == 0 else f"{expiry_days} day(s)"
    limit_label = "Unlimited" if limit == 0 else f"{limit}/day"
    flash(f"🔑 New API Key (SAVE NOW): {raw} [Expiry: {expiry_label} • Limit: {limit_label}]", "key")
    return redirect(url_for("dashboard"))


@app.route("/key/delete/<oid>", methods=["POST"])
@login_required
def delete_key(oid):
    try:
        api_keys_col.delete_one({"_id": ObjectId(oid)})
    except Exception:
        pass
    flash("API key deleted", "success")
    return redirect(url_for("dashboard"))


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
        sessions_col.delete_one({"_id": ObjectId(oid)})
    except Exception:
        pass
    flash("Session deleted", "success")
    return redirect(url_for("admin"))


# ============================================================
# PUBLIC API (key in header OR query)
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
    # POST support: url/key from json
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        if payload.get("url"):
            request.args = request.args.copy()
        return _process_request(redirect_to_file=False)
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
