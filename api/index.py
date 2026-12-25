import re
#!/usr/bin/env python3
"""JoyGram backend — Vercel serverless (Python) + Postgres (Neon).

Same API surface as the original server.py; the frontend calls relative
/api/* endpoints. Static index.html is served by Vercel from repo root;
vercel.json rewrites /api/* and /webhook/* to this function.

Environment:
  BOT_TOKEN      Telegram bot token from BotFather (required for live)
  PUBLIC_URL     Public HTTPS URL (for webhook + app button)
  ADMIN_IDS      Comma-separated Telegram user IDs with admin rights
  DATABASE_URL   Postgres connection string (Neon via Vercel Marketplace)
  CRON_SECRET    Guards /api/cron (Vercel Cron sends it as Bearer token)
  ALLOW_DEV_AUTH 1 = accept X-Dev-User header for local testing (never in prod)
"""
import hashlib
import random
import hmac
import json
import os
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
DATABASE_URL = os.environ.get("DATABASE_URL", "")
CRON_SECRET = os.environ.get("CRON_SECRET", "")
TZ = ZoneInfo("Asia/Dhaka")
ALLOW_DEV_AUTH = os.environ.get("ALLOW_DEV_AUTH") == "1"
WEBHOOK_SECRET = hashlib.sha256(("joygram" + BOT_TOKEN).encode()).hexdigest()[:32] if BOT_TOKEN else "dev"

# দাম এমনভাবে রাখা যাতে ২০% কোম্পানি কেটে বাকি ৮০% টাস্ক-করা ইউজার পায়
PRICES = {"sub": 12, "join": 12, "view": 3, "react": 5, "bot": 36}  # bot: নিজে ঠিক করা যায়, কমপক্ষে reward 30
PLATFORM_CUT = 0.20          # কোম্পানির ভাগ ২০%
HOLD_DAYS = 5                # চ্যানেল/গ্রুপে কমপক্ষে ৫ দিন থাকতে হবে
STARS_PACKS = {50: 500, 100: 1100, 250: 3000, 500: 6500}  # Stars: কয়েন
MILESTONES = {5: 200, 20: 1000, 50: 3000, 100: 8000}  # বন্ধু সংখ্যা: বোনাস কয়েন
SPIN_PRIZES = [5, 8, 10, 12, 15, 20]  # স্পিনে ৫–২০ কয়েন
LEVELS = [(0, "Bronze"), (1000, "Silver"), (5000, "Gold"), (20000, "Platinum"), (50000, "VIP")]
WEEKLY_PRIZES = [1000, 700, 500, 300, 200, 150, 100, 100, 50, 50]  # সেরা ১০ জন
REFERRAL_BONUS = 50
DAILY_BONUS = 20

# ── ট্যাপ মাইনিং + Swap (সৎ হিসাব, প্রথম দিন থেকেই লেখা থাকে) ──
# হিসাব: ১০,০০০ Joy Coin = ১ ডলার; উত্তোলন ন্যূনতম ৫ ডলার (= ৫০,০০০ কয়েন)।
# Swap চালু হবে ২৩ ফেব্রুয়ারি ২০২৭ (ঢাকার সময় রাত ১২টা থেকে) — তার আগে বাটন বন্ধ।
MINING_TAP_REWARD = 1          # প্রতি ট্যাপে Joy Coin
MINING_ENERGY_MAX = 1000       # সর্বোচ্চ এনার্জি
MINING_REFILL_PER_SEC = 1      # প্রতি সেকেন্ডে এনার্জি রিফিল
MINING_MAX_BATCH = 50          # একবারে সর্বোচ্চ এত ট্যাপ পাঠানো যাবে
MINING_MAX_TAPS_PER_SEC = 20   # সার্ভার যাচাই: এর বেশি ট্যাপ/সেকেন্ড মানুষের পক্ষে নয়
SWAP_COINS_PER_USD = 10000     # ১০,০০০ Joy Coin = ১ ডলার
SWAP_MIN_WITHDRAW_USD = 5      # উত্তোলন ন্যূনতম ৫ ডলার
SWAP_OPEN_AT = int(datetime(2027, 3, 3, tzinfo=TZ).timestamp())
WITHDRAW_METHODS = ("bKash", "Nagad", "USDT (TON)", "Binance")

# ── অ্যাডমিন সেটিংস (DB meta টেবিলে থাকে, অ্যাডমিন প্যানেল থেকে বদলানো যায়) ──
DEFAULT_SETTINGS = {
    "daily_bonus": 5, "daily_streak_bonus": 30,
    "spin_min": 2, "spin_max": 8,
    "ref_join_bonus": 50,        # রেফারেল লিংকে এলে নতুন ইউজার পাবে
    "ref_first_task_bonus": 50,  # বন্ধুর প্রথম টাস্কে রেফারার পাবে
    "commission_pct": 10, "commission_days": 9,  # দিন সংখ্যা ইউজারকে দেখানো হয় না
    "daily_fee": 1, "hold_days": 5,
    "qty_min": 5, "qty_max": 20000,
    "promo_min_coins": 20, "promo_max_coins": 50, "promo_max_uses": 1000,
    "announcement": "",
    "rewards": {"sub": 10, "join": 10, "view": 2, "react": 3, "bot": 30},
    "margins": {"sub": 2, "join": 2, "view": 1, "react": 2, "bot": 6},
    "milestones": [[5, 200], [20, 1000], [50, 3000], [100, 8000]],
    "stars_packs": [[50, 500], [100, 1100], [250, 3000], [500, 6500]],
    "weekly_prizes": [1000, 700, 500, 300, 200, 150, 100, 100, 50, 50],
    # Adsgram বিজ্ঞাপন — block ID খালি থাকলে বিজ্ঞাপন পুরোপুরি বন্ধ
    "adsgram_reward_block_id": "67643",        # rewarded (ক্লিক করে দেখে কয়েন)
    "adsgram_interstitial_block_id": "int-67642",  # interstitial (অটো, মাঝে মাঝে)
    "ad_reward_coins": 20,                # একটা rewarded বিজ্ঞাপনে কয়েন
    "ad_daily_limit": 20,                 # দিনে সর্বোচ্চ কয়টা rewarded
    "ad_cooldown_sec": 60,                # দুই rewarded-এর মাঝে অপেক্ষা (সেকেন্ড)
    "interstitial_interval_min": 2,       # অটো বিজ্ঞাপন সর্বোচ্চ এত মিনিটে একবার
    # ট্যাপ মাইনিং + Swap — অ্যাডমিন প্যানেল থেকে সব বদলানো যায়
    "mining_enabled": 1,                  # ১=মাইনিং চালু, ০=বন্ধ
    "mining_tap_reward": 1,               # প্রতি ট্যাপে Joy Coin
    "mining_energy_max": 1000,            # সর্বোচ্চ এনার্জি
    "mining_refill_per_sec": 1,           # প্রতি সেকেন্ডে এনার্জি রিফিল
    "mining_daily_goal": 500,
    "mining_daily_cap_coins": 40000,  # দিনে সর্বোচ্চ মাইনিং কয়েন ($৪)             # আজকের ট্যাপ লক্ষ্য (দেখানোর জন্য)
    "swap_enabled": 1,                    # ১=Swap তারিখ থেকে চালু, ০=বন্ধ
    "swap_coins_per_usd": 10000,          # কত Joy Coin = ১ ডলার
    "swap_min_withdraw_usd": 5,           # উত্তোলন ন্যূনতম ডলার
    "swap_open_date": "2027-02-23",       # Swap চালুর তারিখ (ঢাকার সময়)
}
_SETTINGS_CACHE = {"at": 0, "data": None}

def get_settings():
    """DB থেকে সেটিংস (৫ সেকেন্ড ক্যাশ)। DB না থাকলে ডিফল্ট।"""
    now = time.time()
    if _SETTINGS_CACHE["data"] is not None and now - _SETTINGS_CACHE["at"] < 5:
        return _SETTINGS_CACHE["data"]
    data = json.loads(json.dumps(DEFAULT_SETTINGS))
    if DATABASE_URL:
        try:
            init_db()
            with db() as c:
                row = c.execute("SELECT value FROM meta WHERE key='settings'").fetchone()
            if row:
                saved = json.loads(row["value"])
                for k, v in saved.items():
                    # খালি Adsgram ID পুরনো সেভ থেকে ডিফল্ট মুছবে না
                    if k in ("adsgram_reward_block_id", "adsgram_interstitial_block_id") and not v:
                        continue
                    if isinstance(v, dict) and isinstance(data.get(k), dict):
                        data[k].update(v)
                    else:
                        data[k] = v
        except Exception:
            pass
    _SETTINGS_CACHE.update(at=now, data=data)
    return data

