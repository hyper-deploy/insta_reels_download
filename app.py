import os, secrets, hashlib, tempfile, urllib.parse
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


def bd_today():
    return (datetime.utcnow() + timedelta(hours=6)).strftime("%Y-%m-%d")


def quota_info(key, consume=False):
    """Return (allowed, remaining, used, limit). consume=True হলে 1 increment করে।"""
    limit = key.get("daily_limit", 0)
    if limit == 0:
        return True, None, 0, 0

    today = bd_today()
    filt = {"key_id": str(key["_id"]), "date": today}

    if consume:
        doc = quotas_col.find_one_and_update(
            filt,
            {
                "$inc": {"count": 1},
                "$setOnInsert": {"expires_at": datetime.utcnow() + timedelta(days=2)}
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    else:
        doc = quotas_col.find_one(filt)

    used = (doc or {}).get("count", 0)
    remaining = max(0, limit - used)
    allowed = used <= limit
    return allowed, remaining, used, limit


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
        if reel.upper() in ("REEL_ID", "REELID", "ID"):
            return ""
        if reel.startswith("http"):
            return reel
        if "instagram.com" in reel:
            return "https://" + reel if not reel.startswith("http") else reel
        return f"https://www.instagram.com/reel/{reel}/"
    return ""


def key_status_dict(key):
    now = datetime.utcnow()
    exp = key.get("expires_at")
    if exp:
        days_left = (exp - now).total_seconds() / 86400
        days_left_int = max(0, int(days_left) + (1 if days_left % 1 > 0 else 0))
        expired = exp < now
    else:
        days_left_int = None
        expired = False

    allowed, remaining, used, limit = quota_info(key, consume=False)

    return {
        "valid": True,
        "expired": expired,
        "expires_at": exp.strftime("%Y-%m-%d %H:%M UTC") if exp else None,
        "permanent": exp is None,
        "days_left": days_left_int,
        "daily_limit": limit,
        "unlimited": limit == 0,
        "used_today": used,
        "remaining_today": remaining if limit > 0 else None,
        "limit_reached": (limit > 0 and used >= limit),
        "resets_at": "রাত ১২:০০ (বাংলাদেশ সময়)",
    }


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

BASE_NAV = """
<nav class="sticky top-0 z-50 bg-black/50 backdrop-blur-xl border-b border-white/10">
  <div class="w-full max-w-4xl mx-auto px-3 py-2.5 flex items-center justify-between gap-2">
    <div class="flex items-center gap-1.5 shrink-0">
      <span class="text-xl">📸</span>
      <span class="font-bold text-sm sm:text-base">Reel API</span>
    </div>
    <div class="flex items-center gap-1.5 sm:gap-2 text-xs sm:text-sm flex-wrap justify-end">
      <a href="{{ url_for('dashboard') }}"
         class="px-2.5 py-1.5 rounded-lg {{ 'bg-gradient-to-r from-purple-600 to-pink-600 font-semibold' if active_page=='dash' else 'bg-white/10' }}">Dashboard</a>
      <a href="{{ url_for('admin') }}"
         class="px-2.5 py-1.5 rounded-lg bg-gradient-to-r from-amber-500 to-orange-600 font-semibold">⚙️ Admin</a>
      <a href="{{ url_for('logout') }}" class="px-2.5 py-1.5 rounded-lg bg-white/10">Logout</a>
    </div>
  </div>
</nav>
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

STATUS_HTML = """
<!DOCTYPE html>
<html lang="bn">
<head><title>API Status</title>""" + COMMON_STYLE + """</head>
<body class="min-h-screen w-full bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 text-white">
  <main class="w-full max-w-2xl mx-auto px-3 sm:px-6 py-6">

    <div class="text-center mb-5">
      <h1 class="text-xl sm:text-2xl font-bold">🔍 API Status Check</h1>
      <p class="text-slate-300 text-xs mt-1">Key, credit ও মেয়াদ যাচাই</p>
    </div>

    {% if error %}
      <div class="mb-4 p-4 rounded-xl bg-red-500/20 border border-red-400/40 text-red-100 text-sm">
        ❌ {{ error }}
      </div>
    {% endif %}

    {% if note %}
      <div class="mb-4 p-3 rounded-xl bg-amber-500/20 border border-amber-400/40 text-amber-100 text-xs sm:text-sm">
        ⚠️ {{ note }}
      </div>
    {% endif %}

    {% if info %}
      <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20 mb-5">
        <div class="flex items-center justify-between mb-3">
          <h2 class="font-semibold text-base">Key Status</h2>
          {% if info.expired %}
            <span class="px-2.5 py-1 rounded-lg bg-red-500/30 text-red-100 text-xs font-bold">EXPIRED</span>
          {% elif info.limit_reached %}
            <span class="px-2.5 py-1 rounded-lg bg-amber-500/30 text-amber-100 text-xs font-bold">LIMIT REACHED</span>
          {% else %}
            <span class="px-2.5 py-1 rounded-lg bg-emerald-500/30 text-emerald-100 text-xs font-bold">✅ ACTIVE</span>
          {% endif %}
        </div>

        <div class="space-y-2.5 text-sm">
          <div class="flex justify-between gap-3 bg-black/30 rounded-xl p-3">
            <span class="text-slate-300">📅 Expiry</span>
            <span class="font-semibold text-right">
              {% if info.permanent %}
                Permanent (কোনো মেয়াদ নেই)
              {% else %}
                {{ info.expires_at }}
                <br>
                <span class="text-xs text-slate-400">
                  {% if info.expired %}মেয়াদ শেষ{% else %}{{ info.days_left }} দিন বাকি{% endif %}
                </span>
              {% endif %}
            </span>
          </div>

          <div class="flex justify-between gap-3 bg-black/30 rounded-xl p-3">
            <span class="text-slate-300">🎯 Daily Limit</span>
            <span class="font-semibold">
              {% if info.unlimited %}Unlimited{% else %}{{ info.daily_limit }} / দিন{% endif %}
            </span>
          </div>

          <div class="flex justify-between gap-3 bg-black/30 rounded-xl p-3">
            <span class="text-slate-300">🔋 Today's Remaining Credit</span>
            <span class="font-semibold">
              {% if info.unlimited %}
                Unlimited
              {% else %}
                {{ info.remaining_today }} বাকি (ব্যবহৃত: {{ info.used_today }})
              {% endif %}
            </span>
          </div>

          <div class="flex justify-between gap-3 bg-black/30 rounded-xl p-3">
            <span class="text-slate-300">🔄 Credit Reset</span>
            <span class="font-semibold text-right">{{ info.resets_at }}</span>
          </div>
        </div>
      </div>

      {% if key_str %}
      <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20">
        <h2 class="font-semibold mb-3">🚀 Direct Download Link (Key সহ)</h2>

        <p class="text-xs text-slate-300 mb-2">
          নিচের লিংকে <b>&lt;REEL_SHORTCODE&gt;</b>-এর জায়গায় আসল রিলের শর্টকোড বসান।<br>
          উদাহরণ: <code class="text-emerald-300">https://www.instagram.com/reel/CxYz123/</code> → শর্টকোড <code class="text-emerald-300">CxYz123</code>
        </p>

        <div class="flex items-stretch gap-2 mb-4">
          <code id="direct-link" class="flex-1 bg-black/50 rounded-lg p-2.5 text-[11px] font-mono text-emerald-200 break-all">{{ BASE_URL }}/dl/REEL_SHORTCODE?key={{ key_str }}</code>
          <button onclick="copyText('direct-link', this)" class="shrink-0 px-3 py-2 rounded-lg bg-purple-600 text-white text-xs font-bold">Copy</button>
        </div>

        <p class="text-xs text-slate-300 mb-2">অথবা পুরো Instagram লিংক দিয়ে:</p>
        <div class="flex items-stretch gap-2">
          <code id="url-link" class="flex-1 bg-black/50 rounded-lg p-2.5 text-[11px] font-mono text-emerald-200 break-all">{{ BASE_URL }}/dl?url=https://www.instagram.com/reel/REEL_SHORTCODE/&key={{ key_str }}</code>
          <button onclick="copyText('url-link', this)" class="shrink-0 px-3 py-2 rounded-lg bg-purple-600 text-white text-xs font-bold">Copy</button>
        </div>
      </div>
      {% endif %}
    {% endif %}
  </main>
  """ + COPY_SCRIPT + """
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

    {% if new_key %}
    <div class="bg-gradient-to-br from-emerald-500/25 to-teal-500/15 border-2 border-emerald-400 rounded-2xl p-4 sm:p-5 mb-5">
      <div class="flex items-start justify-between gap-2 mb-2.5">
        <div>
          <h3 class="font-bold text-emerald-100 text-sm sm:text-base">🎉 Your New API Key</h3>
          <p class="text-[11px] text-emerald-100/70 mt-0.5">এখনই কপি করে সংরক্ষণ করুন</p>
        </div>
        <form method="POST" action="{{ url_for('dismiss_key') }}">
          <button type="submit" class="text-[11px] px-2.5 py-1 rounded-lg bg-black/40 text-emerald-100 border border-emerald-400/40 shrink-0">✕ Dismiss</button>
        </form>
      </div>
      <div class="flex flex-col sm:flex-row items-stretch gap-2">
        <code id="new-key-val" class="flex-1 bg-black/50 rounded-lg p-2.5 text-[11px] sm:text-xs font-mono text-emerald-100 break-all">{{ new_key }}</code>
        <button onclick="copyText('new-key-val', this)" class="shrink-0 px-4 py-2.5 rounded-lg bg-emerald-500 hover:bg-emerald-600 text-white text-xs font-bold">📋 Copy Key</button>
      </div>
    </div>
    {% endif %}

    <div class="flex flex-wrap items-center justify-between gap-2 mb-5">
      <div>
        <h1 class="text-xl sm:text-2xl font-bold">API Key Manager</h1>
        <p class="text-slate-300 text-xs sm:text-sm">Generate, view, delete API keys</p>
      </div>
      <div class="bg-white/10 rounded-xl px-3 py-2 border border-white/20 text-xs">Sessions: <b>{{ sessions_count }}</b></div>
    </div>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20 mb-5">
      <h2 class="text-base sm:text-lg font-semibold mb-3">➕ Generate New API Key</h2>
      <form method="POST" action="{{ url_for('generate') }}" class="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <div class="min-w-0">
          <label class="block text-xs text-slate-300 mb-1">Expiry (days)</label>
          <input type="number" name="expiry_days" value="0" min="0" step="1" class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm">
          <p class="text-[11px] text-slate-400 mt-1">0 = Permanent</p>
        </div>
        <div class="min-w-0">
          <label class="block text-xs text-slate-300 mb-1">Daily Download Limit</label>
          <input type="number" name="daily_limit" value="0" min="0" step="1" class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm">
          <p class="text-[11px] text-slate-400 mt-1">0 = Unlimited • 500 = 500/day</p>
        </div>
        <div class="flex items-end min-w-0">
          <button type="submit" class="w-full py-2.5 rounded-xl bg-gradient-to-r from-purple-600 to-pink-600 font-semibold text-sm">Generate Key</button>
        </div>
      </form>
    </div>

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

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20">
      <h2 class="text-base sm:text-lg font-semibold mb-1">🚀 Setup & Usage (Key URL-এ বসানো)</h2>
      <p class="text-[11px] text-slate-400 mb-3">{% if new_key %}নতুন key স্বয়ংক্রিয়ভাবে বসানো আছে 👇{% else %}নিচে YOUR_API_KEY-এর জায়গায় আপনার key বসান{% endif %}</p>

      {% set K = new_key if new_key else 'YOUR_API_KEY' %}

      <div class="mb-4">
        <div class="flex items-center justify-between mb-1.5">
          <span class="text-xs font-semibold text-slate-200">🔍 Status / Credit Check Link</span>
          <button onclick="copyText('setup-status', this)" class="px-2.5 py-1 rounded-lg bg-emerald-600 text-white text-[11px] font-medium">Copy</button>
        </div>
        <pre id="setup-status" class="bg-black/40 rounded-lg p-2.5 text-[11px] sm:text-xs text-emerald-200 overflow-x-auto whitespace-pre-wrap break-all">{{ BASE_URL }}/status?key={{ K }}</pre>
      </div>

      <div class="mb-4">
        <div class="flex items-center justify-between mb-1.5">
          <span class="text-xs font-semibold text-slate-200">1️⃣ Direct Reel Download Link</span>
          <button onclick="copyText('setup-link', this)" class="px-2.5 py-1 rounded-lg bg-purple-600 text-white text-[11px] font-medium">Copy</button>
        </div>
        <pre id="setup-link" class="bg-black/40 rounded-lg p-2.5 text-[11px] sm:text-xs text-emerald-200 overflow-x-auto whitespace-pre-wrap break-all">{{ BASE_URL }}/dl/REEL_SHORTCODE?key={{ K }}</pre>
        <p class="text-[11px] text-slate-400 mt-1">REEL_SHORTCODE-এর জায়গায় আসল রিলের শর্টকোড বসান (যেমন CxYz123)</p>
      </div>

      <div class="mb-4">
        <div class="flex items-center justify-between mb-1.5">
          <span class="text-xs font-semibold text-slate-200">2️⃣ Full URL দিয়ে Direct Link</span>
          <button onclick="copyText('setup-fullurl', this)" class="px-2.5 py-1 rounded-lg bg-purple-600 text-white text-[11px] font-medium">Copy</button>
        </div>
        <pre id="setup-fullurl" class="bg-black/40 rounded-lg p-2.5 text-[11px] sm:text-xs text-emerald-200 overflow-x-auto whitespace-pre-wrap break-all">{{ BASE_URL }}/dl?url=https://www.instagram.com/reel/REEL_SHORTCODE/&key={{ K }}</pre>
      </div>

      <div>
        <div class="flex items-center justify-between mb-1.5">
          <span class="text-xs font-semibold text-slate-200">3️⃣ cURL / API JSON</span>
          <button onclick="copyText('setup-curl', this)" class="px-2.5 py-1 rounded-lg bg-purple-600 text-white text-[11px] font-medium">Copy</button>
        </div>
        <pre id="setup-curl" class="bg-black/40 rounded-lg p-2.5 text-[11px] sm:text-xs text-emerald-200 overflow-x-auto whitespace-pre-wrap break-all">curl "{{ BASE_URL }}/api/download?url=https://www.instagram.com/reel/REEL_SHORTCODE/&key={{ K }}"</pre>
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
          {% else %}bg-emerald-500/20 text-emerald-200 border border-emerald-500/30{% endif %}">{{ msg }}</div>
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
            <input type="text" name="label" placeholder="e.g. account_1" class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm placeholder-slate-500">
          </div>
          <div class="min-w-0">
            <label class="block text-xs text-slate-300 mb-1">Session ID (required)</label>
            <input type="text" name="sessionid" required placeholder="paste sessionid cookie" class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm placeholder-slate-500">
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
    new_key = session.get("new_key")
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
    session["new_key"] = raw
    flash("✅ API Key generated", "success")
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
# STATUS / CREDIT CHECK
# ============================================================
def _find_key(raw_key):
    if not raw_key:
        return None, "API key দেওয়া হয়নি। URL-এ ?key=YOUR_KEY যোগ করুন।"
    key = api_keys_col.find_one({"key_hash": hash_key(raw_key), "active": True})
    if not key:
        return None, "API key টি বৈধ নয় বা ডিলিট করা হয়েছে।"
    if key.get("expires_at") and key["expires_at"] < datetime.utcnow():
        return key, "API key-এর মেয়াদ শেষ হয়ে গেছে।"
    return key, None


@app.route("/status")
@app.route("/check")
def status_page():
    raw_key = get_api_key_from_request()
    key, err = _find_key(raw_key)

    if request.args.get("format") == "json":
        if err and not key:
            return jsonify(valid=False, error=err), 401
        info = key_status_dict(key)
        if err:
            info["expired"] = True
            info["error"] = err
        return jsonify(valid=not bool(err), key_info=info, error=err)

    if not key:
        return render_template_string(
            STATUS_HTML, error=err, note=None, info=None, key_str=None, BASE_URL=BASE_URL
        ), 401

    info = key_status_dict(key)
    note = None
    if err:
        note = err
    elif info["limit_reached"]:
        note = "আজকের ডাউনলোড লিমিট শেষ। রাত ১২টার পর আবার credit যোগ হবে।"

    return render_template_string(
        STATUS_HTML,
        error=None,
        note=note,
        info=info,
        key_str=raw_key,
        BASE_URL=BASE_URL,
    )


@app.route("/api/status")
def api_status():
    raw_key = get_api_key_from_request()
    key, err = _find_key(raw_key)
    if err and not key:
        return jsonify(valid=False, error=err), 401
    info = key_status_dict(key)
    if err:
        info["expired"] = True
        info["error"] = err
        return jsonify(valid=False, key_info=info, error=err), 401
    return jsonify(valid=True, key_info=info)


# ============================================================
# PUBLIC DOWNLOAD API
# ============================================================
def _wants_json():
    return (
        request.path.startswith("/api/")
        or request.args.get("format") == "json"
        or "application/json" in (request.headers.get("Accept") or "")
    )


def _error_response(message, code, raw_key=None):
    if _wants_json():
        return jsonify(error=message), code
    key = None
    info = None
    if raw_key:
        key = api_keys_col.find_one({"key_hash": hash_key(raw_key)})
        if key:
            info = key_status_dict(key)
    return render_template_string(
        STATUS_HTML,
        error=message,
        note=None,
        info=info,
        key_str=raw_key,
        BASE_URL=BASE_URL,
    ), code


def _process_download(redirect_to_file=True):
    raw_key = get_api_key_from_request()
    key, err = _find_key(raw_key)
    if err or not key:
        return _error_response(err or "Invalid API key", 401, raw_key)

    # URL resolve
    url = resolve_reel_url()

    # If no URL / placeholder -> show status page (works in browser)
    if not url:
        if redirect_to_file and not _wants_json():
            return redirect(url_for("status_page", key=raw_key))
        return _error_response("রিলের শর্টকোড/URL দেওয়া হয়নি। /dl/<REEL_SHORTCODE>?key=... ব্যবহার করুন।", 400, raw_key)

    # Quota check & consume
    allowed, remaining, used, limit = quota_info(key, consume=True)
    if not allowed:
        msg = f"আজকের ডেইলি লিমিট ({limit}) শেষ। রাত ১২টার পর রিসেট হবে।"
        if _wants_json():
            return jsonify(error="daily_limit_exceeded", limit=limit), 429
        return _error_response(msg, 429, raw_key)

    # Get session
    picked = list(sessions_col.aggregate([{"$sample": {"size": 1}}]))
    if not picked:
        return _error_response("Admin Panel-এ কোনো Instagram sessionid সেভ করা নেই।", 500, raw_key)

    try:
        direct = extract_direct_url(url, picked[0]["sessionid"])
        if redirect_to_file:
            return redirect(direct)
        return jsonify(success=True, download_url=direct, remaining_quota=remaining)
    except Exception as e:
        return _error_response(f"Extract failed: {e}", 500, raw_key)


@app.route("/api/download", methods=["GET", "POST"])
def api_download():
    return _process_download(redirect_to_file=False)


@app.route("/dl")
def direct_dl_query():
    # No reel/url -> status page in browser
    url = resolve_reel_url()
    if not url and not _wants_json():
        raw_key = get_api_key_from_request()
        return redirect(url_for("status_page", key=raw_key))
    return _process_download(redirect_to_file=True)


@app.route("/dl/<reel>")
def direct_dl_reel(reel):
    if reel.upper() in ("REEL_ID", "REELID", "ID"):
        raw_key = get_api_key_from_request()
        return redirect(url_for("status_page", key=raw_key))
    return _process_download(redirect_to_file=True)


def extract_direct_url(url, sessionid):
    cookie_content = (
        "# Netscape HTTP Cookie File\n"
        f".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\t{sessionid}\n"
    )
    fd, cookie_path = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(cookie_content)

        base_opts = {
            "cookiefile": cookie_path,
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "http_headers": {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/124.0.0.0 Safari/537.36"
            },
        }

        # Try normal first, then impersonate if curl_cffi available
        try:
            with yt_dlp.YoutubeDL(base_opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception:
            opts2 = dict(base_opts)
            opts2["impersonate"] = "chrome"
            with yt_dlp.YoutubeDL(opts2) as ydl:
                info = ydl.extract_info(url, download=False)

        if info.get("entries"):
            first = next((e for e in info["entries"] if e), None)
            if first:
                info = first
        return info.get("url")
    finally:
        try:
            os.unlink(cookie_path)
        except OSError:
            pass


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
