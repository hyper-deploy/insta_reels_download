import os, re, secrets, hashlib, tempfile
from datetime import datetime, timedelta
from functools import wraps
from flask import (Flask, request, jsonify, render_template_string,
                   redirect, url_for, session, flash)
from pymongo import MongoClient, ReturnDocument
from bson.objectid import ObjectId
import httpx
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
BASE_URL = os.environ.get("BASE_URL", "https://insta-reels-download-wk5j.onrender.com")

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.url_map.strict_slashes = False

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


def utc_today():
    return datetime.utcnow().strftime("%Y-%m-%d")


def quota_check_only(key):
    limit = key.get("daily_limit", 0)
    if limit == 0:
        return True, None, 0, 0
    today = utc_today()
    doc = quotas_col.find_one({"key_id": str(key["_id"]), "date": today})
    used = (doc or {}).get("count", 0)
    remaining = max(0, limit - used)
    allowed = used < limit
    return allowed, remaining, used, limit


def quota_consume(key):
    limit = key.get("daily_limit", 0)
    if limit == 0:
        return None
    today = utc_today()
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
    return max(0, limit - used)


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

    allowed, remaining, used, limit = quota_check_only(key)

    return {
        "valid": not expired,
        "expired": expired,
        "expires_at": exp.strftime("%Y-%m-%d %H:%M UTC") if exp else None,
        "permanent": exp is None,
        "days_left": days_left_int,
        "daily_limit": limit,
        "unlimited": limit == 0,
        "used_today": used,
        "remaining_today": remaining if limit > 0 else None,
        "limit_reached": (limit > 0 and not allowed),
        "resets_at": "12:00 AM Midnight",
    }


def resolve_reel_url():
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        u = (payload.get("url") or "").strip()
        if u:
            return u
        r = (payload.get("reel") or "").strip()
        if r:
            return f"https://www.instagram.com/reel/{r}/"

    url = (request.args.get("url") or "").strip()
    if url:
        if not url.startswith("http"):
            if "instagram.com" in url:
                return "https://" + url
            if url.upper() in ("REEL_ID", "REELID", "ID", "REEL_SHORTCODE", "XXXX"):
                return ""
            return f"https://www.instagram.com/reel/{url}/"
        return url

    reel = (request.args.get("reel") or "").strip()
    if reel:
        if reel.upper() in ("REEL_ID", "REELID", "ID", "REEL_SHORTCODE", "XXXX"):
            return ""
        if reel.startswith("http"):
            return reel
        if "instagram.com" in reel:
            return "https://" + reel if not reel.startswith("http") else reel
        return f"https://www.instagram.com/reel/{reel}/"
    return ""


def _find_key(raw_key):
    if not raw_key:
        return None, "API key missing. Add ?key=YOUR_API_KEY to the URL."
    key = api_keys_col.find_one({"key_hash": hash_key(raw_key), "active": True})
    if not key:
        return None, "Invalid API key or key has been deleted."
    if key.get("expires_at") and key["expires_at"] < datetime.utcnow():
        return key, "API key has expired."
    return key, None


# ============================================================
# INSTAGRAM COOKIE + EXTRACTOR
# ============================================================
def parse_instagram_cookies(raw_text):
    """Accepts raw sessionid OR full cookie string; extracts sessionid, csrftoken, ds_user_id."""
    raw_text = (raw_text or "").strip()
    cookies = {}

    if "sessionid=" in raw_text:
        for part in raw_text.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                cookies[k.strip()] = v.strip()
    else:
        # Treat as raw sessionid
        if raw_text:
            cookies["sessionid"] = raw_text

    return {
        "sessionid": cookies.get("sessionid", ""),
        "csrftoken": cookies.get("csrftoken", ""),
        "ds_user_id": cookies.get("ds_user_id", ""),
    }