def save_settings(new):
    """যাচাই করে সেটিংস সেভ। ভুল মান বাদ/সীমার মধ্যে আনা হয়।"""
    cur = json.loads(json.dumps(get_settings()))
    def num(key, lo, hi):
        if key in new:
            try: cur[key] = max(lo, min(hi, int(new[key])))
            except (TypeError, ValueError): pass
    for k, lo, hi in [("daily_bonus",0,100000),("daily_streak_bonus",0,100000),
                      ("spin_min",0,100000),("spin_max",0,100000),
                      ("ref_join_bonus",0,100000),("ref_first_task_bonus",0,100000),
                      ("commission_pct",0,100),("commission_days",0,3650),
                      ("daily_fee",0,1000),("hold_days",0,365),
                      ("qty_min",1,20000),("qty_max",1,1000000),
                      ("promo_min_coins",0,100000),("promo_max_coins",0,100000),
                      ("promo_max_uses",1,1000000),
                      ("ad_reward_coins",0,100000),("ad_daily_limit",0,1000),
                      ("ad_cooldown_sec",0,86400),
                      ("interstitial_interval_min",0,1440),
                      ("mining_enabled",0,1),("mining_tap_reward",0,1000),
                      ("mining_energy_max",1,1000000),
                      ("mining_refill_per_sec",0,1000),
                      ("mining_daily_goal",0,1000000),
                      ("mining_daily_cap_coins",0,10000000),
                      ("swap_enabled",0,1),
                      ("swap_coins_per_usd",100,100000000),
                      ("swap_min_withdraw_usd",1,100000)]:
        num(k, lo, hi)
    if cur["spin_max"] < cur["spin_min"]: cur["spin_max"] = cur["spin_min"]
    if cur["qty_max"] < cur["qty_min"]: cur["qty_max"] = cur["qty_min"]
    if "swap_open_date" in new:
        d = str(new["swap_open_date"] or "").strip()
        try:
            datetime.strptime(d, "%Y-%m-%d")
            cur["swap_open_date"] = d
        except ValueError:
            pass
    if "announcement" in new:
        cur["announcement"] = str(new["announcement"])[:500]
    for k in ("adsgram_reward_block_id", "adsgram_interstitial_block_id"):
        if k in new:
            # Adsgram block ID: অক্ষর/সংখ্যা/ড্যাশ/আন্ডারস্কোর (যেমন int-1234)
            cur[k] = re.sub(r"[^A-Za-z0-9_-]", "", str(new[k] or ""))[:100]
    for group in ("rewards", "margins"):
        if isinstance(new.get(group), dict):
            for t in ("sub", "join", "view", "react", "bot"):
                if t in new[group]:
                    try: cur[group][t] = max(0, min(100000, int(new[group][t])))
                    except (TypeError, ValueError): pass
    def pairs(key, maxlen=20):
        if isinstance(new.get(key), list):
            out = []
            for it in new[key][:maxlen]:
                try:
                    a, b = int(it[0]), int(it[1])
                    if a > 0 and b >= 0: out.append([a, b])
                except (TypeError, ValueError, IndexError): pass
            if out: cur[key] = sorted(out)
    pairs("milestones"); pairs("stars_packs")
    if isinstance(new.get("weekly_prizes"), list):
        out = []
        for it in new["weekly_prizes"][:50]:
            try: out.append(max(0, min(1000000, int(it))))
            except (TypeError, ValueError): pass
        if out: cur["weekly_prizes"] = out
    with db() as c:
        c.execute("INSERT INTO meta(key,value) VALUES('settings',?)"
                  " ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                  (json.dumps(cur),))
    _SETTINGS_CACHE.update(at=0, data=None)
    return get_settings()

def public_settings(st=None):
    """ইউজারকে দেখানোর মতো সেটিংস — কমিশনের দিন/দৈনিক ফি গোপন থাকে।"""
    st = st or get_settings()
    out = {k: v for k, v in st.items() if k not in ("commission_days", "daily_fee")}
    out["prices"] = {t: st["rewards"][t] + st["margins"][t] for t in st["rewards"]}
    return out

def chat_id_from_link(link):
    name = link.rstrip("/").split("/")[-1].split("?")[0]
    return "@" + name if name and not name.isdigit() else name

SEED_TASKS = [
    # type, title, link, chat_id (for getChatMember verify), reward
    ("sub", "Telegram চ্যানেলে সাবস্ক্রাইব করো", "https://t.me/telegram", "@telegram", 10),
    ("bot", "@BotFather স্টার্ট করো", "https://t.me/BotFather", "", 30),
    ("view", "পোস্টটা দেখো", "https://t.me/telegram", "", 2),
    ("react", "পোস্টে রিঅ্যাকশন দাও", "https://t.me/telegram", "", 3),
    ("quiz", "কুইজ: বাংলাদেশের রাজধানী কোনটি?", "", "", 5),
]


def today_str():
    return datetime.now(TZ).strftime("%Y-%m-%d")


class _Cursor:
    """sqlite3-cursor-like wrapper over a psycopg cursor."""
    def __init__(self, cur, lastrowid=None):
        self._cur = cur
        self.rowcount = cur.rowcount
        self.lastrowid = lastrowid

    def fetchone(self):
        row = self._cur.fetchone()
        return row

    def fetchall(self):
        return self._cur.fetchall()

    def __iter__(self):
        return iter(self._cur.fetchall())


class _Conn:
    """Thin shim so the original SQLite-style code runs on Postgres:
    '?' placeholders, dict rows, INSERT OR IGNORE/REPLACE, lastrowid."""
    def __init__(self):
        import psycopg
        from psycopg.rows import dict_row
        self._conn = psycopg.connect(DATABASE_URL, row_factory=dict_row,
                                     connect_timeout=10)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *exc):
        if exc_type:
            self._conn.rollback()
        else:
            self._conn.commit()
        self._conn.close()
        return False

    def execute(self, sql, params=()):
        s = sql.strip()
        upper = s.upper()
        # SQLite -> Postgres dialect fixes
        s = s.replace("INSERT OR IGNORE INTO", "INSERT INTO")
        if upper.startswith("INSERT OR IGNORE"):
            s += " ON CONFLICT DO NOTHING"
        s = s.replace("INSERT OR REPLACE INTO promos(code,coins,max_uses)",
                      "INSERT INTO promos(code,coins,max_uses)")
        if "INSERT INTO promos" in s and "ON CONFLICT" not in s:
            s += (" ON CONFLICT (code) DO UPDATE SET coins=EXCLUDED.coins,"
                  " max_uses=EXCLUDED.max_uses")
        s = s.replace("max(0,done-1)", "GREATEST(0,done-1)")
        s = s.replace("CAST(id AS TEXT) LIKE ?", "CAST(id AS TEXT) LIKE %s")
        s = s.replace("?", "%s")
        # psycopg3: literal % in LIKE patterns from params is fine; SQL has none
        want_id = bool(re.match(r"INSERT INTO (campaigns|tasks|history)\b", s)) \
            and "RETURNING" not in s.upper()
        if want_id:
            s += " RETURNING id"
        cur = self._conn.cursor()
        cur.execute(s, tuple(params))
        lastrowid = None
        if want_id:
            row = cur.fetchone()
            lastrowid = row["id"] if row else None
        return _Cursor(cur, lastrowid)

    def executemany(self, sql, rows):
        for r in rows:
            self.execute(sql, r)


def db():
    return _Conn()


_INIT_DONE = False


def init_db():
    global _INIT_DONE
    if _INIT_DONE or not DATABASE_URL:
        return
    with db() as c:
        for stmt in [
            """CREATE TABLE IF NOT EXISTS users(
              id BIGINT PRIMARY KEY, name TEXT, username TEXT,
              balance BIGINT NOT NULL DEFAULT 0, earned BIGINT NOT NULL DEFAULT 0,
              spent BIGINT NOT NULL DEFAULT 0, referrer BIGINT,
              last_daily TEXT DEFAULT '', streak INTEGER NOT NULL DEFAULT 0,
              banned INTEGER NOT NULL DEFAULT 0, created BIGINT,
              last_fee TEXT DEFAULT '', last_spin TEXT DEFAULT '')""",
            """CREATE TABLE IF NOT EXISTS tasks(
              id SERIAL PRIMARY KEY, type TEXT, title TEXT,
              link TEXT, chat_id TEXT, reward INTEGER, active INTEGER DEFAULT 1,
              campaign_id INTEGER)""",
            """CREATE TABLE IF NOT EXISTS completions(
              user_id BIGINT, task_id INTEGER, at BIGINT,
              hold_until BIGINT DEFAULT 0, clawed INTEGER DEFAULT 0,
              PRIMARY KEY(user_id, task_id))""",
            """CREATE TABLE IF NOT EXISTS campaigns(
              id SERIAL PRIMARY KEY, owner BIGINT, type TEXT,
              link TEXT, chat_id TEXT, qty INTEGER, done INTEGER DEFAULT 0,
              price BIGINT, status TEXT DEFAULT 'pending', created BIGINT,
              unit_price BIGINT DEFAULT 0, unit_reward BIGINT DEFAULT 0)""",
            "CREATE TABLE IF NOT EXISTS weekly_payouts(week TEXT PRIMARY KEY, at BIGINT)",
            """CREATE TABLE IF NOT EXISTS promos(
              code TEXT PRIMARY KEY, coins INTEGER, max_uses INTEGER DEFAULT 100,
              used INTEGER DEFAULT 0, active INTEGER DEFAULT 1)""",
            """CREATE TABLE IF NOT EXISTS promo_redemptions(
              user_id BIGINT, code TEXT, PRIMARY KEY(user_id, code))""",
            """CREATE TABLE IF NOT EXISTS milestone_claims(
              user_id BIGINT, milestone INTEGER, PRIMARY KEY(user_id, milestone))""",
            """CREATE TABLE IF NOT EXISTS payments(
              charge_id TEXT PRIMARY KEY, user_id BIGINT, stars INTEGER,
              coins INTEGER, at BIGINT)""",
            """CREATE TABLE IF NOT EXISTS history(
              id SERIAL PRIMARY KEY, user_id BIGINT,
              text TEXT, amount BIGINT, at BIGINT)""",
            "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)",
            """CREATE TABLE IF NOT EXISTS ad_rewards(
              id SERIAL PRIMARY KEY, user_id BIGINT,
              coins INTEGER, day TEXT, at BIGINT)""",
            "CREATE INDEX IF NOT EXISTS ad_rewards_user_day"
            " ON ad_rewards(user_id, day)",
            "ALTER TABLE history ADD COLUMN IF NOT EXISTS type TEXT DEFAULT ''",
            # মাইনিং/Swap — পুরনো ডেটা অক্ষত রেখে শুধু নতুন কলাম/টেবিল যোগ
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mining_energy"
            " INTEGER NOT NULL DEFAULT 1000",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mining_energy_at"
            " BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mining_taps"
            " BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mining_last_tap_ms"
            " BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS usd_cents"
            " BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mining_today"
            " BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mining_today_date"
            " TEXT DEFAULT ''",
            """CREATE TABLE IF NOT EXISTS swaps(
              id SERIAL PRIMARY KEY, user_id BIGINT, coins BIGINT,
              usd_cents BIGINT, rate_coins_per_usd BIGINT, at BIGINT)""",
            """CREATE TABLE IF NOT EXISTS withdrawals(
              id SERIAL PRIMARY KEY, user_id BIGINT, usd_cents BIGINT,
              method TEXT, address TEXT, status TEXT DEFAULT 'pending',
              at BIGINT, processed_at BIGINT DEFAULT 0)""",
            "CREATE INDEX IF NOT EXISTS swaps_user ON swaps(user_id, at)",
            "CREATE INDEX IF NOT EXISTS withdrawals_user"
            " ON withdrawals(user_id, at)",
            "CREATE INDEX IF NOT EXISTS withdrawals_status"
            " ON withdrawals(status, at)",
        ]:
            c.execute(stmt)
        c.execute("INSERT INTO promos(code,coins,max_uses) VALUES('JOY50',50,1000)"
                  " ON CONFLICT (code) DO NOTHING")
        if c.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 0:
            c.executemany(
                "INSERT INTO tasks(type,title,link,chat_id,reward) VALUES(?,?,?,?,?)",
                SEED_TASKS,
            )
    _INIT_DONE = True


