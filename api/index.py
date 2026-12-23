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
            return dict(row), False
        referrer = None
        sp = str(tg_user.get("_start_param", ""))
        if sp.startswith("ref_") and sp[4:].isdigit() and int(sp[4:]) != uid:
            referrer = int(sp[4:])
        c.execute(
            "INSERT INTO users(id,name,username,balance,referrer,created) VALUES(?,?,?,?,?,?)",
            (uid, name, tg_user.get("username", ""), 0, referrer, int(time.time())),
        )
        # রেফারেল বোনাস এখনই নয় — বন্ধু প্রথম টাস্ক শেষ করলে তবেই
        # (ভুয়া অ্যাকাউন্ট বানিয়ে বোনাস নেওয়া আটকাতে)
        return dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()), True


def credit(uid, amount, text):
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
            "INSERT INTO history(user_id,text,amount,at) VALUES(?,?,?,?)",
            (uid, text, amount, int(time.time())),
        )
    return True


def verify_task(user_id, task):
    """Real verification where Telegram allows it."""
    if task["type"] in ("sub", "join") and task["chat_id"]:
        res = tg_api("getChatMember", {"chat_id": task["chat_id"], "user_id": user_id})
        if not res.get("ok"):
            return False, "যাচাই করা যাচ্ছে না — বটকে ওই চ্যানেলে অ্যাডমিন করা আছে কিনা দেখো"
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
        top = [dict(r) for r in c.execute(
            "SELECT id FROM users WHERE banned=0 ORDER BY earned DESC LIMIT 10")]
        c.execute("INSERT INTO weekly_payouts(week,at) VALUES(?,?)"
                  " ON CONFLICT (week) DO NOTHING", (week, int(time.time())))
    for i, u in enumerate(top):
        credit(u["id"], WEEKLY_PRIZES[i],
               f"সাপ্তাহিক লিডারবোর্ড পুরস্কার (#{i+1})")
        tg_api("sendMessage", {"chat_id": u["id"], "text":
               f"🏆 অভিনন্দন! সাপ্তাহিক লিডারবোর্ডে #{i+1} হয়ে "
               f"🪙 {WEEKLY_PRIZES[i]} কয়েন পেয়েছো!"})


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
    """প্রতিদিন সব ইউজারের ব্যালান্স থেকে ১ কয়েন কেটে অ্যাডমিন অ্যাকাউন্টে।"""
    today = today_str()
    aid = admin_id()
    with db() as c:
        rows = [r["id"] for r in c.execute(
            "SELECT id FROM users WHERE banned=0 AND balance>0"
            " AND (last_fee IS NULL OR last_fee!=?) AND id!=?",
            (today, aid or -1))]
        for uid in rows:
            c.execute("UPDATE users SET balance=balance-1,last_fee=? WHERE id=?",
                      (today, uid))
            c.execute("INSERT INTO history(user_id,text,amount,at) VALUES(?,?,?,?)",
                      (uid, "দৈনিক ফি", -1, int(time.time())))
    if rows:
        credit_admin(len(rows), f"দৈনিক ফি ({len(rows)} ইউজার × ১ কয়েন)")