def get_shortcode(url):
    m = re.search(r"instagram\.com/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else None


def shortcode_to_media_id(shortcode):
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    media_id = 0
    for ch in shortcode:
        if ch not in alphabet:
            raise ValueError("Invalid shortcode")
        media_id = media_id * 64 + alphabet.index(ch)
    return str(media_id)


def find_video_in_media(item):
    if not isinstance(item, dict):
        return None
    vv = item.get("video_versions") or []
    if vv:
        return vv[0].get("url")
    for c in item.get("carousel_media") or []:
        vv2 = c.get("video_versions") or []
        if vv2:
            return vv2[0].get("url")
    return None


def extract_via_instagram_api(shortcode, cookie_data):
    media_id = shortcode_to_media_id(shortcode)
    sid = cookie_data.get("sessionid", "")
    csrf = cookie_data.get("csrftoken", "")
    dsid = cookie_data.get("ds_user_id", "")

    cookie_header = f"sessionid={sid};"
    if csrf:
        cookie_header += f" csrftoken={csrf};"
    if dsid:
        cookie_header += f" ds_user_id={dsid};"

    # 1) Mobile private API (most reliable with sessionid from cloud IP)
    mobile_headers = {
        "User-Agent": (
            "Instagram 219.0.0.12.117 Android (26/8.0.0; 480dpi; 1080x1920; "
            "OnePlus; ONEPLUS A6003; OnePlus; qcom; en_US; 347321859)"
        ),
        "X-IG-App-ID": "936619743392459",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Cookie": cookie_header,
    }

    errors = []
    urls = [
        f"https://i.instagram.com/api/v1/media/{media_id}/info/",
        f"https://www.instagram.com/api/v1/media/{media_id}/info/",
    ]

    for api_url in urls:
        try:
            with httpx.Client(timeout=30.0, follow_redirects=True) as cli:
                resp = cli.get(api_url, headers=mobile_headers)
            if resp.status_code == 200:
                data = resp.json()
                items = data.get("items") or []
                if items:
                    vurl = find_video_in_media(items[0])
                    if vurl:
                        return vurl
                errors.append(f"{api_url}: no video in response")
            else:
                errors.append(f"{api_url}: HTTP {resp.status_code}")
        except Exception as e:
            errors.append(f"{api_url}: {e}")

    # 2) Web GraphQL / fallback page fetch
    desktop_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "X-IG-App-ID": "936619743392459",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Cookie": cookie_header,
        "Referer": f"https://www.instagram.com/reel/{shortcode}/",
    }
    try:
        with httpx.Client(timeout=30.0, follow_redirects=True) as cli:
            r = cli.get(
                f"https://www.instagram.com/reel/{shortcode}/?__a=1&__d=dis",
                headers=desktop_headers,
            )
        if r.status_code == 200:
            data = r.json()
            items = data.get("items") or []
            if items:
                vurl = find_video_in_media(items[0])
                if vurl:
                    return vurl
        errors.append(f"web fallback: HTTP {r.status_code}")
    except Exception as e:
        errors.append(f"web fallback: {e}")

    raise Exception(" | ".join(errors))


def extract_via_ytdlp(url, cookie_data):
    sid = cookie_data.get("sessionid", "")
    csrf = cookie_data.get("csrftoken", "")
    dsid = cookie_data.get("ds_user_id", "")

    lines = ["# Netscape HTTP Cookie File"]
    if dsid:
        lines.append(f".instagram.com\tTRUE\t/\tTRUE\t0\tds_user_id\t{dsid}")
    if sid:
        lines.append(f".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\t{sid}")
    if csrf:
        lines.append(f".instagram.com\tTRUE\t/\tTRUE\t0\tcsrftoken\t{csrf}")

    fd, cookie_path = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines) + "\n")

        opts = {
            "cookiefile": cookie_path,
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "impersonate": "chrome",
            "http_headers": {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                )
            },
        }

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if info.get("entries"):
            info = next((e for e in info["entries"] if e), info)

        vurl = info.get("url")
        if not vurl and info.get("formats"):
            best = max(
                info["formats"],
                key=lambda f: (f.get("height") or 0, f.get("tbr") or 0),
            )
            vurl = best.get("url")
        if not vurl:
            raise Exception("No video URL in yt-dlp response")
        return vurl
    finally:
        try:
            os.unlink(cookie_path)
        except OSError:
            pass