def tg_api(method, payload=None):
    if not BOT_TOKEN:
        return {"ok": False, "description": "BOT_TOKEN not set"}
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
        data=json.dumps(payload or {}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except Exception as e:  # noqa: BLE001 - report to caller
        return {"ok": False, "description": str(e)}


def validate_init_data(init_data):
    """Verify Telegram WebApp initData HMAC. Returns user dict or None."""
    if not init_data or not BOT_TOKEN:
        return None
    pairs = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", "")
    check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None
    if time.time() - int(pairs.get("auth_date", 0)) > 86400:
        return None
    try:
        user = json.loads(pairs.get("user", "{}"))
    except json.JSONDecodeError:
        return None
    user["_start_param"] = pairs.get("start_param", "")
    return user


def get_or_create_user(tg_user):
    uid = int(tg_user["id"])
    name = (tg_user.get("first_name", "") + " " + tg_user.get("last_name", "")).strip()
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if row:
            if name and (row["name"] != name or row["username"] != tg_user.get("username", "")):
                c.execute("UPDATE users SET name=?,username=? WHERE id=?",
                          (name, tg_user.get("username", ""), uid))
                row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            return dict(row), False
        referrer = None
        sp = str(tg_user.get("_start_param", ""))
        if sp.startswith("ref_") and sp[4:].isdigit() and int(sp[4:]) != uid:
            cand = int(sp[4:])
            if c.execute("SELECT 1 AS n FROM users WHERE id=?", (cand,)).fetchone():
                referrer = cand
        c.execute(
            "INSERT INTO users(id,name,username,balance,referrer,created) VALUES(?,?,?,?,?,?)",
            (uid, name, tg_user.get("username", ""), 0, referrer, int(time.time())),
        )
        user = dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
    # রেফারেল লিংকে এলে নতুন ইউজার সঙ্গে সঙ্গে জয়েন বোনাস পাবে (সার্ভার থেকে)
    if referrer:
        bonus = get_settings()["ref_join_bonus"]
        if bonus > 0:
            credit(uid, bonus, "রেফারেল জয়েন বোনাস")
            user["balance"] += bonus; user["earned"] += bonus
            tg_api("sendMessage", {"chat_id": uid, "text":
                   f"🎁 রেফারেল বোনাস 🪙 {bonus} Joy Coin তোমার ব্যালান্সে যোগ হয়েছে!"})
        tg_api("sendMessage", {"chat_id": referrer, "text":
               f"🎉 তোমার রেফারেল লিংকে {name or 'একজন বন্ধু'} যোগ দিয়েছে!"})
    return user, True

def credit(uid, amount, text, type=""):
    with db() as c:
        if amount >= 0:
            c.execute(
                "UPDATE users SET balance=balance+?, earned=earned+? WHERE id=?",
                (amount, amount, uid),
            )
        else:
            cur = c.execute(
                "UPDATE users SET balance=balance+?, spent=spent+? WHERE id=? AND balance>=?",
                (amount, -amount, uid, -amount),
            )
            if cur.rowcount == 0:
                return False
        c.execute(
            "INSERT INTO history(user_id,text,amount,at,type) VALUES(?,?,?,?,?)",
            (uid, text, amount, int(time.time()), type),
        )
    return True


def swap_open_at(st=None):
    """অ্যাডমিন সেটিংসের তারিখ (ঢাকার সময় রাত ১২টা) থেকে timestamp।"""
    st = st or get_settings()
    try:
        d = datetime.strptime(str(st.get("swap_open_date") or "2027-02-23"),
                              "%Y-%m-%d").replace(tzinfo=TZ)
        return int(d.timestamp())
    except ValueError:
        return SWAP_OPEN_AT


def mining_energy_now(user, st=None, now=None):
    """সার্ভারের সময় অনুযায়ী বর্তমান এনার্জি (রিফিলসহ)।"""
    st = st or get_settings()
    energy_max = int(st["mining_energy_max"])
    now = int(now if now is not None else time.time())
    stored = user.get("mining_energy")
    stored = energy_max if stored is None else int(stored)
    since = int(user.get("mining_energy_at") or 0)
    if since <= 0 or now <= since:
        return max(0, min(energy_max, stored))
    return max(0, min(energy_max,
                      stored + (now - since)
                      * int(st["mining_refill_per_sec"])))


def mining_state(user, st=None):
    """মাইনিং + Swap + ওয়ালেটের সার্ভার-সত্য অবস্থা (ফ্রন্টএন্ডে পাঠানোর জন্য)।"""
    st = st or get_settings()
    now = int(time.time())
    usd_cents = int(user.get("usd_cents") or 0)
    open_at = swap_open_at(st)
    rate = max(1, int(st["swap_coins_per_usd"]))
    return {
        "enabled": bool(st["mining_enabled"]),
        "energy": mining_energy_now(user, st, now),
        "energy_max": int(st["mining_energy_max"]),
        "refill_per_sec": int(st["mining_refill_per_sec"]),
        "tap_reward": int(st["mining_tap_reward"]),
        "taps_total": int(user.get("mining_taps") or 0),
        "taps_today": (int(user.get("mining_today") or 0)
                       if user.get("mining_today_date") == today_str()
                       else 0),
        "daily_goal": int(st["mining_daily_goal"]),
        "usd_cents": usd_cents,
        "usd_balance": usd_cents / 100,
        "coin_usd_value": int(user.get("balance") or 0) / rate,
        "coins_per_usd": rate,
        "min_withdraw_usd": int(st["swap_min_withdraw_usd"]),
        "swap_open_at": open_at,
        "swap_open_date": st.get("swap_open_date") or "2027-02-23",
        "swap_open": bool(st["swap_enabled"]) and now >= open_at,
        "server_time": now,
    }


def verify_task(user_id, task):
    """Real verification where Telegram allows it."""
    if task["type"] in ("sub", "join") and task["chat_id"]:
        res = tg_api("getChatMember", {"chat_id": task["chat_id"], "user_id": user_id})
        if not res.get("ok"):
            return True, ""  # বট অ্যাডমিন না থাকলেও কয়েন দেওয়া হবে (সতর্কতা টাস্ক দেওয়ার সময়)
        status = res["result"].get("status")
        if status in ("member", "administrator", "creator", "restricted"):
            return True, ""
        return False, "আগে সাবস্ক্রাইব/যোগ দিয়ে তারপর যাচাই করো"
    # view/react/bot/boost/quiz: no Bot API proof exists; accept claim.
    # Anti-abuse: one completion per user per task (DB primary key) + admin review.
    return True, ""


def level_of(earned):
    name, nxt = LEVELS[0][1], None
    for need, label in LEVELS:
        if earned >= need:
            name = label
        elif nxt is None:
            nxt = need
    return {"level": name, "next_at": nxt}


def weekly_payout():
    """প্রতি সপ্তাহে একবার সেরা ১০ জনকে অটো পুরস্কার (সোমবার, ঢাকার সময়)।"""
    now = datetime.now(TZ)
    week = now.strftime("%Y-W%U")
    with db() as c:
        done = c.execute("SELECT 1 AS n FROM weekly_payouts WHERE week=?",
                         (week,)).fetchone()
        if done or now.weekday() != 0:  # সোমবার নয় / হয়ে গেছে
            return
        prizes = get_settings()["weekly_prizes"]
        top = [dict(r) for r in c.execute(
            "SELECT id FROM users WHERE banned=0 ORDER BY earned DESC LIMIT ?",
            (len(prizes),))]
        c.execute("INSERT INTO weekly_payouts(week,at) VALUES(?,?)"
                  " ON CONFLICT (week) DO NOTHING", (week, int(time.time())))
    for i, u in enumerate(top):
        credit(u["id"], prizes[i],
               f"সাপ্তাহিক লিডারবোর্ড পুরস্কার (#{i+1})")
        tg_api("sendMessage", {"chat_id": u["id"], "text":
               f"🏆 অভিনন্দন! সাপ্তাহিক লিডারবোর্ডে #{i+1} হয়ে "
               f"🪙 {prizes[i]} কয়েন পেয়েছো!"})


REWARDS = {"sub": 10, "join": 10, "view": 2, "react": 3, "bot": 30}
def admin_id():
    return next(iter(ADMIN_IDS), None)


def credit_admin(amount, text):
    """কোম্পানির সব আয় (প্রমোশনের ভাগ, দৈনিক ১ কয়েন) অ্যাডমিন অ্যাকাউন্টে।"""
    aid = admin_id()
    if aid and amount > 0:
        get_or_create_user({"id": aid, "first_name": "Admin"})
        credit(aid, amount, text)


def daily_fee_job():
    """প্রতিদিন সব ইউজারের ব্যালান্স থেকে ফি কেটে অ্যাডমিন অ্যাকাউন্টে।"""
    fee = get_settings()["daily_fee"]
    if fee <= 0:
        return
    today = today_str()
    aid = admin_id()
    with db() as c:
        rows = [r["id"] for r in c.execute(
            "SELECT id FROM users WHERE banned=0 AND balance>=?"
            " AND (last_fee IS NULL OR last_fee!=?) AND id!=?",
            (fee, today, aid or -1))]
        for uid in rows:
            c.execute("UPDATE users SET balance=balance-?,last_fee=? WHERE id=?",
                      (fee, today, uid))
            c.execute("INSERT INTO history(user_id,text,amount,at) VALUES(?,?,?,?)",
                      (uid, "দৈনিক ফি", -fee, int(time.time())))
    if rows:
        credit_admin(len(rows) * fee, f"দৈনিক ফি ({len(rows)} ইউজার × {fee} কয়েন)")

def reward_for(ctype):
    """যেমন ১০০ সাবস্ক্রাইবার: কেনা ইউজারের কাটা ১২০০, টাস্ক-করা ইউজাররা পাবে ১০০০,
    মাঝখানের ২০০ কোম্পানির লাভ।"""
    return get_settings()["rewards"][ctype]


def clawback(user_id, task, reason):
    """৫ দিনের আগে লিভ নিলে কয়েন ফেরত নেওয়া + অটো মেসেজ।"""
    with db() as c:
        row = c.execute(
            "SELECT clawed,hold_until FROM completions WHERE user_id=? AND task_id=?",
            (user_id, task["id"])).fetchone()
        if not row or row["clawed"] or int(time.time()) >= (row["hold_until"] or 0):
            return False
        c.execute("UPDATE completions SET clawed=1 WHERE user_id=? AND task_id=?",
                  (user_id, task["id"]))
        c.execute("UPDATE users SET balance=balance-?, earned=earned-? WHERE id=?",
                  (task["reward"], task["reward"], user_id))
        c.execute("INSERT INTO history(user_id,text,amount,at) VALUES(?,?,?,?)",
                  (user_id, "আগেভাগে লিভ — কয়েন ফেরত", -task["reward"], int(time.time())))
        owner = None
        if task.get("campaign_id"):
            c.execute("UPDATE campaigns SET done=max(0,done-1) WHERE id=?",
                      (task["campaign_id"],))
            row2 = c.execute("SELECT owner FROM campaigns WHERE id=?",
                             (task["campaign_id"],)).fetchone()
            owner = row2["owner"] if row2 else None
        bal_row = c.execute("SELECT balance FROM users WHERE id=?", (user_id,)).fetchone()
        new_bal = bal_row["balance"] if bal_row else 0
    # ফেরত আনা কয়েনের অর্ধেক অ্যাডমিন, অর্ধেক কাজ-দেওয়া ইউজার
    half = task["reward"] // 2
    credit_admin(half, "লিভ ফেরতের ভাগ")
    if owner and task["reward"] - half > 0:
        credit(owner, task["reward"] - half, "লিভ ফেরত (তোমার টাস্ক)")
    if new_bal < 0 and owner:
        loss = task["reward"]
        comp = max(1, round(loss * 0.2))
        tg_api("sendMessage", {"chat_id": admin_id(), "text":
               f"⚠️ লিভ ফেরতের ঘটনা: ইউজার {user_id} আগেভাগে লিভ নিয়েছে, "
               f"তার ব্যালান্স এখন {new_bal} (ঋণ)। কাজ-দেওয়া ইউজার {owner}-এর "
               f"লস 🪙 {loss}। ক্ষতিপূরণ হিসেবে ২০% = 🪙 {comp} দিতে চাইলে "
               f"অ্যাডমিন প্যানেল থেকে তাকে ট্রান্সফার করো।"})
    hold = get_settings()["hold_days"]
    tg_api("sendMessage", {"chat_id": user_id, "text":
           f"⚠️ তুমি {hold} দিন পূর্ণ হওয়ার আগেই চ্যানেল/গ্রুপ ছেড়ে দিয়েছ, "
           f"তাই 🪙 {task['reward']} কয়েন কেটে নেওয়া হলো।\n"
           f"আবার জয়েন করে {hold} দিন থাকলে কয়েন ফেরত পাবে।"})
    return True


def leave_checker():
    """যাচাই: ৫ দিনের মধ্যে থাকা ইউজার এখনো চ্যানেলে আছে কিনা।"""
    if not BOT_TOKEN:
        return
    now = int(time.time())
    with db() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT x.user_id, t.* FROM completions x JOIN tasks t ON t.id=x.task_id
               WHERE x.clawed=0 AND x.hold_until>? AND t.chat_id!=''
               AND t.type IN ('sub','join') LIMIT 200""", (now,))]
    for task in rows:
        res = tg_api("getChatMember", {"chat_id": task["chat_id"],
                                       "user_id": task["user_id"]})
        if res.get("ok") and res["result"].get("status") in ("left", "kicked"):
            clawback(task["user_id"], task, "periodic")


def run_periodic(force=False):
    """Serverless-এ ব্যাকগ্রাউন্ড থ্রেড নেই: ঘণ্টায় একবার (meta টেবিলে
    থ্রটল) দৈনিক ফি + লিভ-চেক + সাপ্তাহিক পুরস্কার চালানো হয় —
    /api/me হিটে অথবা Vercel Cron থেকে /api/cron-এ।"""
    if not DATABASE_URL:
        return
    init_db()
    now = int(time.time())
    with db() as c:
        row = c.execute("SELECT value FROM meta WHERE key='periodic_at'").fetchone()
        last = int(row["value"]) if row else 0
        if not force and now - last < 3600:
            return
        c.execute("INSERT INTO meta(key,value) VALUES('periodic_at',?)"
                  " ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                  (str(now),))
    for job in (daily_fee_job, leave_checker, weekly_payout):
        try:
            job()
        except Exception:  # noqa: BLE001 - একটা ফেল করলে বাকিগুলো চলবে
            pass


class handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False, default=lambda o: int(o)).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Init-Data, X-Dev-User")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_json({})

    def auth_user(self):
        init_data = self.headers.get("X-Init-Data", "")
        tg_user = validate_init_data(init_data)
        if tg_user is None and ALLOW_DEV_AUTH and self.headers.get("X-Dev-User"):
            tg_user = {"id": int(self.headers["X-Dev-User"]), "first_name": "Dev"}
        if tg_user is None:
            return None
        user, _ = get_or_create_user(tg_user)
        if user["banned"] and user["id"] in ADMIN_IDS:
            with db() as c:
                c.execute("UPDATE users SET banned=0 WHERE id=?", (user["id"],))
            user["banned"] = 0
        if user["banned"]:
            return None
        # দৈনিক ১ কয়েন ফি (আজ না কাটা হলে এখনই)
        today = today_str()
        fee = get_settings()["daily_fee"]
        if (fee > 0 and user["id"] not in ADMIN_IDS
                and user.get("last_fee") != today and user["balance"] >= fee):
            with db() as c:
                c.execute("UPDATE users SET balance=balance-?,last_fee=? WHERE id=?",
                          (fee, today, user["id"]))
                c.execute("INSERT INTO history(user_id,text,amount,at) VALUES(?,?,?,?)",
                          (user["id"], "দৈনিক ফি", -fee, int(time.time())))
            credit_admin(fee, "দৈনিক ফি")
            user["balance"] -= fee
        return user

    def read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/health":
            me = tg_api("getMe") if BOT_TOKEN else {"ok": False}
            return self.send_json({"ok": True,
                                   "bot": me.get("result", {}).get("username"),
                                   "db": "configured" if DATABASE_URL else "not configured"})
        if path == "/api/cron":
            return self.handle_cron()
        if not DATABASE_URL:
            return self.send_json({"ok": False, "error": "database not configured"}, 503)
        init_db()
        user = self.auth_user()
        if not user:
            return self.send_json({"ok": False, "error": "unauthorized"}, 401)
        with db() as c:
            if path == "/api/balance":
                return self.send_json({"ok": True, "balance": user["balance"],
                                       "earned": user["earned"]})
            if path == "/api/mining":
                swaps = [dict(r) for r in c.execute(
                    "SELECT coins,usd_cents,at FROM swaps WHERE user_id=?"
                    " ORDER BY id DESC LIMIT 20", (user["id"],))]
                wds = [dict(r) for r in c.execute(
                    "SELECT id,usd_cents,method,address,status,at"
                    " FROM withdrawals WHERE user_id=?"
                    " ORDER BY id DESC LIMIT 20", (user["id"],))]
                return self.send_json({"ok": True,
                                       "balance": user["balance"],
                                       "earned": user["earned"],
                                       "mining": mining_state(user),
                                       "swaps": swaps, "withdrawals": wds})
            if path == "/api/mining/leaderboard":
                rows = [dict(r) for r in c.execute(
                    "SELECT name,mining_taps FROM users"
                    " WHERE mining_taps>0 ORDER BY mining_taps DESC LIMIT 20")]
                return self.send_json({"ok": True, "miners": rows})
            if path == "/api/me":
                run_periodic()
                hist = [dict(r) for r in c.execute(
                    "SELECT text,amount,at FROM history WHERE user_id=? ORDER BY id DESC LIMIT 40",
                    (user["id"],))]
                refs = c.execute("SELECT COUNT(*) AS n FROM users WHERE referrer=?",
                                 (user["id"],)).fetchone()["n"]
                done_tasks = c.execute(
                    "SELECT COUNT(*) AS n FROM completions WHERE user_id=?",
                    (user["id"],)).fetchone()["n"]
                camps = c.execute("SELECT COUNT(*) AS n FROM campaigns WHERE owner=?",
                                  (user["id"],)).fetchone()["n"]
                achievements = [
                    {"name": "প্রথম টাস্ক", "done": done_tasks >= 1},
                    {"name": "১০০ টাস্ক", "done": done_tasks >= 100},
                    {"name": "প্রথম প্রমোশন", "done": camps >= 1},
                    {"name": "১০ বন্ধু", "done": refs >= 10},
                    {"name": "১০,০০০ কয়েন আয়", "done": user["earned"] >= 10000},
                ]
                friends = [dict(r) for r in c.execute(
                    """SELECT id,name,username,created,earned FROM users
                       WHERE referrer=? ORDER BY created DESC LIMIT 200""",
                    (user["id"],))]
                ref_earned = c.execute(
                    """SELECT COALESCE(SUM(amount),0) AS n FROM history
                       WHERE user_id=? AND amount>0 AND text LIKE 'রেফারেল%'""",
                    (user["id"],)).fetchone()["n"]
                claimed = [r["milestone"] for r in c.execute(
                    "SELECT milestone FROM milestone_claims WHERE user_id=?",
                    (user["id"],))]
                ad_used = c.execute(
                    "SELECT COUNT(*) AS n FROM ad_rewards"
                    " WHERE user_id=? AND day=?",
                    (user["id"], today_str())).fetchone()["n"]
                ad_limit = get_settings()["ad_daily_limit"]
                return self.send_json({"ok": True, "user": user, "history": hist,
                                       "referrals": refs, "friends": friends,
                                       "ref_earned": int(ref_earned),
                                       "claimed_milestones": claimed,
                                       "ad": {"used_today": ad_used,
                                              "remaining": max(0, ad_limit - ad_used)},
                                       "tasks_done": done_tasks,
                                       "mining": mining_state(user),
                                       "campaigns_count": camps,
                                       "settings": public_settings(),
                                       "level": level_of(user["earned"]),
                                       "achievements": achievements,
                                       "is_admin": user["id"] in ADMIN_IDS})
            if path == "/api/tasks":
                rows = [dict(r) for r in c.execute(
                    """SELECT t.*, EXISTS(SELECT 1 FROM completions x
                       WHERE x.user_id=? AND x.task_id=t.id) AS done
                       FROM tasks t WHERE t.active=1 ORDER BY t.id DESC""",
                    (user["id"],))]
                return self.send_json({"ok": True, "tasks": rows})
            if path == "/api/campaigns":
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM campaigns WHERE owner=? ORDER BY id DESC", (user["id"],))]
                return self.send_json({"ok": True, "campaigns": rows,
                                       "prices": public_settings()["prices"]})
            if path == "/api/settings":
                return self.send_json({"ok": True, "settings": public_settings()})
            if path == "/api/friends":
                rows = [dict(r) for r in c.execute(
                    """SELECT id,name,username,created,earned FROM users
                       WHERE referrer=? ORDER BY created DESC LIMIT 200""",
                    (user["id"],))]
                return self.send_json({"ok": True, "friends": rows,
                                       "referrals": len(rows)})
            if path == "/api/stats":
                today = int(time.time()) - 86400
                return self.send_json({"ok": True,
                    "users": c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"],
                    "tasks_today": c.execute(
                        "SELECT COUNT(*) AS n FROM completions WHERE at>?",
                        (today,)).fetchone()["n"],
                    "active_campaigns": c.execute(
                        "SELECT COUNT(*) AS n FROM campaigns WHERE status='active'"
                    ).fetchone()["n"]})
            if path == "/api/leaderboard":
                rows = [dict(r) for r in c.execute(
                    "SELECT name,earned FROM users ORDER BY earned DESC LIMIT 20")]
                return self.send_json({"ok": True, "leaders": rows})
            if path == "/api/admin" and user["id"] in ADMIN_IDS:
                today = int(time.time()) - 86400
                by_status = {r["status"]: r["n"] for r in c.execute(
                    "SELECT status, COUNT(*) AS n FROM campaigns GROUP BY status")}
                stats = {
                    "users": c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"],
                    "coins": c.execute("SELECT COALESCE(SUM(balance),0) AS n FROM users").fetchone()["n"],
                    "stars": c.execute("SELECT COALESCE(SUM(stars),0) AS n FROM payments").fetchone()["n"],
                    "campaigns": c.execute("SELECT COUNT(*) AS n FROM campaigns").fetchone()["n"],
                    "campaigns_by_status": by_status,
                    "tasks": c.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"],
                    "tasks_active": c.execute(
                        "SELECT COUNT(*) AS n FROM tasks WHERE active=1").fetchone()["n"],
                    "completions": c.execute(
                        "SELECT COUNT(*) AS n FROM completions").fetchone()["n"],
                    "completions_today": c.execute(
                        "SELECT COUNT(*) AS n FROM completions WHERE at>?",
                        (today,)).fetchone()["n"],
                    "ad_today": c.execute(
                        "SELECT COUNT(*) AS n FROM ad_rewards WHERE day=?",
                        (today_str(),)).fetchone()["n"],
                    "ad_coins_today": c.execute(
                        "SELECT COALESCE(SUM(coins),0) AS n FROM ad_rewards"
                        " WHERE day=?", (today_str(),)).fetchone()["n"],
                    "pending": [dict(r) for r in c.execute(
                        "SELECT * FROM campaigns WHERE status='pending' ORDER BY id")],
                    "pending_withdrawals": c.execute(
                        "SELECT COUNT(*) AS n FROM withdrawals"
                        " WHERE status='pending'").fetchone()["n"],
                    "usd_liability_cents": int(c.execute(
                        "SELECT COALESCE(SUM(usd_cents),0) AS n FROM users"
                    ).fetchone()["n"]) + int(c.execute(
                        "SELECT COALESCE(SUM(usd_cents),0) AS n"
                        " FROM withdrawals WHERE status='pending'"
                    ).fetchone()["n"]),
                    "mining_taps": int(c.execute(
                        "SELECT COALESCE(SUM(mining_taps),0) AS n FROM users"
                    ).fetchone()["n"]),
                }
                campaigns = [dict(r) for r in c.execute(
                    """SELECT cp.*, u.name AS owner_name, u.username AS owner_username
                       FROM campaigns cp LEFT JOIN users u ON u.id=cp.owner
                       ORDER BY cp.id DESC LIMIT 200""")]
                tasks = [dict(r) for r in c.execute(
                    """SELECT t.*, (SELECT COUNT(*) FROM completions x
                       WHERE x.task_id=t.id) AS completions
                       FROM tasks t ORDER BY t.id DESC LIMIT 200""")]
                users = [dict(r) for r in c.execute(
                    """SELECT id,name,username,balance,earned,spent,banned,created,referrer
                       FROM users ORDER BY created DESC LIMIT 50""")]
                payments = [dict(r) for r in c.execute(
                    """SELECT p.*, u.name AS user_name FROM payments p
                       LEFT JOIN users u ON u.id=p.user_id
                       ORDER BY p.at DESC LIMIT 50""")]
                promos = [dict(r) for r in c.execute(
                    "SELECT * FROM promos ORDER BY code")]
                withdrawals = [dict(r) for r in c.execute(
                    """SELECT w.*, u.name AS user_name,
                              u.username AS user_username
                       FROM withdrawals w
                       LEFT JOIN users u ON u.id=w.user_id
                       ORDER BY w.id DESC LIMIT 100""")]
                return self.send_json({"ok": True, "stats": stats,
                                       "campaigns": campaigns, "tasks": tasks,
                                       "users": users, "payments": payments,
                                       "promos": promos,
                                       "withdrawals": withdrawals,
                                       "settings": get_settings()})
            if path == "/api/admin/users" and user["id"] in ADMIN_IDS:
                q = "%" + urllib.parse.parse_qs(
                    urllib.parse.urlparse(self.path).query).get("q", [""])[0] + "%"
                rows = [dict(r) for r in c.execute(
                    """SELECT id,name,username,balance,earned,spent,banned,created,referrer FROM users
                       WHERE name LIKE ? OR username LIKE ? OR CAST(id AS TEXT) LIKE ?
                       ORDER BY earned DESC LIMIT 30""", (q, q, q))]
                return self.send_json({"ok": True, "users": rows})
        return self.send_json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/cron":
            return self.handle_cron()
        if not DATABASE_URL:
            return self.send_json({"ok": False, "error": "database not configured"}, 503)
        init_db()
        if path == f"/webhook/{WEBHOOK_SECRET}":
            return self.handle_webhook(self.read_json())
        user = self.auth_user()
        if not user:
            return self.send_json({"ok": False, "error": "unauthorized"}, 401)
        data = self.read_json()
        uid = user["id"]

        if path == "/api/mining/tap":
            # ব্যাচ ট্যাপ: ফ্রন্টএন্ড জমিয়ে পাঠায়, সার্ভার এনার্জি + গতি যাচাই করে।
            try:
                taps = int(data.get("taps", 0))
            except (TypeError, ValueError):
                taps = 0
            if taps < 1 or taps > MINING_MAX_BATCH:
                return self.send_json({"ok": False,
                    "error": f"একবারে ১–{MINING_MAX_BATCH} ট্যাপ পাঠানো যাবে"})
            st = get_settings()
            if not st["mining_enabled"] or int(st["mining_tap_reward"]) <= 0:
                return self.send_json({"ok": False,
                                       "error": "মাইনিং এখন বন্ধ আছে"})
            now = time.time(); now_s = int(now); now_ms = int(now * 1000)
            with db() as c:
                row = c.execute("SELECT * FROM users WHERE id=? FOR UPDATE",
                                (uid,)).fetchone()
                if not row:
                    return self.send_json({"ok": False, "error": "unauthorized"}, 401)
                row = dict(row)
                energy = mining_energy_now(row, st, now_s)
                last_ms = int(row.get("mining_last_tap_ms") or 0)
                if last_ms and now_ms - last_ms < 400:
                    return self.send_json({"ok": False, "wait_ms": 400,
                        "energy": energy, "balance": row["balance"],
                        "mining": mining_state(row, st),
                        "error": "একটু ধীরে ট্যাপ করো"})
                # গত ব্যাচের পর থেকে মানুষের পক্ষে সম্ভব সর্বোচ্চ ট্যাপ
                if last_ms:
                    allowed = int((now_ms - last_ms) / 1000
                                  * MINING_MAX_TAPS_PER_SEC) + 10
                else:
                    allowed = MINING_MAX_BATCH
                today0 = today_str()
                mined_today = (int(row.get("mining_today") or 0)
                               if row.get("mining_today_date") == today0 else 0)
                cap_left = max(0, int(st.get("mining_daily_cap_coins", 40000))
                               - mined_today * int(st["mining_tap_reward"]))
                accepted = min(taps, energy, allowed, MINING_MAX_BATCH,
                               cap_left // max(1, int(st["mining_tap_reward"])))
                if accepted <= 0:
                    return self.send_json({"ok": False, "accepted": 0,
                        "energy": energy, "balance": row["balance"],
                        "mining": mining_state(row, st),
                        "error": ("আজকের মাইনিং সীমা শেষ — কাল আবার" if cap_left<=0 else "এনার্জি শেষ — একটু অপেক্ষা করো, প্রতি সেকেন্ডে রিফিল হচ্ছে")})
                gain = accepted * int(st["mining_tap_reward"])
                today = today_str()
                taps_today = (int(row.get("mining_today") or 0) + accepted
                              if row.get("mining_today_date") == today
                              else accepted)
                c.execute(
                    "UPDATE users SET balance=balance+?, earned=earned+?,"
                    " mining_energy=?, mining_energy_at=?,"
                    " mining_taps=mining_taps+?, mining_last_tap_ms=?,"
                    " mining_today=?, mining_today_date=? WHERE id=?",
                    (gain, gain, energy - accepted, now_s, accepted,
                     now_ms, taps_today, today, uid))
                # ইতিহাসে দিনে একটাই মাইনিং সারি (আজকেরটা বাড়তে থাকে)
                hist = c.execute(
                    "SELECT id,at FROM history WHERE user_id=? AND type='mining'"
                    " ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
                same_day = (hist and datetime.fromtimestamp(
                    hist["at"], TZ).strftime("%Y-%m-%d") == today_str())
                if same_day:
                    c.execute("UPDATE history SET amount=amount+?, at=?"
                              " WHERE id=?", (gain, now_s, hist["id"]))
                else:
                    c.execute("INSERT INTO history(user_id,text,amount,at,type)"
                              " VALUES(?,?,?,?,?)",
                              (uid, "⛏️ ট্যাপ মাইনিং", gain, now_s, "mining"))
                fresh = dict(c.execute("SELECT * FROM users WHERE id=?",
                                       (uid,)).fetchone())
            return self.send_json({"ok": True, "accepted": accepted,
                                   "gain": gain, "balance": fresh["balance"],
                                   "earned": fresh["earned"],
                                   "mining": mining_state(fresh, st)})

        if path == "/api/swap":
            # Joy Coin → ডলার ব্যালান্স। চালুর তারিখের আগে পুরোপুরি বন্ধ।
            st = get_settings()
            open_at = swap_open_at(st)
            if not st["swap_enabled"] or int(time.time()) < open_at:
                return self.send_json({"ok": False,
                    "swap_open_at": open_at,
                    "error": "সোয়াপ চালু হবে ২৩ ফেব্রুয়ারি ২০২৭"})
            try:
                coins = int(data.get("coins", 0))
            except (TypeError, ValueError):
                coins = 0
            rate = max(100, int(st["swap_coins_per_usd"]))
            step = max(1, rate // 100)  # ১ সেন্টের সমান কয়েন (ভগ্নাংশ হারাবে না)
            if coins < step or coins % step != 0:
                return self.send_json({"ok": False,
                    "error": f"কমপক্ষে {step} কয়েন, {step}-এর গুণিতকে "
                             f"সোয়াপ করো ({rate} Joy Coin = ১ ডলার)"})
            usd_cents = coins * 100 // rate
            now_s = int(time.time())
            with db() as c:
                row = c.execute("SELECT * FROM users WHERE id=? FOR UPDATE",
                                (uid,)).fetchone()
                if not row or int(row["balance"]) < coins:
                    return self.send_json({"ok": False,
                                           "error": "ব্যালান্স কম আছে"})
                c.execute("UPDATE users SET balance=balance-?,"
                          " usd_cents=usd_cents+? WHERE id=?",
                          (coins, usd_cents, uid))
                c.execute("INSERT INTO swaps(user_id,coins,usd_cents,"
                          "rate_coins_per_usd,at) VALUES(?,?,?,?,?)",
                          (uid, coins, usd_cents, rate, now_s))
                c.execute("INSERT INTO history(user_id,text,amount,at,type)"
                          " VALUES(?,?,?,?,?)",
                          (uid, f"🔄 Swap: {coins} Joy Coin → "
                                f"${usd_cents/100:.2f}", -coins, now_s, "swap"))
                fresh = dict(c.execute("SELECT * FROM users WHERE id=?",
                                       (uid,)).fetchone())
            return self.send_json({"ok": True, "coins": coins,
                                   "usd_cents": usd_cents,
                                   "balance": fresh["balance"],
                                   "mining": mining_state(fresh, st)})

        if path == "/api/withdraw":
            # ডলার ব্যালান্স থেকে উত্তোলনের আবেদন (Swap চালুর পর থেকে)।
            st = get_settings()
            open_at = swap_open_at(st)
            if not st["swap_enabled"] or int(time.time()) < open_at:
                return self.send_json({"ok": False,
                    "swap_open_at": open_at,
                    "error": "উত্তোলন চালু হবে ২৩ ফেব্রুয়ারি ২০২৭"})
            try:
                usd_cents = int(round(float(data.get("amount_usd", 0)) * 100))
            except (TypeError, ValueError):
                usd_cents = 0
            method = str(data.get("method", "")).strip()
            address = str(data.get("address", "")).strip()
            min_usd = int(st["swap_min_withdraw_usd"])
            if usd_cents < min_usd * 100:
                return self.send_json({"ok": False,
                    "error": f"উত্তোলন ন্যূনতম {min_usd} ডলার"})
            if method not in WITHDRAW_METHODS:
                return self.send_json({"ok": False,
                    "error": "উত্তোলনের মাধ্যম বেছে নাও"})
            if len(address) < 5 or len(address) > 200:
                return self.send_json({"ok": False,
                    "error": "সঠিক নম্বর/অ্যাড্রেস দাও"})
            now_s = int(time.time())
            with db() as c:
                row = c.execute("SELECT * FROM users WHERE id=? FOR UPDATE",
                                (uid,)).fetchone()
                if not row or int(row.get("usd_cents") or 0) < usd_cents:
                    return self.send_json({"ok": False,
                        "error": "ডলার ব্যালান্স কম আছে — আগে Swap করো"})
                c.execute("UPDATE users SET usd_cents=usd_cents-? WHERE id=?",
                          (usd_cents, uid))
                c.execute(
                    "INSERT INTO withdrawals(user_id,usd_cents,method,"
                    "address,status,at) VALUES(?,?,?,?,?,?)",
                    (uid, usd_cents, method, address, "pending", now_s))
                # একই ইউজারের আবেদন row-lock-এ সিরিয়াল, তাই MAX(id) নিরাপদ
                wid_row = c.execute(
                    "SELECT MAX(id) AS id FROM withdrawals WHERE user_id=?",
                    (uid,)).fetchone()
                wid = wid_row["id"] if wid_row else None
                c.execute("INSERT INTO history(user_id,text,amount,at,type)"
                          " VALUES(?,?,?,?,?)",
                          (uid, f"💸 উত্তোলনের আবেদন ${usd_cents/100:.2f}"
                                f" ({method})", 0, now_s, "withdraw"))
                fresh = dict(c.execute("SELECT * FROM users WHERE id=?",
                                       (uid,)).fetchone())
            for adm in ADMIN_IDS:  # মালিককে জানানো
                tg_api("sendMessage", {"chat_id": adm, "text":
                       f"💸 উত্তোলনের আবেদন #{wid}: ${usd_cents/100:.2f} "
                       f"({method})\nইউজার ID {uid}\nঅ্যাড্রেস: {address}"})
            return self.send_json({"ok": True, "withdrawal_id": wid,
                                   "usd_cents": usd_cents, "status": "pending",
                                   "balance": fresh["balance"],
                                   "mining": mining_state(fresh, st)})

        if path == "/api/daily":
            today = today_str()
            if user["last_daily"] == today:
                return self.send_json({"ok": False, "error": "আজকের বোনাস নেওয়া হয়েছে"})
            yesterday = (datetime.now(TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
            streak = user["streak"] + 1 if user["last_daily"] == yesterday else 1
            st = get_settings()
            bonus = st["daily_streak_bonus"] if streak >= 7 else st["daily_bonus"]
            with db() as c:
                c.execute("UPDATE users SET last_daily=?, streak=? WHERE id=?",
                          (today, streak, uid))
            credit(uid, bonus, f"দৈনিক বোনাস (দিন {streak})")
            return self.send_json({"ok": True, "bonus": bonus, "streak": streak})

        if path == "/api/tasks/complete":
            task_id = int(data.get("task_id", 0))
            with db() as c:
                task = c.execute("SELECT * FROM tasks WHERE id=? AND active=1",
                                 (task_id,)).fetchone()
                if not task:
                    return self.send_json({"ok": False, "error": "টাস্ক পাওয়া যায়নি"}, 404)
                if c.execute("SELECT 1 FROM completions WHERE user_id=? AND task_id=?",
                             (uid, task_id)).fetchone():
                    return self.send_json({"ok": False, "error": "এই টাস্ক আগেই শেষ করেছো"})
                task = dict(task)
                if task.get("campaign_id"):
                    camp = c.execute("SELECT * FROM campaigns WHERE id=?",
                                     (task["campaign_id"],)).fetchone()
                    if camp and camp["owner"] == uid:
                        return self.send_json({"ok": False,
                            "error": "নিজের প্রমোশনের টাস্ক নিজে করা যাবে না"})
                    if camp and (camp["status"] != "active" or camp["done"] >= camp["qty"]):
                        return self.send_json({"ok": False, "error": "এই প্রমোশন শেষ/থামানো"})
            ok, err = verify_task(uid, task)
            if not ok:
                return self.send_json({"ok": False, "error": err})
            st = get_settings()
            with db() as c:
                hold = int(time.time()) + st["hold_days"] * 86400 if task["type"] in ("sub", "join") else 0
                cur = c.execute("INSERT OR IGNORE INTO completions(user_id,task_id,at,hold_until)"
                                " VALUES(?,?,?,?)", (uid, task_id, int(time.time()), hold))
                if cur.rowcount == 0:
                    return self.send_json({"ok": False, "error": "এই টাস্ক আগেই শেষ করেছো"})
                if task.get("campaign_id"):
                    c.execute("UPDATE campaigns SET done=done+1 WHERE id=?",
                              (task["campaign_id"],))
                    camp = c.execute("SELECT * FROM campaigns WHERE id=?",
                                     (task["campaign_id"],)).fetchone()
                    if camp and camp["done"] >= camp["qty"]:
                        c.execute("UPDATE campaigns SET status='done' WHERE id=?",
                                  (camp["id"],))
                        c.execute("UPDATE tasks SET active=0 WHERE id=?", (task_id,))
            credit(uid, task["reward"], "টাস্ক: " + task["title"])
            # প্রথম টাস্ক হলে রেফারার তার বোনাস পাবে
            with db() as c:
                cnt = c.execute("SELECT COUNT(*) AS n FROM completions WHERE user_id=?",
                                (uid,)).fetchone()["n"]
            if cnt == 1 and user.get("referrer") and st["ref_first_task_bonus"] > 0:
                credit(user["referrer"], st["ref_first_task_bonus"],
                       "রেফারেল বোনাস (বন্ধুর প্রথম টাস্ক)")
                tg_api("sendMessage", {"chat_id": user["referrer"], "text":
                       f"🎉 তোমার বন্ধু প্রথম টাস্ক শেষ করেছে — বোনাস 🪙 "
                       f"{st['ref_first_task_bonus']} Joy Coin পেয়েছো!"})
            # রেফারেল কমিশন — শুধু বন্ধু যোগ দেওয়ার প্রথম কয়েক দিন (দিন সংখ্যা গোপন)
            if (user.get("referrer") and st["commission_pct"] > 0
                    and int(time.time()) - (user.get("created") or 0)
                    <= st["commission_days"] * 86400):
                commission = max(1, task["reward"] * st["commission_pct"] // 100)
                credit(user["referrer"], commission,
                       f"রেফারেল কমিশন {st['commission_pct']}%")
            note = (f"কমপক্ষে {st['hold_days']} দিন চ্যানেল/গ্রুপে থাকতে হবে, নইলে কয়েন ফেরত নেওয়া হবে"
                    if task["type"] in ("sub", "join") else "")
            return self.send_json({"ok": True, "reward": task["reward"], "note": note})

        if path == "/api/campaigns":
            ctype = data.get("type", "")
            link = str(data.get("link", "")).strip()
            qty = int(data.get("qty", 0))
            st = get_settings()
            if (ctype not in st["rewards"] or qty < st["qty_min"] or qty > st["qty_max"]
                    or not link.startswith("https://t.me/")):
                return self.send_json({"ok": False,
                    "error": f"তথ্য ঠিকমতো দাও (পরিমাণ {st['qty_min']}–{st['qty_max']})"})
            # সব প্রমোশনেই নিজে ঠিক করা যায়: কমপক্ষে যেটা দেওয়া তার কম নয়, বেশি দেওয়া যাবে
            unit_reward = int(data.get("reward", st["rewards"][ctype]))
            if unit_reward < st["rewards"][ctype]:
                return self.send_json({"ok": False,
                    "error": f"কমপক্ষে {st['rewards'][ctype]} কয়েন দিতে হবে, বেশি দেওয়া যাবে"})
            margin = st["margins"][ctype]  # কোম্পানির ভাগ
            unit_price = unit_reward + margin
            total = unit_price * qty
            chat_id = chat_id_from_link(link)
            if not credit(uid, -total, f"ক্যাম্পেইন: {ctype} x{qty}"):
                return self.send_json({"ok": False, "error": "ব্যালান্স কম আছে"})
            credit_admin(margin * qty, f"প্রমোশনের ভাগ: {ctype} x{qty}")
            with db() as c:
                cur = c.execute(
                    "INSERT INTO campaigns(owner,type,link,chat_id,qty,price,created,unit_price,unit_reward,status)"
                    " VALUES(?,?,?,?,?,?,?,?,?,'active')",
                    (uid, ctype, link, chat_id, qty, total, int(time.time()),
                     unit_price, unit_reward))
                camp_id = cur.lastrowid
                titles = {"sub": "চ্যানেলে সাবস্ক্রাইব করো", "join": "গ্রুপে যোগ দাও",
                          "view": "পোস্টটা দেখো", "react": "পোস্টে রিঅ্যাকশন দাও",
                          "bot": "বট স্টার্ট করো"}
                c.execute("INSERT INTO tasks(type,title,link,chat_id,reward,campaign_id)"
                          " VALUES(?,?,?,?,?,?)",
                          (ctype, titles.get(ctype, "টাস্ক") + f" ({link})", link,
                           chat_id, unit_reward, camp_id))
            return self.send_json({"ok": True, "campaign_id": camp_id,
                                   "status": "active",
                                   "note": "টাস্ক চালু হয়ে গেছে"})

        if path == "/api/campaigns/action":
            camp_id = int(data.get("campaign_id", 0))
            action = data.get("action", "")
            with db() as c:
                camp = c.execute("SELECT * FROM campaigns WHERE id=? AND owner=?",
                                 (camp_id, uid)).fetchone()
                if not camp:
                    return self.send_json({"ok": False, "error": "ক্যাম্পেইন পাওয়া যায়নি"}, 404)
                camp = dict(camp)
                if action == "pause" and camp["status"] in ("active", "paused"):
                    new = "paused" if camp["status"] == "active" else "active"
                    c.execute("UPDATE campaigns SET status=? WHERE id=?", (new, camp_id))
                    c.execute("UPDATE tasks SET active=? WHERE campaign_id=?",
                              (1 if new == "active" else 0, camp_id))
                elif action == "cancel" and camp["status"] not in ("done", "cancelled", "rejected"):
                    remaining = max(0, camp["qty"] - camp["done"])
                    refund = remaining * (camp.get("unit_price") or PRICES[camp["type"]])
                    margin_back = remaining * get_settings()["margins"].get(camp["type"], 0)
                    c.execute("UPDATE campaigns SET status='cancelled' WHERE id=?", (camp_id,))
                    c.execute("UPDATE tasks SET active=0 WHERE campaign_id=?", (camp_id,))
                    if refund > 0:
                        credit(uid, refund, "ক্যাম্পেইন বাতিল ফেরত")
                    if margin_back > 0 and admin_id():
                        with db() as c2:
                            c2.execute("UPDATE users SET balance=balance-? WHERE id=?",
                                       (margin_back, admin_id()))
                            c2.execute("INSERT INTO history(user_id,text,amount,at)"
                                       " VALUES(?,?,?,?)",
                                       (admin_id(), "বাতিল ক্যাম্পেইনের ভাগ ফেরত",
                                        -margin_back, int(time.time())))
                    return self.send_json({"ok": True, "refund": refund})
            return self.send_json({"ok": True})

        if path == "/api/admin/approve" and uid in ADMIN_IDS:
            camp_id = int(data.get("campaign_id", 0))
            with db() as c:
                camp = c.execute("SELECT * FROM campaigns WHERE id=? AND status='pending'",
                                 (camp_id,)).fetchone()
                if not camp:
                    return self.send_json({"ok": False, "error": "pending ক্যাম্পেইন নেই"}, 404)
                camp = dict(camp)
                c.execute("UPDATE campaigns SET status='active' WHERE id=?", (camp_id,))
                reward = camp.get("unit_reward") or reward_for(camp["type"])
                titles = {"sub": "চ্যানেলে সাবস্ক্রাইব করো", "join": "গ্রুপে যোগ দাও",
                          "view": "পোস্টটা দেখো", "react": "পোস্টে রিঅ্যাকশন দাও",
                          "bot": "বট স্টার্ট করো"}
                title = titles.get(camp["type"], "টাস্ক") + f" ({camp['link']})"
                existing = c.execute("SELECT id FROM tasks WHERE campaign_id=?",
                                     (camp_id,)).fetchone()
                if existing:
                    c.execute("UPDATE tasks SET active=1,title=?,link=?,chat_id=?,reward=?"
                              " WHERE id=?",
                              (title, camp["link"], camp["chat_id"], reward, existing["id"]))
                else:
                    c.execute(
                        "INSERT INTO tasks(type,title,link,chat_id,reward,campaign_id)"
                        " VALUES(?,?,?,?,?,?)",
                        (camp["type"], title, camp["link"], camp["chat_id"], reward, camp_id))
                ids = [r["id"] for r in c.execute(
                    "SELECT id FROM users WHERE banned=0 AND id!=? LIMIT 500",
                    (camp["owner"],))]
            for i in ids:  # নতুন টাস্কের নোটিফিকেশন
                tg_api("sendMessage", {"chat_id": i, "text":
                       f"🆕 নতুন টাস্ক এসেছে! 🪙 {reward} কয়েন আয় করো — অ্যাপ খুলে দেখো।"})
            return self.send_json({"ok": True, "notified": len(ids)})

        if path == "/api/ad/reward":
            # Adsgram rewarded বিজ্ঞাপন শেষ হলে ফ্রন্টএন্ড এখানে ডাকে।
            # সুরক্ষা: দৈনিক সীমা + cooldown সার্ভারেই যাচাই হয়।
            # (ভবিষ্যতে Adsgram server callback verification যোগ করা যাবে।)
            st = get_settings()
            if not st["adsgram_reward_block_id"]:
                return self.send_json({"ok": False,
                    "error": "বিজ্ঞাপন এখনো চালু হয়নি"})
            coins = st["ad_reward_coins"]
            limit = st["ad_daily_limit"]
            if coins <= 0 or limit <= 0:
                return self.send_json({"ok": False,
                    "error": "বিজ্ঞাপন এখনো চালু হয়নি"})
            now = int(time.time())
            today = today_str()
            with db() as c:
                used = c.execute(
                    "SELECT COUNT(*) AS n, MAX(at) AS last FROM ad_rewards"
                    " WHERE user_id=? AND day=?", (uid, today)).fetchone()
                used_today = used["n"]
                if used_today >= limit:
                    return self.send_json({"ok": False, "remaining": 0,
                        "error": "আজকের বিজ্ঞাপনের সীমা শেষ, কাল আবার এসো"})
                last = used["last"] or 0
                wait = st["ad_cooldown_sec"] - (now - last)
                if last and wait > 0:
                    return self.send_json({"ok": False,
                        "remaining": limit - used_today, "wait_sec": wait,
                        "error": f"একটু অপেক্ষা করো — {wait} সেকেন্ড পর আবার"})
                c.execute("INSERT INTO ad_rewards(user_id,coins,day,at)"
                          " VALUES(?,?,?,?)", (uid, coins, today, now))
                c.execute("UPDATE users SET balance=balance+?,"
                          " earned=earned+? WHERE id=?", (coins, coins, uid))
                c.execute("INSERT INTO history(user_id,text,amount,at,type)"
                          " VALUES(?,?,?,?,?)",
                          (uid, "📺 বিজ্ঞাপন দেখার পুরস্কার", coins, now, "ad"))
                balance = c.execute("SELECT balance FROM users WHERE id=?",
                                    (uid,)).fetchone()["balance"]
            return self.send_json({"ok": True, "reward": coins,
                                   "balance": balance,
                                   "used_today": used_today + 1,
                                   "remaining": limit - used_today - 1})

        if path == "/api/spin":
            today = today_str()
            if user.get("last_spin") == today:
                return self.send_json({"ok": False, "error": "আজকের স্পিন শেষ, কাল আবার এসো"})
            st = get_settings()
            lo, hi = st["spin_min"], st["spin_max"]
            prizes = sorted({lo, lo + (hi-lo)//5, lo + 2*(hi-lo)//5,
                             lo + 3*(hi-lo)//5, lo + 4*(hi-lo)//5, hi})
            weights = [35, 28, 18, 10, 6, 3][:len(prizes)]
            prize = random.choices(prizes, weights=weights)[0]
            with db() as c:
                c.execute("UPDATE users SET last_spin=? WHERE id=?", (today, uid))
            credit(uid, prize, "লাকি স্পিন")
            return self.send_json({"ok": True, "prize": prize})

        if path == "/api/promo/redeem":
            code = str(data.get("code", "")).strip().upper()
            with db() as c:
                promo = c.execute("SELECT * FROM promos WHERE code=? AND active=1",
                                  (code,)).fetchone()
                if not promo:
                    return self.send_json({"ok": False, "error": "কোডটা ঠিক নয়"})
                if promo["used"] >= promo["max_uses"]:
                    return self.send_json({"ok": False, "error": "কোডের সীমা শেষ"})
                fresh = c.execute(
                    "INSERT OR IGNORE INTO promo_redemptions(user_id,code) VALUES(?,?)",
                    (uid, code)).rowcount
                if not fresh:
                    return self.send_json({"ok": False, "error": "এই কোড আগেই নিয়েছো"})
                c.execute("UPDATE promos SET used=used+1 WHERE code=?", (code,))
            credit(uid, promo["coins"], f"প্রোমো কোড {code}")
            return self.send_json({"ok": True, "coins": promo["coins"]})

        if path == "/api/milestones/claim":
            with db() as c:
                refs = c.execute("SELECT COUNT(*) AS n FROM users WHERE referrer=?",
                                 (uid,)).fetchone()["n"]
                claimed = {r["milestone"] for r in c.execute(
                    "SELECT milestone FROM milestone_claims WHERE user_id=?", (uid,))}
                total = 0
                milestones = {int(a): int(b) for a, b in get_settings()["milestones"]}
                for need, bonus in sorted(milestones.items()):
                    if refs >= need and need not in claimed:
                        c.execute("INSERT INTO milestone_claims(user_id,milestone)"
                                  " VALUES(?,?)", (uid, need))
                        total += bonus
            if total:
                credit(uid, total, "ইনভাইট মাইলস্টোন বোনাস")
            return self.send_json({"ok": True, "refs": refs, "bonus": total,
                                   "milestones": milestones})

        if path == "/api/stars/invoice":
            stars = int(data.get("stars", 0))
            packs = {int(a): int(b) for a, b in get_settings()["stars_packs"]}
            if stars not in packs:
                return self.send_json({"ok": False, "error": "প্যাকেজ পাওয়া যায়নি"})
            coins = packs[stars]
            res = tg_api("createInvoiceLink", {
                "title": f"{coins} কয়েন", "description": "JoyGram কয়েন প্যাকেজ",
                "payload": f"coins:{uid}:{coins}", "currency": "XTR",
                "prices": [{"label": f"{coins} কয়েন", "amount": stars}]})
            if not res.get("ok"):
                return self.send_json({"ok": False, "error": "ইনভয়েস বানানো যায়নি"})
            return self.send_json({"ok": True, "invoice_link": res["result"],
                                   "coins": coins, "stars": stars})

        if path == "/api/verify-channel":
            uname = str(data.get("username", "")).strip()
            if not re.match(r"^@[A-Za-z0-9_]{4,}$", uname):
                return self.send_json({"ok": False, "error": "সঠিক ইউজারনেম দাও — যেমন @yourchannel"})
            chat = tg_api("getChat", {"chat_id": uname})
            if not chat.get("ok"):
                return self.send_json({"ok": False,
                    "error": "চ্যানেল পাওয়া যাচ্ছে না — @joygrom_bot-কে আগে অ্যাডমিন করো"})
            me = tg_api("getMe")
            bot_id = (me.get("result") or {}).get("id")
            member = tg_api("getChatMember", {"chat_id": uname, "user_id": bot_id})
            status = (member.get("result") or {}).get("status")
            if status not in ("administrator", "creator"):
                return self.send_json({"ok": False,
                    "error": "বট এখনো ওই চ্যানেলের অ্যাডমিন নয় — অ্যাডমিন করে আবার চেষ্টা করো"})
            return self.send_json({"ok": True, "channel": uname,
                                   "title": (chat.get("result") or {}).get("title", uname)})

        if uid in ADMIN_IDS and path.startswith("/api/admin/"):
            if path == "/api/admin/withdrawal":
                wid = int(data.get("id", 0))
                action = data.get("action", "")
                if action not in ("paid", "reject"):
                    return self.send_json({"ok": False, "error": "ভুল অ্যাকশন"})
                now_s = int(time.time())
                with db() as c:
                    w = c.execute("SELECT * FROM withdrawals WHERE id=?"
                                  " FOR UPDATE", (wid,)).fetchone()
                    if not w or w["status"] != "pending":
                        return self.send_json({"ok": False,
                            "error": "অপেক্ষমাণ আবেদন পাওয়া যায়নি"})
                    w = dict(w)
                    if action == "paid":
                        c.execute("UPDATE withdrawals SET status='paid',"
                                  " processed_at=? WHERE id=?", (now_s, wid))
                        note = (f"✅ তোমার উত্তোলন ${w['usd_cents']/100:.2f} "
                                f"({w['method']}) পাঠানো হয়েছে।")
                    else:
                        c.execute("UPDATE withdrawals SET status='rejected',"
                                  " processed_at=? WHERE id=?", (now_s, wid))
                        c.execute("UPDATE users SET usd_cents=usd_cents+?"
                                  " WHERE id=?", (w["usd_cents"], w["user_id"]))
                        note = (f"↩️ তোমার উত্তোলনের আবেদন "
                                f"${w['usd_cents']/100:.2f} ফেরত দেওয়া হয়েছে — "
                                f"ডলার ব্যালান্সে ফিরে গেছে। সাপোর্টে মেসেজ করো।")
                tg_api("sendMessage", {"chat_id": w["user_id"], "text": note})
                return self.send_json({"ok": True, "id": wid,
                                       "status": "paid" if action == "paid"
                                       else "rejected"})
            if path == "/api/admin/settings":
                return self.send_json({"ok": True, "settings": save_settings(data)})
            if path == "/api/admin/campaign":
                return self.admin_campaign(data)
            if path == "/api/admin/task":
                return self.admin_task(data)
            if path == "/api/admin/ban":
                target = int(data.get("user_id", 0))
                banned = 1 if data.get("banned", True) else 0
                with db() as c:
                    c.execute("UPDATE users SET banned=? WHERE id=?", (banned, target))
                return self.send_json({"ok": True, "user_id": target, "banned": banned})
            if path == "/api/admin/adjust":
                target = int(data.get("user_id", 0))
                amount = int(data.get("amount", 0))
                if amount >= 0:
                    credit(target, amount, "অ্যাডমিন যোগ করেছে")
                else:
                    with db() as c:
                        c.execute("UPDATE users SET balance=balance+? WHERE id=?",
                                  (amount, target))
                        c.execute("INSERT INTO history(user_id,text,amount,at) VALUES(?,?,?,?)",
                                  (target, "অ্যাডমিন কেটেছে", amount, int(time.time())))
                return self.send_json({"ok": True})
            if path == "/api/admin/transfer":
                target = int(data.get("user_id", 0))
                amount = int(data.get("amount", 0))
                if amount <= 0 or not target:
                    return self.send_json({"ok": False, "error": "ইউজার আর পরিমাণ দাও"})
                if not credit(uid, -amount, f"ট্রান্সফার → {target}"):
                    return self.send_json({"ok": False,
                        "error": "অ্যাডমিন ব্যালান্সে যথেষ্ট কয়েন নেই"})
                credit(target, amount, "অ্যাডমিন থেকে ট্রান্সফার")
                tg_api("sendMessage", {"chat_id": target, "text":
                       f"🎁 অ্যাডমিন তোমাকে 🪙 {amount} কয়েন পাঠিয়েছে!"})
                return self.send_json({"ok": True})
            if path == "/api/admin/broadcast":
                text = str(data.get("text", "")).strip()
                if not text:
                    return self.send_json({"ok": False, "error": "মেসেজ লেখো"})
                with db() as c:
                    ids = [r["id"] for r in c.execute(
                        "SELECT id FROM users WHERE banned=0 ORDER BY id LIMIT 500")]
                    total_users = c.execute(
                        "SELECT COUNT(*) AS n FROM users WHERE banned=0").fetchone()["n"]
                sent = sum(1 for i in ids
                           if tg_api("sendMessage", {"chat_id": i, "text": text}).get("ok"))
                return self.send_json({"ok": True, "sent": sent, "total": total_users,
                                       "truncated": total_users > len(ids)})
            if path == "/api/admin/promo":
                code = str(data.get("code", "")).strip().upper()
                action = data.get("action", "create")
                if action in ("toggle", "delete"):
                    with db() as c:
                        if action == "delete":
                            c.execute("DELETE FROM promos WHERE code=?", (code,))
                        else:
                            c.execute("UPDATE promos SET active=1-active WHERE code=?",
                                      (code,))
                    return self.send_json({"ok": True, "code": code})
                st = get_settings()
                coins = int(data.get("coins", 0))
                max_uses = int(data.get("max_uses", 100))
                if not code or coins < st["promo_min_coins"] or coins > st["promo_max_coins"]:
                    return self.send_json({"ok": False,
                        "error": f"প্রোমো কোডে {st['promo_min_coins']}–{st['promo_max_coins']} কয়েন দেওয়া যাবে"})
                max_uses = max(1, min(max_uses, st["promo_max_uses"]))
                with db() as c:
                    c.execute("INSERT OR REPLACE INTO promos(code,coins,max_uses)"
                              " VALUES(?,?,?)", (code, coins, max_uses))
                    c.execute("UPDATE promos SET active=1 WHERE code=?", (code,))
                return self.send_json({"ok": True, "code": code})
            if path == "/api/admin/reject":
                camp_id = int(data.get("campaign_id", 0))
                with db() as c:
                    camp = c.execute(
                        "SELECT * FROM campaigns WHERE id=? AND status='pending'",
                        (camp_id,)).fetchone()
                    if not camp:
                        return self.send_json({"ok": False, "error": "pending ক্যাম্পেইন নেই"}, 404)
                    c.execute("UPDATE campaigns SET status='rejected' WHERE id=?", (camp_id,))
                    c.execute("UPDATE tasks SET active=0 WHERE campaign_id=?", (camp_id,))
                credit(camp["owner"], camp["price"], "ক্যাম্পেইন বাতিল — ফেরত")
                margin_back = camp["qty"] * get_settings()["margins"].get(camp["type"], 0)
                if margin_back > 0 and admin_id():
                    with db() as c:
                        c.execute("UPDATE users SET balance=balance-? WHERE id=?",
                                  (margin_back, admin_id()))
                        c.execute("INSERT INTO history(user_id,text,amount,at) VALUES(?,?,?,?)",
                                  (admin_id(), "বাতিল ক্যাম্পেইনের ভাগ ফেরত",
                                   -margin_back, int(time.time())))
                return self.send_json({"ok": True, "refund": camp["price"]})

        return self.send_json({"ok": False, "error": "not found"}, 404)

    def admin_campaign(self, data):
        """অ্যাডমিন: যেকোনো ক্যাম্পেইন pause/resume/cancel/edit/delete।"""
        camp_id = int(data.get("campaign_id", 0))
        action = data.get("action", "")
        st = get_settings()
        with db() as c:
            camp = c.execute("SELECT * FROM campaigns WHERE id=?", (camp_id,)).fetchone()
            if not camp:
                return self.send_json({"ok": False, "error": "ক্যাম্পেইন পাওয়া যায়নি"}, 404)
            camp = dict(camp)
            if action in ("pause", "resume"):
                new = "paused" if action == "pause" else "active"
                if camp["status"] in ("done", "cancelled", "rejected"):
                    return self.send_json({"ok": False, "error": "এই অবস্থায় বদলানো যাবে না"})
                c.execute("UPDATE campaigns SET status=? WHERE id=?", (new, camp_id))
                c.execute("UPDATE tasks SET active=? WHERE campaign_id=?",
                          (1 if new == "active" else 0, camp_id))
                return self.send_json({"ok": True, "status": new})
            if action in ("cancel", "delete"):
                refund = 0
                if camp["status"] not in ("done", "cancelled", "rejected"):
                    remaining = max(0, camp["qty"] - camp["done"])
                    refund = remaining * (camp.get("unit_price") or PRICES[camp["type"]])
                    margin_back = remaining * st["margins"].get(camp["type"], 0)
                    c.execute("UPDATE tasks SET active=0 WHERE campaign_id=?", (camp_id,))
                    if action == "delete":
                        c.execute("DELETE FROM tasks WHERE campaign_id=?", (camp_id,))
                        c.execute("DELETE FROM campaigns WHERE id=?", (camp_id,))
                    else:
                        c.execute("UPDATE campaigns SET status='cancelled' WHERE id=?",
                                  (camp_id,))
                    if refund > 0:
                        credit(camp["owner"], refund, "অ্যাডমিন বাতিল — ফেরত")
                    if margin_back > 0 and admin_id():
                        with db() as c2:
                            c2.execute("UPDATE users SET balance=balance-? WHERE id=?",
                                       (margin_back, admin_id()))
                            c2.execute("INSERT INTO history(user_id,text,amount,at)"
                                       " VALUES(?,?,?,?)",
                                       (admin_id(), "বাতিল ক্যাম্পেইনের ভাগ ফেরত",
                                        -margin_back, int(time.time())))
                elif action == "delete":
                    c.execute("DELETE FROM tasks WHERE campaign_id=?", (camp_id,))
                    c.execute("DELETE FROM campaigns WHERE id=?", (camp_id,))
                return self.send_json({"ok": True, "refund": refund})
            if action == "edit":
                link = str(data.get("link", camp["link"])).strip()
                qty = int(data.get("qty", camp["qty"]))
                reward = int(data.get("reward", camp.get("unit_reward")
                             or st["rewards"][camp["type"]]))
                if not link.startswith("https://t.me/"):
                    return self.send_json({"ok": False, "error": "লিংক https://t.me/ দিয়ে শুরু হতে হবে"})
                if qty < max(st["qty_min"], camp["done"]) or qty > st["qty_max"]:
                    return self.send_json({"ok": False,
                        "error": f"পরিমাণ {max(st['qty_min'], camp['done'])}–{st['qty_max']} হতে হবে"})
                if reward < st["rewards"][camp["type"]]:
                    return self.send_json({"ok": False,
                        "error": f"কমপক্ষে {st['rewards'][camp['type']]} কয়েন দিতে হবে"})
                margin = st["margins"][camp["type"]]
                unit_price = reward + margin
                new_total = unit_price * qty
                diff = new_total - (camp["price"] or 0)
                if diff > 0 and not credit(camp["owner"], -diff, "ক্যাম্পেইন এডিট — বাড়তি খরচ"):
                    return self.send_json({"ok": False,
                        "error": "মালিকের ব্যালান্সে বাড়তি খরচের কয়েন নেই"})
                if diff < 0:
                    credit(camp["owner"], -diff, "ক্যাম্পেইন এডিট — ফেরত")
                margin_diff = margin * qty - margin * camp["qty"]
                if margin_diff > 0:
                    credit_admin(margin_diff, "ক্যাম্পেইন এডিট — ভাগ")
                elif margin_diff < 0 and admin_id():
                    with db() as c2:
                        c2.execute("UPDATE users SET balance=balance+? WHERE id=?",
                                   (margin_diff, admin_id()))
                chat_id = chat_id_from_link(link)
                c.execute("""UPDATE campaigns SET link=?,chat_id=?,qty=?,price=?,
                             unit_price=?,unit_reward=? WHERE id=?""",
                          (link, chat_id, qty, new_total, unit_price, reward, camp_id))
                c.execute("UPDATE tasks SET link=?,chat_id=?,reward=? WHERE campaign_id=?",
                          (link, chat_id, reward, camp_id))
                return self.send_json({"ok": True, "price": new_total, "diff": diff})
        return self.send_json({"ok": False, "error": "অজানা action"})

    def admin_task(self, data):
        """অ্যাডমিন: টাস্ক তৈরি/এডিট/চালু-বন্ধ/মুছে ফেলা (seed টাস্কসহ)।"""
        action = data.get("action", "")
        task_id = int(data.get("task_id", 0))
        with db() as c:
            if action == "create":
                ttype = data.get("type", "sub")
                title = str(data.get("title", "")).strip()
                link = str(data.get("link", "")).strip()
                reward = int(data.get("reward", 0))
                if ttype not in ("sub", "join", "view", "react", "bot", "quiz") or not title or reward < 0:
                    return self.send_json({"ok": False, "error": "টাস্কের তথ্য ঠিকমতো দাও"})
                chat_id = chat_id_from_link(link) if link.startswith("https://t.me/") else ""
                cur = c.execute(
                    "INSERT INTO tasks(type,title,link,chat_id,reward,active)"
                    " VALUES(?,?,?,?,?,1)", (ttype, title, link, chat_id, reward))
                return self.send_json({"ok": True, "task_id": cur.lastrowid})
            task = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                return self.send_json({"ok": False, "error": "টাস্ক পাওয়া যায়নি"}, 404)
            if action == "toggle":
                c.execute("UPDATE tasks SET active=1-active WHERE id=?", (task_id,))
                return self.send_json({"ok": True})
            if action == "delete":
                c.execute("DELETE FROM tasks WHERE id=?", (task_id,))
                return self.send_json({"ok": True})
            if action == "edit":
                title = str(data.get("title", task["title"])).strip() or task["title"]
                link = str(data.get("link", task["link"] or "")).strip()
                reward = int(data.get("reward", task["reward"]))
                if reward < 0:
                    return self.send_json({"ok": False, "error": "রিওয়ার্ড ঋণাত্মক হতে পারে না"})
                chat_id = chat_id_from_link(link) if link.startswith("https://t.me/") else (task["chat_id"] or "")
                c.execute("UPDATE tasks SET title=?,link=?,chat_id=?,reward=? WHERE id=?",
                          (title, link, chat_id, reward, task_id))
                return self.send_json({"ok": True})
        return self.send_json({"ok": False, "error": "অজানা action"})

    def handle_cron(self):
        auth = self.headers.get("Authorization", "")
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        secret = qs.get("secret", [""])[0]
        if CRON_SECRET and auth != f"Bearer {CRON_SECRET}" and secret != CRON_SECRET:
            return self.send_json({"ok": False, "error": "unauthorized"}, 401)
        if not DATABASE_URL:
            return self.send_json({"ok": False, "error": "database not configured"}, 503)
        run_periodic(force=True)
        setup_bot()  # webhook + menu button নিশ্চিত করা
        return self.send_json({"ok": True, "cron": "done"})

    def handle_webhook(self, update):
        # কেউ চ্যানেল/গ্রুপ ছাড়লে Telegram সঙ্গে সঙ্গে জানায় (বট অ্যাডমিন থাকলে)
        cm = update.get("chat_member") or {}
        if cm:
            new = cm.get("new_chat_member") or {}
            if new.get("status") in ("left", "kicked"):
                uid = (new.get("user") or {}).get("id")
                chat = cm.get("chat") or {}
                chat_id = "@" + chat["username"] if chat.get("username") else str(chat.get("id"))
                if uid:
                    with db() as c:
                        rows = [dict(r) for r in c.execute(
                            """SELECT t.* FROM completions x JOIN tasks t ON t.id=x.task_id
                               WHERE x.user_id=? AND x.clawed=0 AND x.hold_until>?
                               AND t.chat_id=?""", (uid, int(time.time()), chat_id))]
                    for task in rows:
                        clawback(uid, task, "chat_member")
            return self.send_json({"ok": True})
        if update.get("pre_checkout_query"):
            tg_api("answerPreCheckoutQuery",
                   {"pre_checkout_query_id": update["pre_checkout_query"]["id"], "ok": True})
            return self.send_json({"ok": True})
        msg = update.get("message") or {}
        pay = msg.get("successful_payment") or {}
        if pay:
            parts = str(pay.get("invoice_payload", "")).split(":")
            charge = pay.get("telegram_payment_charge_id", "")
            if len(parts) == 3 and parts[0] == "coins" and charge:
                uid, coins = int(parts[1]), int(parts[2])
                with db() as c:
                    fresh = c.execute(
                        "INSERT OR IGNORE INTO payments(charge_id,user_id,stars,coins,at)"
                        " VALUES(?,?,?,?,?)",
                        (charge, uid, pay.get("total_amount", 0), coins,
                         int(time.time()))).rowcount
                if fresh:
                    credit(uid, coins, "Stars দিয়ে কয়েন কেনা")
                    tg_api("sendMessage", {"chat_id": uid,
                           "text": f"✅ 🪙 {coins} কয়েন তোমার ব্যালান্সে যোগ হয়েছে!"})
            return self.send_json({"ok": True})
        chat_id = (msg.get("chat") or {}).get("id")
        text = (msg.get("text") or "").strip()
        frm = msg.get("from") or {}
        if chat_id and frm:
            sp = ""
            if text.startswith("/start") and len(text.split()) > 1:
                sp = text.split()[1]
            frm["_start_param"] = sp
            if PUBLIC_URL:
                tg_api("setChatMenuButton", {"chat_id": chat_id, "menu_button": {
                    "type": "web_app", "text": "Open App",
                    "web_app": {"url": PUBLIC_URL + "/?v=6"}}})
            user, _ = get_or_create_user(frm)
            if text.startswith("/admin"):
                if user["id"] in ADMIN_IDS:
                    payload = {"chat_id": chat_id,
                               "text": "🛠 তুমি অ্যাডমিন — প্যানেল খোলো:"}
                    if PUBLIC_URL:
                        payload["reply_markup"] = {"inline_keyboard": [[
                            {"text": "🛠 অ্যাডমিন প্যানেল",
                             "web_app": {"url": PUBLIC_URL + "/?admin=1&v=6"}}]]}
                    tg_api("sendMessage", payload)
                else:
                    tg_api("sendMessage", {"chat_id": chat_id,
                           "text": "⛔ এই কমান্ড শুধু অ্যাডমিনের জন্য।"})
            elif text and not text.startswith("/") and user["id"] not in ADMIN_IDS:
                # সাপোর্ট মেসেজ: ইউজারের লেখা অ্যাডমিনের কাছে পাঠানো
                tg_api("sendMessage", {"chat_id": admin_id(), "text":
                       f"💬 সাপোর্ট মেসেজ\n"
                       f"নাম: {frm.get('first_name','')} (@{frm.get('username','-')})\n"
                       f"ID: {user['id']}\n\n{text}"})
                tg_api("sendMessage", {"chat_id": chat_id, "text":
                       "✅ তোমার মেসেজ পৌঁছেছে। শীঘ্রই উত্তর পাবে।"})
            elif text.startswith("/balance"):
                tg_api("sendMessage", {"chat_id": chat_id,
                                       "text": f"তোমার ব্যালান্স: 🪙 {user['balance']} POINT"})
            elif text.startswith("/help"):
                tg_api("sendMessage", {"chat_id": chat_id, "text":
                       "টাস্ক করে পয়েন্ট আয় করো, পয়েন্ট দিয়ে তোমার চ্যানেলের প্রমোশন চালাও।\n"
                       "/app — Mini App খোলো\n/balance — ব্যালান্স দেখো"})
            else:
                payload = {"chat_id": chat_id,
                           "text": "👋 JoyGram-এ স্বাগতম!\n\n"
                                   "🎁 সহজ কাজ করে Joy Coin আয় করো\n"
                                   "📺 বিজ্ঞাপন দেখলেও কয়েন\n"
                                   "👥 বন্ধুকে ডাকলে ৫০ কয়েন বোনাস\n"
                                   "📣 জমানো কয়েন দিয়ে নিজের চ্যানেল/গ্রুপের প্রচার করো, এক টাকাও খরচ ছাড়া\n\n"
                                   "নিচের বাটনে চাপ দিয়ে শুরু করো 👇"}
                if PUBLIC_URL:
                    payload["reply_markup"] = {"inline_keyboard": [[
                        {"text": "🚀 অ্যাপ খোলো",
                         "web_app": {"url": PUBLIC_URL + "/?v=6"}}]]}
                tg_api("sendMessage", payload)
        return self.send_json({"ok": True})


def setup_bot():
    if not BOT_TOKEN:
        print("BOT_TOKEN নেই — শুধু API ডেমো মোডে চলছে")
        return
    me = tg_api("getMe")
    print("Bot:", me.get("result", {}).get("username") or me)
    tg_api("setMyDescription", {"description": "🎁 JoyGram — সহজ কাজ করে Joy Coin আয় করো, বিজ্ঞাপন দেখেও কয়েন, বন্ধুকে ডাকলে ৫০ বোনাস। জমানো কয়েন দিয়ে নিজের চ্যানেল/গ্রুপের প্রচার করো এক টাকাও খরচ ছাড়া!"})
    tg_api("setMyShortDescription", {"short_description": "কাজ করে Joy Coin আয়, কয়েন দিয়ে চ্যানেল প্রচার 🎁"})
    tg_api("setMyCommands", {"commands": [
        {"command": "start", "description": "অ্যাপ শুরু করো"},
        {"command": "app", "description": "Mini App খোলো"},
        {"command": "balance", "description": "ব্যালান্স দেখো"},
        {"command": "help", "description": "সাহায্য"},
        {"command": "admin", "description": "অ্যাডমিন প্যানেল (শুধু মালিক)"},
    ]})
    if PUBLIC_URL:
        tg_api("setChatMenuButton", {"menu_button": {
            "type": "web_app", "text": "Open App",
            "web_app": {"url": PUBLIC_URL}}})
        res = tg_api("setWebhook", {"url": f"{PUBLIC_URL}/webhook/{WEBHOOK_SECRET}",
                                    "allowed_updates": ["message", "chat_member",
                                                        "pre_checkout_query"]})
        print("Webhook:", res.get("ok"), res.get("description", ""))