def reward_for(ctype):
    """যেমন ১০০ সাবস্ক্রাইবার: কেনা ইউজারের কাটা ১২০০, টাস্ক-করা ইউজাররা পাবে ১০০০,
    মাঝখানের ২০০ কোম্পানির লাভ।"""
    return REWARDS[ctype]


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
        if task.get("campaign_id"):
            c.execute("UPDATE campaigns SET done=max(0,done-1) WHERE id=?",
                      (task["campaign_id"],))
    tg_api("sendMessage", {"chat_id": user_id, "text":
           f"⚠️ তুমি {HOLD_DAYS} দিন পূর্ণ হওয়ার আগেই চ্যানেল/গ্রুপ ছেড়ে দিয়েছ, "
           f"তাই 🪙 {task['reward']} কয়েন কেটে নেওয়া হলো।\n"
           f"আবার জয়েন করে {HOLD_DAYS} দিন থাকলে কয়েন ফেরত পাবে।"})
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
        if user["banned"]:
            return None
        # দৈনিক ১ কয়েন ফি (আজ না কাটা হলে এখনই)
        today = today_str()
        if user["id"] not in ADMIN_IDS and user.get("last_fee") != today and user["balance"] > 0:
            with db() as c:
                c.execute("UPDATE users SET balance=balance-1,last_fee=? WHERE id=?",
                          (today, user["id"]))
                c.execute("INSERT INTO history(user_id,text,amount,at) VALUES(?,?,?,?)",
                          (user["id"], "দৈনিক ফি", -1, int(time.time())))
            credit_admin(1, "দৈনিক ফি")
            user["balance"] -= 1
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
                return self.send_json({"ok": True, "user": user, "history": hist,
                                       "referrals": refs,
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
                return self.send_json({"ok": True, "campaigns": rows, "prices": PRICES})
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
                stats = {
                    "users": c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"],
                    "coins": c.execute("SELECT COALESCE(SUM(balance),0) AS n FROM users").fetchone()["n"],
                    "stars": c.execute("SELECT COALESCE(SUM(stars),0) AS n FROM payments").fetchone()["n"],
                    "campaigns": c.execute("SELECT COUNT(*) AS n FROM campaigns").fetchone()["n"],
                    "pending": [dict(r) for r in c.execute(
                        "SELECT * FROM campaigns WHERE status='pending' ORDER BY id")],
                }
                return self.send_json({"ok": True, "stats": stats})
            if path == "/api/admin/users" and user["id"] in ADMIN_IDS:
                q = "%" + urllib.parse.parse_qs(
                    urllib.parse.urlparse(self.path).query).get("q", [""])[0] + "%"
                rows = [dict(r) for r in c.execute(
                    """SELECT id,name,username,balance,earned,banned FROM users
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

        if path == "/api/daily":
            today = today_str()
            if user["last_daily"] == today:
                return self.send_json({"ok": False, "error": "আজকের বোনাস নেওয়া হয়েছে"})
            yesterday = (datetime.now(TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
            streak = user["streak"] + 1 if user["last_daily"] == yesterday else 1
            bonus = 100 if streak >= 7 else DAILY_BONUS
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
            ok, err = verify_task(uid, task)
            if not ok:
                return self.send_json({"ok": False, "error": err})
            with db() as c:
                hold = int(time.time()) + HOLD_DAYS * 86400 if task["type"] in ("sub", "join") else 0
                c.execute("INSERT INTO completions(user_id,task_id,at,hold_until) VALUES(?,?,?,?)",
                          (uid, task_id, int(time.time()), hold))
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
            if cnt == 1 and user.get("referrer"):
                credit(user["referrer"], REFERRAL_BONUS,
                       "রেফারেল বোনাস (বন্ধুর প্রথম টাস্ক)")
            # রেফারেল কমিশন ১০% — শুধু বন্ধু যোগ দেওয়ার প্রথম ৯ দিন
            if user.get("referrer") and int(time.time()) - (user.get("created") or 0) <= 9 * 86400:
                commission = max(1, task["reward"] // 10)
                credit(user["referrer"], commission, "রেফারেল কমিশন 10% (৯ দিনের মধ্যে)")
            note = (f"কমপক্ষে {HOLD_DAYS} দিন চ্যানেল/গ্রুপে থাকতে হবে, নইলে কয়েন ফেরত নেওয়া হবে"
                    if task["type"] in ("sub", "join") else "")
            return self.send_json({"ok": True, "reward": task["reward"], "note": note})

        if path == "/api/campaigns":
            ctype = data.get("type", "")
            link = str(data.get("link", "")).strip()
            qty = int(data.get("qty", 0))
            if ctype not in PRICES or qty < 5 or qty > 20000 or not link.startswith("https://t.me/"):
                return self.send_json({"ok": False, "error": "তথ্য ঠিকমতো দাও"})
            # সব প্রমোশনেই নিজে ঠিক করা যায়: কমপক্ষে যেটা দেওয়া তার কম নয়, বেশি দেওয়া যাবে
            unit_reward = int(data.get("reward", REWARDS[ctype]))
            if unit_reward < REWARDS[ctype]:
                return self.send_json({"ok": False,
                    "error": f"কমপক্ষে {REWARDS[ctype]} কয়েন দিতে হবে, বেশি দেওয়া যাবে"})
            margin = PRICES[ctype] - REWARDS[ctype]  # কোম্পানির ভাগ
            unit_price = unit_reward + margin
            total = unit_price * qty
            chat_id = "@" + link.rstrip("/").split("/")[-1].split("?")[0]
            if not credit(uid, -total, f"ক্যাম্পেইন: {ctype} x{qty}"):
                return self.send_json({"ok": False, "error": "ব্যালান্স কম আছে"})
            credit_admin(margin * qty, f"প্রমোশনের ভাগ: {ctype} x{qty}")
            with db() as c:
                cur = c.execute(
                    "INSERT INTO campaigns(owner,type,link,chat_id,qty,price,created,unit_price,unit_reward)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (uid, ctype, link, chat_id, qty, total, int(time.time()),
                     unit_price, unit_reward))
                camp_id = cur.lastrowid
            return self.send_json({"ok": True, "campaign_id": camp_id,
                                   "status": "pending",
                                   "note": "অ্যাডমিন অনুমোদন করলেই টাস্ক হিসেবে চালু হবে"})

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
                elif action == "cancel" and camp["status"] != "done":
                    refund = (camp["qty"] - camp["done"]) * (camp.get("unit_price") or PRICES[camp["type"]])
                    c.execute("UPDATE campaigns SET status='cancelled' WHERE id=?", (camp_id,))
                    c.execute("UPDATE tasks SET active=0 WHERE campaign_id=?", (camp_id,))
                    if refund > 0:
                        credit(uid, refund, "ক্যাম্পেইন বাতিল ফেরত")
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
                c.execute(
                    "INSERT INTO tasks(type,title,link,chat_id,reward,campaign_id)"
                    " VALUES(?,?,?,?,?,?)",
                    (camp["type"], titles.get(camp["type"], "টাস্ক") + f" ({camp['link']})",
                     camp["link"], camp["chat_id"], reward, camp_id))
                ids = [r["id"] for r in c.execute(
                    "SELECT id FROM users WHERE banned=0 AND id!=? LIMIT 500",
                    (camp["owner"],))]
            for i in ids:  # নতুন টাস্কের নোটিফিকেশন
                tg_api("sendMessage", {"chat_id": i, "text":
                       f"🆕 নতুন টাস্ক এসেছে! 🪙 {reward} কয়েন আয় করো — অ্যাপ খুলে দেখো।"})
            return self.send_json({"ok": True, "notified": len(ids)})

        if path == "/api/spin":
            today = today_str()
            if user.get("last_spin") == today:
                return self.send_json({"ok": False, "error": "আজকের স্পিন শেষ, কাল আবার এসো"})
            prize = random.choices(SPIN_PRIZES, weights=[35, 28, 18, 10, 6, 3])[0]  # গড় ~৯ কয়েন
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
                for need, bonus in sorted(MILESTONES.items()):
                    if refs >= need and need not in claimed:
                        c.execute("INSERT INTO milestone_claims(user_id,milestone)"
                                  " VALUES(?,?)", (uid, need))
                        total += bonus
            if total:
                credit(uid, total, "ইনভাইট মাইলস্টোন বোনাস")
            return self.send_json({"ok": True, "refs": refs, "bonus": total,
                                   "milestones": MILESTONES})

        if path == "/api/stars/invoice":
            stars = int(data.get("stars", 0))
            if stars not in STARS_PACKS:
                return self.send_json({"ok": False, "error": "প্যাকেজ পাওয়া যায়নি"})
            coins = STARS_PACKS[stars]
            res = tg_api("createInvoiceLink", {
                "title": f"{coins} কয়েন", "description": "JoyGram কয়েন প্যাকেজ",
                "payload": f"coins:{uid}:{coins}", "currency": "XTR",
                "prices": [{"label": f"{coins} কয়েন", "amount": stars}]})
            if not res.get("ok"):
                return self.send_json({"ok": False, "error": "ইনভয়েস বানানো যায়নি"})
            return self.send_json({"ok": True, "invoice_link": res["result"],
                                   "coins": coins, "stars": stars})

        if uid in ADMIN_IDS and path.startswith("/api/admin/"):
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
                        "SELECT id FROM users WHERE banned=0")]
                sent = sum(1 for i in ids
                           if tg_api("sendMessage", {"chat_id": i, "text": text}).get("ok"))
                return self.send_json({"ok": True, "sent": sent, "total": len(ids)})
            if path == "/api/admin/promo":
                code = str(data.get("code", "")).strip().upper()
                coins = int(data.get("coins", 0))
                max_uses = int(data.get("max_uses", 100))
                if not code or coins < 20 or coins > 50:
                    return self.send_json({"ok": False,
                        "error": "প্রোমো কোডে ২০–৫০ কয়েন দেওয়া যাবে"})
                max_uses = min(max_uses, 1000)  # প্রথম সর্বোচ্চ ১০০০ জন
                with db() as c:
                    c.execute("INSERT OR REPLACE INTO promos(code,coins,max_uses)"
                              " VALUES(?,?,?)", (code, coins, max_uses))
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
                credit(camp["owner"], camp["price"], "ক্যাম্পেইন বাতিল — ফেরত")
                return self.send_json({"ok": True, "refund": camp["price"]})

        return self.send_json({"ok": False, "error": "not found"}, 404)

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
            user, _ = get_or_create_user(frm)
            if text.startswith("/admin"):
                if user["id"] in ADMIN_IDS:
                    payload = {"chat_id": chat_id,
                               "text": "🛠 তুমি অ্যাডমিন — প্যানেল খোলো:"}
                    if PUBLIC_URL:
                        payload["reply_markup"] = {"inline_keyboard": [[
                            {"text": "🛠 অ্যাডমিন প্যানেল",
                             "web_app": {"url": PUBLIC_URL + "/?admin=1"}}]]}
                    tg_api("sendMessage", payload)
                else:
                    tg_api("sendMessage", {"chat_id": chat_id,
                           "text": "⛔ এই কমান্ড শুধু অ্যাডমিনের জন্য।"})
            elif text.startswith("/balance"):
                tg_api("sendMessage", {"chat_id": chat_id,
                                       "text": f"তোমার ব্যালান্স: 🪙 {user['balance']} POINT"})
            elif text.startswith("/help"):
                tg_api("sendMessage", {"chat_id": chat_id, "text":
                       "টাস্ক করে পয়েন্ট আয় করো, পয়েন্ট দিয়ে তোমার চ্যানেলের প্রমোশন চালাও।\n"
                       "/app — Mini App খোলো\n/balance — ব্যালান্স দেখো"})
            else:
                payload = {"chat_id": chat_id,
                           "text": "👋 JoyGram-এ স্বাগতম!\nটাস্ক করে পয়েন্ট আয় করো, "
                                   "পয়েন্ট দিয়ে তোমার চ্যানেলের প্রমোশন চালাও।"}
                if PUBLIC_URL:
                    payload["reply_markup"] = {"inline_keyboard": [[
                        {"text": "🚀 অ্যাপ খোলো",
                         "web_app": {"url": PUBLIC_URL}}]]}
                tg_api("sendMessage", payload)
        return self.send_json({"ok": True})


def setup_bot():
    if not BOT_TOKEN:
        print("BOT_TOKEN নেই — শুধু API ডেমো মোডে চলছে")
        return
    me = tg_api("getMe")
    print("Bot:", me.get("result", {}).get("username") or me)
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