def extract_direct_url(url, session_doc):
    shortcode = get_shortcode(url)
    if not shortcode:
        raise Exception("Invalid Instagram reel URL")

    raw_cookie = session_doc.get("raw") or session_doc.get("sessionid") or ""
    cookie_data = parse_instagram_cookies(raw_cookie)

    if not cookie_data.get("sessionid"):
        raise Exception("Saved session has no sessionid")

    api_err = None
    try:
        return extract_via_instagram_api(shortcode, cookie_data)
    except Exception as e:
        api_err = str(e)

    try:
        return extract_via_ytdlp(url, cookie_data)
    except Exception as e:
        raise Exception(f"API failed: {api_err} || yt-dlp failed: {e}")


# ============================================================
# TEMPLATES (All English)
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
<html lang="en">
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
<html lang="en">
<head><title>API Status</title>""" + COMMON_STYLE + """</head>
<body class="min-h-screen w-full bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 text-white">
  <main class="w-full max-w-2xl mx-auto px-3 sm:px-6 py-6">

    <div class="text-center mb-5">
      <h1 class="text-xl sm:text-2xl font-bold">🔍 API Link Status & Details</h1>
      <p class="text-slate-300 text-xs mt-1">Check if the link is active, credits and expiry</p>
    </div>

    {% if error %}
      <div class="mb-4 p-4 rounded-xl bg-red-500/20 border border-red-400/40 text-red-100 text-sm break-words">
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
            <span class="px-2.5 py-1 rounded-lg bg-emerald-500/30 text-emerald-100 text-xs font-bold">✅ WORKING / ACTIVE</span>
          {% endif %}
        </div>

        <div class="space-y-2.5 text-sm">
          <div class="flex justify-between gap-3 bg-black/30 rounded-xl p-3">
            <span class="text-slate-300">📅 Expiry / Days</span>
            <span class="font-semibold text-right">
              {% if info.permanent %}
                Permanent
              {% else %}
                {{ info.expires_at }}
                <br>
                <span class="text-xs text-slate-400">
                  {% if info.expired %}Expired{% else %}{{ info.days_left }} day(s) left{% endif %}
                </span>
              {% endif %}
            </span>
          </div>

          <div class="flex justify-between gap-3 bg-black/30 rounded-xl p-3">
            <span class="text-slate-300">🎯 Daily Limit</span>
            <span class="font-semibold">
              {% if info.unlimited %}Unlimited{% else %}{{ info.daily_limit }} / day{% endif %}
            </span>
          </div>

          <div class="flex justify-between gap-3 bg-black/30 rounded-xl p-3">
            <span class="text-slate-300">🔋 Credit Remaining Today</span>
            <span class="font-semibold">
              {% if info.unlimited %}
                Unlimited
              {% else %}
                {{ info.remaining_today }} left (used: {{ info.used_today }})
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
      <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20 space-y-4">
        <div>
          <h2 class="font-semibold mb-1.5">🎬 Reel Download Link (Browser / Telegram Bot)</h2>
          <p class="text-xs text-slate-300 mb-2">Replace REEL_ID with a real reel shortcode. Add &amp;format=json for Bot/Script JSON response.</p>
          <div class="flex items-stretch gap-2">
            <code id="dl-link" class="flex-1 bg-black/50 rounded-lg p-2.5 text-[11px] font-mono text-emerald-200 break-all">{{ BASE_URL }}/?key={{ key_str }}&url=https://www.instagram.com/reel/REEL_ID/</code>
            <button onclick="copyText('dl-link', this)" class="shrink-0 px-3 py-2 rounded-lg bg-purple-600 text-white text-xs font-bold">Copy</button>
          </div>
        </div>

        <div>
          <h2 class="font-semibold mb-1.5">🔗 Details Check Link</h2>
          <div class="flex items-stretch gap-2">
            <code id="base-link" class="flex-1 bg-black/50 rounded-lg p-2.5 text-[11px] font-mono text-emerald-200 break-all">{{ BASE_URL }}/?key={{ key_str }}</code>
            <button onclick="copyText('base-link', this)" class="shrink-0 px-3 py-2 rounded-lg bg-emerald-600 text-white text-xs font-bold">Copy</button>
          </div>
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
<html lang="en">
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

    <div class="flex flex-wrap items-center justify-between gap-2 mb-5">
      <div>
        <h1 class="text-xl sm:text-2xl font-bold">API Key Manager</h1>
        <p class="text-slate-300 text-xs sm:text-sm">Generate, copy links, and delete API keys</p>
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
          <label class="block text-xs text-slate-300 mb-1">Daily Download Limit (Credit)</label>
          <input type="number" name="daily_limit" value="0" min="0" step="1" class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm">
          <p class="text-[11px] text-slate-400 mt-1">0 = Unlimited • 500 = 500/day</p>
        </div>
        <div class="flex items-end min-w-0">
          <button type="submit" class="w-full py-2.5 rounded-xl bg-gradient-to-r from-purple-600 to-pink-600 font-semibold text-sm">Generate Key</button>
        </div>
      </form>
    </div>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20 mb-5">
      <h2 class="text-base sm:text-lg font-semibold mb-3">🔑 Active API Keys (Full URLs)</h2>
      {% if keys %}
        <div class="space-y-4">
          {% for k in keys %}
          <div class="bg-black/30 rounded-xl p-3 sm:p-4 border border-white/10">
            <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-3">
              <div class="min-w-0 flex-1">
                <div class="font-mono text-xs sm:text-sm break-all text-emerald-200">
                  {{ k.get('raw_key') or k['key_preview'] }}
                </div>
                <div class="text-[11px] text-slate-400 mt-1">
                  Limit: {% if k['daily_limit'] == 0 %}Unlimited{% else %}{{ k['daily_limit'] }}/day{% endif %}
                  • {% if k['expires_at'] %}Expires {{ k['expires_at'].strftime('%Y-%m-%d') }}{% else %}Permanent{% endif %}
                </div>
              </div>
              <form method="POST" action="{{ url_for('delete_key', oid=k['_id']|string) }}" class="shrink-0">
                <button type="submit" class="w-full sm:w-auto px-3 py-1.5 rounded-lg bg-red-500/25 text-red-200 text-xs font-medium border border-red-400/30">Delete</button>
              </form>
            </div>

            {% if k.get('raw_key') %}
            <div class="space-y-2.5">
              <div>
                <div class="flex items-center justify-between mb-1">
                  <span class="text-[11px] font-semibold text-emerald-300">🔍 Status / Details URL</span>
                  <div class="flex gap-1.5">
                    <button onclick="copyText('status-url-{{ k['_id'] }}', this)" class="px-2 py-0.5 rounded bg-emerald-600 text-white text-[11px] font-medium">Copy</button>
                    <a href="{{ BASE_URL }}/?key={{ k['raw_key'] }}" target="_blank" class="px-2 py-0.5 rounded bg-purple-600 text-white text-[11px] font-medium">Open</a>
                  </div>
                </div>
                <code id="status-url-{{ k['_id'] }}" class="block bg-black/50 rounded-lg p-2 text-[11px] font-mono text-emerald-200 break-all">{{ BASE_URL }}/?key={{ k['raw_key'] }}</code>
              </div>

              <div>
                <div class="flex items-center justify-between mb-1">
                  <span class="text-[11px] font-semibold text-slate-200">🎬 Reel Download URL</span>
                  <button onclick="copyText('dl-url-{{ k['_id'] }}', this)" class="px-2 py-0.5 rounded bg-purple-600 text-white text-[11px] font-medium">Copy</button>
                </div>
                <code id="dl-url-{{ k['_id'] }}" class="block bg-black/50 rounded-lg p-2 text-[11px] font-mono text-emerald-200 break-all">{{ BASE_URL }}/?key={{ k['raw_key'] }}&url=https://www.instagram.com/reel/REEL_ID/</code>
              </div>
            </div>
            {% else %}
            <p class="text-[11px] text-amber-300">Old key: full URL not stored. Delete and generate a new key.</p>
            {% endif %}
          </div>
          {% endfor %}
        </div>
      {% else %}
        <p class="text-slate-400 text-xs sm:text-sm">No API keys yet.</p>
      {% endif %}
    </div>
  </main>
  """ + COPY_SCRIPT + """
</body>
</html>
"""

ADMIN_HTML = """
<!DOCTYPE html>
<html lang="en">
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
    <p class="text-slate-300 text-xs sm:text-sm mb-5">Paste full cookie string (csrftoken=...; ds_user_id=...; sessionid=...) or just sessionid. Stored in MongoDB.</p>

    <div class="bg-white/10 backdrop-blur-xl rounded-2xl p-4 sm:p-5 border border-white/20 mb-5">
      <h2 class="text-base sm:text-lg font-semibold mb-3">➕ Add Session / Cookie</h2>
      <form method="POST" action="{{ url_for('add_session') }}" class="space-y-3">
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div class="min-w-0">
            <label class="block text-xs text-slate-300 mb-1">Label (optional)</label>
            <input type="text" name="label" placeholder="e.g. account_1" class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm placeholder-slate-500">
          </div>
          <div class="min-w-0">
            <label class="block text-xs text-slate-300 mb-1">Session ID / Full Cookie (required)</label>
            <input type="text" name="sessionid" required placeholder="sessionid=...; csrftoken=...; ds_user_id=..." class="w-full min-w-0 px-3 py-2.5 rounded-xl bg-white/10 border border-white/20 text-white text-sm placeholder-slate-500">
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
              <div class="text-[11px] text-slate-400 font-mono break-all">{{ (s.get('raw') or s.get('sessionid',''))[:90] }}...</div>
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
# AUTH / DASHBOARD / ADMIN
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


@app.route("/dashboard")
@login_required
def dashboard():
    keys = list(api_keys_col.find().sort("created_at", -1))
    sessions_count = sessions_col.count_documents({})
    return render(DASHBOARD_HTML, "dash", keys=keys, sessions_count=sessions_count, BASE_URL=BASE_URL)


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
        "raw_key": raw,
        "key_preview": raw[:14] + "..." + raw[-4:],
        "expires_at": expires,
        "daily_limit": limit,
        "active": True,
        "created_at": datetime.utcnow(),
    })
    flash("✅ API Key generated successfully", "success")
    return redirect(url_for("dashboard"))


@app.route("/key/delete/<oid>", methods=["POST"])
@login_required
def delete_key(oid):
    try:
        oid_obj = ObjectId(oid)
        res = api_keys_col.delete_one({"_id": oid_obj})
        quotas_col.delete_many({"key_id": str(oid_obj)})
        flash("API Key deleted ✅" if res.deleted_count else "Not found", "success")
    except Exception as e:
        flash(f"Delete failed: {e}", "error")
    return redirect(url_for("dashboard"))


@app.route("/admin")
@login_required
def admin():
    sessions_list = list(sessions_col.find().sort("created_at", -1))
    return render(ADMIN_HTML, "admin", sessions=sessions_list)


@app.route("/admin/session/add", methods=["POST"])
@login_required
def add_session():
    raw = (request.form.get("sessionid") or "").strip()
    label = (request.form.get("label") or "").strip()
    if not raw:
        flash("Session ID required", "error")
        return redirect(url_for("admin"))
    parsed = parse_instagram_cookies(raw)
    if not parsed["sessionid"]:
        flash("Could not find sessionid in provided text", "error")
        return redirect(url_for("admin"))
    sessions_col.insert_one({
        "label": label,
        "raw": raw,
        "sessionid": parsed["sessionid"],
        "csrftoken": parsed["csrftoken"],
        "ds_user_id": parsed["ds_user_id"],
        "created_at": datetime.utcnow(),
    })
    flash("Session saved ✅", "success")
    return redirect(url_for("admin"))


@app.route("/admin/session/delete/<oid>", methods=["POST"])
@login_required
def delete_session(oid):
    try:
        res = sessions_col.delete_one({"_id": ObjectId(oid)})
        flash("Session deleted ✅" if res.deleted_count else "Not found", "success")
    except Exception as e:
        flash(f"Delete failed: {e}", "error")
    return redirect(url_for("admin"))


# ============================================================
# UNIVERSAL API
# ============================================================
def _wants_json():
    return (
        request.args.get("format") == "json"
        or request.path.startswith("/api/download")
        or "application/json" in (request.headers.get("Accept") or "")
    )


def _show_status(raw_key, error=None, note=None, status_code=200):
    key, err = _find_key(raw_key)
    if err and not key:
        return render_template_string(
            STATUS_HTML, error=err or error, note=note, info=None,
            key_str=raw_key, BASE_URL=BASE_URL
        ), 401
    info = key_status_dict(key)
    if err:
        error = err
    if info["limit_reached"] and not note:
        note = "Daily download limit reached. Credits reset at 12:00 AM Midnight."
    return render_template_string(
        STATUS_HTML, error=error, note=note, info=info,
        key_str=raw_key, BASE_URL=BASE_URL
    ), status_code


def _handle_universal(raw_key):
    url = resolve_reel_url()

    if not url:
        if _wants_json():
            key, err = _find_key(raw_key)
            if err and not key:
                return jsonify(valid=False, error=err), 401
            info = key_status_dict(key)
            return jsonify(valid=not bool(err), key_info=info, error=err)
        return _show_status(raw_key)

    key, err = _find_key(raw_key)
    if err or not key:
        if _wants_json():
            return jsonify(valid=False, error=err or "invalid_api_key"), 401
        return _show_status(raw_key, error=err)

    allowed, remaining, used, limit = quota_check_only(key)
    if not allowed:
        msg = f"Daily limit ({limit}) reached. Resets at 12:00 AM Midnight."
        if _wants_json():
            return jsonify(error="daily_limit_exceeded", limit=limit), 429
        return _show_status(raw_key, note=msg, status_code=429)

    picked = list(sessions_col.aggregate([{"$sample": {"size": 1}}]))
    if not picked:
        msg = "No Instagram session/cookie configured in Admin Panel."
        if _wants_json():
            return jsonify(error="no_session_configured"), 500
        return _show_status(raw_key, error=msg, status_code=500)

    try:
        direct = extract_direct_url(url, picked[0])
    except Exception as e:
        if _wants_json():
            return jsonify(success=False, error=f"extract_failed: {e}"), 500
        return _show_status(raw_key, error=f"Reel extract failed: {e}", status_code=500)

    new_remaining = quota_consume(key)
    if limit > 0:
        remaining = new_remaining

    if _wants_json():
        return jsonify(success=True, download_url=direct, remaining_quota=remaining)
    return redirect(direct)


@app.route("/")
def root():
    raw_key = get_api_key_from_request()
    if raw_key:
        return _handle_universal(raw_key)
    if not session.get("logged_in"):
        return redirect(url_for("login"))
    return redirect(url_for("dashboard"))


@app.route("/api")
@app.route("/status")
@app.route("/check")
def unified_api():
    raw_key = get_api_key_from_request()
    return _handle_universal(raw_key)


@app.route("/api/download", methods=["GET", "POST"])
def api_download():
    raw_key = get_api_key_from_request()
    key, err = _find_key(raw_key)
    if err or not key:
        return jsonify(error=err or "invalid_api_key"), 401

    url = resolve_reel_url()
    if not url:
        return jsonify(error="missing_url"), 400

    allowed, remaining, used, limit = quota_check_only(key)
    if not allowed:
        return jsonify(error="daily_limit_exceeded", limit=limit), 429

    picked = list(sessions_col.aggregate([{"$sample": {"size": 1}}]))
    if not picked:
        return jsonify(error="no_session_configured"), 500

    try:
        direct = extract_direct_url(url, picked[0])
    except Exception as e:
        return jsonify(success=False, error=f"extract_failed: {e}"), 500

    new_remaining = quota_consume(key)
    if limit > 0:
        remaining = new_remaining

    return jsonify(success=True, download_url=direct, remaining_quota=remaining)


@app.route("/dl")
@app.route("/dl/<reel>")
def direct_dl(reel=None):
    raw_key = get_api_key_from_request()
    if reel:
        return redirect(f"/?key={raw_key}&reel={reel}")
    url = request.args.get("url")
    if url:
        return redirect(f"/?key={raw_key}&url={url}")
    return _show_status(raw_key)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
