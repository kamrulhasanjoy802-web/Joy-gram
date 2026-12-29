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
import base64
import hashlib
import io
import textwrap
import secrets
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
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").split("?")[0].rstrip("/")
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
REFERRAL_BONUS = 200
DAILY_BONUS = 20


# ── অ্যাডমিন সেটিংস (DB meta টেবিলে থাকে, অ্যাডমিন প্যানেল থেকে বদলানো যায়) ──
DEFAULT_SETTINGS = {
    "daily_bonus": 25, "daily_streak_bonus": 150,
    "spin_min": 10, "spin_max": 40,
    # বিজ্ঞাপন না আসলে (no-fill) আগের কম পরিমাণ — বিজ্ঞাপন দেখলে উপরের বেশি
    "daily_bonus_noad": 5, "daily_streak_bonus_noad": 30,
    "spin_min_noad": 2, "spin_max_noad": 8,
    # বিজ্ঞাপন দেখে extra spin (দিনে সর্বোচ্চ) + দ্বিতীয় daily bonus
    "extra_spin_daily_limit": 3,
    "second_daily_enabled": 1,
    "second_daily_bonus": 25,       # বিজ্ঞাপন দেখলে (streak 150 নয়)
    "second_daily_bonus_noad": 5,   # বিজ্ঞাপন না আসলে (কম)
    "promo_noad_pct": 50,  # বিজ্ঞাপন না আসলে promo code-এর এই % পাবে
    "ref_join_bonus": 200,        # রেফারেল লিংকে এলে নতুন ইউজার পাবে
    "ref_first_task_bonus": 200,  # বন্ধুর প্রথম টাস্কে রেফারার পাবে
    "commission_pct": 10, "commission_days": 9,  # দিন সংখ্যা ইউজারকে দেখানো হয় না
    "daily_fee": 1, "hold_days": 5,
    "qty_min": 5, "qty_max": 20000,
    "promo_min_coins": 40, "promo_max_coins": 100, "promo_max_uses": 1000,
    "announcement": "",
    "rewards": {"sub": 10, "join": 10, "view": 2, "react": 3, "bot": 30},
    "margins": {"sub": 2, "join": 2, "view": 1, "react": 2, "bot": 6},
    "milestones": [[5, 200], [20, 1000], [50, 3000], [100, 8000]],
    "stars_packs": [[50, 500], [100, 1100], [250, 3000], [500, 6500]],
    "weekly_prizes": [1000, 700, 500, 300, 200, 150, 100, 100, 50, 50],
    # তিন leaderboard (Top Earner / Top Ad Watcher / Top Referral) সেরা ১০-এর
    # পুরস্কার — swap-এর দিন দেওয়া হবে, admin panel থেকে বদলানো যাবে
    "top_prizes": [500000, 300000, 200000, 150000, 100000,
                   80000, 60000, 40000, 30000, 20000],
    # Adsgram বিজ্ঞাপন — block ID খালি থাকলে বিজ্ঞাপন পুরোপুরি বন্ধ
    "adsgram_reward_block_id": "67643",        # rewarded (ক্লিক করে দেখে কয়েন)
    "adsgram_interstitial_block_id": "int-67642",  # interstitial (অটো, মাঝে মাঝে)
    "ad_reward_coins": 20,                # একটা rewarded বিজ্ঞাপনে কয়েন
    "ad_daily_limit": 20,                 # দিনে সর্বোচ্চ কয়টা rewarded
    "ad_cooldown_sec": 60,                # দুই rewarded-এর মাঝে অপেক্ষা (সেকেন্ড)
    "interstitial_interval_min": 2,       # পুরনো সেটিং (এখন shared cooldown-ই চলে)
    "ref_share_ad_cooldown_min": 5,       # পুরনো সেটিং (এখন shared cooldown-ই চলে)
    "interstitial_cooldown_min": 3,       # সব interstitial মিলিয়ে shared cooldown (মিনিট, 0=বন্ধ)
    "auto_inter_enabled": 1,              # অটো interstitial schedule চালু (১) / বন্ধ (০)
    "auto_inter_schedule_sec": [30, 120, 300, 600],  # app খোলার পর elapsed সেকেন্ডে
    # Joy Coin উত্তোলন: ১৫,০০০ কয়েন = ২ ডলার
    "sell_enabled": 1,                    # ১=উত্তোলন চালু, ০=বন্ধ
    "sell_coins_per_usd": 7500,           # কত কয়েনে ১ ডলার
    "sell_min_coins": 0,              # ন্যূনতম উত্তোলন (কয়েন)
    "settings_version": 16,                # মাইগ্রেশন ভার্সন (নিচে get_settings)
    # বাকি বিজ্ঞাপন (2026-12-26): streak বাঁচানো, task coin দ্বিগুণ,
    # daily quest, tab বদলে interstitial — সব admin on/off করা যায়
    "streak_save_enabled": 1,             # বিজ্ঞাপন দেখে streak বাঁচানো
    "task_double_enabled": 1,             # task শেষে বিজ্ঞাপনে coin দ্বিগুণ
    "task_double_cap": 100,               # দ্বিগুণে সর্বোচ্চ এত coin
    "daily_quest_enabled": 1,             # 🎯 daily quest চালু
    "daily_quest_ads": 5,                 # আজ এতটা বিজ্ঞাপন দেখলে
    "daily_quest_coins": 100,             # quest বোনাস coin
    "tab_switch_ad_enabled": 1,           # tab বদলালে মাঝে মাঝে interstitial
    "reminders_enabled": 1,
    "ad_watch_enabled": 1,               # সাপ্তাহিক Top Ad Watchers পুরস্কার চালু
    "ad_watch_prizes": [1000, 500, 300], # ১ম/২য়/৩য় সবচেয়ে বেশি বিজ্ঞাপন দেখা
    "ad_watch_min_ads": [100, 50, 30],   # পুরস্কার পেতে কমপক্ষে এত বিজ্ঞাপন               # ১=দৈনিক reminder message চালু, ০=বন্ধ
    # Force-join gate (2026-12-26): channel-এ join না হলে app খুলবে না
    "force_join_enabled": 1,              # ১=gate চালু, ০=বন্ধ
    "force_join_channel": "joygramofficial",  # channel username (@ ছাড়া)
    # দৈনিক promo code (2026-12-26): প্রতিদিন নতুন code channel-এ পোস্ট
    "daily_code_enabled": 1,              # ১=দৈনিক code চালু, ০=বন্ধ
    "daily_code_coins": 100,              # বিজ্ঞাপন দেখলে coin (ছাড়া promo_noad_pct%)
    "daily_code_hour": 8,                 # পোস্টের জানালা শুরু (ঢাকা সকাল ৮টা)
    "daily_code_hour_end": 12,            # জানালা শেষ (দুপুর ১২টা), মাঝে random সময়
    # দৈনিক সুন্দর মেসেজ (2026-12-26): প্রতিদিন সন্ধ্যায় unique bn+en মেসেজ,
    # বিদ্যমান reminder-এর সঙ্গে মিলিয়ে দিনে সর্বোচ্চ ১টা প্রচারণামূলক মেসেজ
    "daily_msg_enabled": 1,               # ১=দৈনিক মেসেজ চালু, ০=বন্ধ
    "daily_msg_hour": 8,                  # মেসেজের জানালা শুরু (ঢাকা সকাল ৮টা)
    "daily_msg_hour_end": 12,             # জানালা শেষ (দুপুর ১২টা), মাঝে random সময়
    "daily_msg_per_day": 1,               # দিনে কয়টা মেসেজ (admin বদলাতে পারবে)
    "new_task_msg_enabled": 1,            # নতুন task/campaign এলে সবাইকে মেসেজ
    # Mining (2026-12-28): JoyGram এখন mining-first, task শুধু admin দেবে
    "mining_enabled": 1, "mine_tap_coins": 1, "mine_energy_max": 1000,
    "mine_refill_hours": 6, "mine_daily_cap": 0,
    "mine_upgrade_base": 500, "mine_refill_ad_limit": 5,
    "swap_open_at": 1803578400,  # 2027-02-26 ঢাকা (৬০ দিন পর swap খুলবে)
    # Estimated swap rate (ভুয়া দাম নয়): base rate + ad income pool / supply
    "price_base_coins_per_usd": 7500, "price_pool_usd_cents": 0,
    "price_base_supply": 1000000,
    "price_min_e9": 3987, "price_max_e9": 39870,  # $0.000003987–$0.000039870
    "mod_enabled": 1, "mod_warn_enabled": 1, "mod_mute_enabled": 0,
    "mod_strikes_limit": 3, "mod_mute_hours": 24,
    "mod_words_extra": "", "mod_words_removed": "",
}
_SETTINGS_CACHE = {"at": 0, "data": None}

def _read_saved_settings():
    """DB-তে সেভ করা raw settings dict; row না থাকলে None।
    DB পড়তে ব্যর্থ হলে exception — default দিয়ে চুপচাপ বদলে দেওয়া
    যাবে না, নাহলে সেই default save হয়ে জয়ের আসল setting মুছে যায়।"""
    init_db()
    with db() as c:
        row = c.execute("SELECT value FROM meta WHERE key='settings'").fetchone()
    if not row:
        return None
    return json.loads(row["value"])

def _merge_settings(saved):
    """Default-এর উপর saved মান — saved-এ যা আছে সবসময় সেটাই জেতে।"""
    data = json.loads(json.dumps(DEFAULT_SETTINGS))
    if saved:
        for k, v in saved.items():
            if k in ("adsgram_reward_block_id",
                     "adsgram_interstitial_block_id") and not v:
                continue
            if isinstance(v, dict) and isinstance(data.get(k), dict):
                data[k].update(v)
            else:
                data[k] = v
    return data

def _write_settings_raw(data):
    """Settings লেখার আগে আগের raw মান settings_prev-এ backup রাখা হয়,
    যাতে ভুল save হলেও আগের মান ফেরানো যায়।"""
    with db() as c:
        prev = c.execute(
            "SELECT value FROM meta WHERE key='settings'").fetchone()
        if prev:
            c.execute(
                "INSERT INTO meta(key,value) VALUES('settings_prev',?)"
                " ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                (prev["value"],))
            c.execute(
                "INSERT INTO meta(key,value) VALUES('settings_prev_at',?)"
                " ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                (str(int(time.time())),))
        c.execute(
            "INSERT INTO meta(key,value) VALUES('settings',?)"
            " ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            (json.dumps(data),))
    _SETTINGS_CACHE.update(at=0, data=None)

def get_settings():
    """DB থেকে সেটিংস (৫ সেকেন্ড ক্যাশ)।
    Migration নিয়ম (2026-12-28 থেকে): শুধু নতুন/missing key যোগ হয়,
    admin panel-এ বসানো existing মান কখনো overwrite হয় না।"""
    now = time.time()
    if _SETTINGS_CACHE["data"] is not None and now - _SETTINGS_CACHE["at"] < 5:
        return _SETTINGS_CACHE["data"]
    data = json.loads(json.dumps(DEFAULT_SETTINGS))
    if DATABASE_URL:
        try:
            saved = _read_saved_settings()
        except Exception:
            # DB পড়া যায়নি: default দেখাও কিন্তু cache করো না,
            # পরের call-এ আবার আসল মান পড়ার চেষ্টা হবে।
            return data
        if saved is not None:
            data = _merge_settings(saved)
            missing = [k for k in DEFAULT_SETTINGS if k not in saved]
            try:
                _ver = int(saved.get("settings_version") or 0)
            except (TypeError, ValueError):
                _ver = 0
            if missing or _ver < 16:
                merged = dict(saved)
                for k in missing:
                    merged[k] = json.loads(json.dumps(DEFAULT_SETTINGS[k]))
                # জয়ের order 2026-12-29: ads বেশি, বিরক্ত লাগে —
                # পুরনো default schedule থাকলেই হালকা নতুনটা; admin
                # নিজে অন্য মান বসিয়ে থাকলে সেটা অক্ষত।
                if _ver < 16 and saved.get("auto_inter_schedule_sec") == [10, 50, 100, 200, 500, 700]:
                    merged["auto_inter_schedule_sec"] = [30, 120, 300, 600]
                    data["auto_inter_schedule_sec"] = [30, 120, 300, 600]
                merged["settings_version"] = 16
                try:
                    _write_settings_raw(merged)
                except Exception:
                    pass
    _SETTINGS_CACHE.update(at=now, data=data)
    return data

def restore_settings_20261228():
    """একবারের restore (জয়ের নির্দেশ 2026-12-28): ad coin 120,
    referral commission 40%। বাকি সব raw মান হুবহু থাকে; meta flag
    থাকলে দ্বিতীয়বার চলে না, তাই পরে admin বদলালে সেটাই থাকবে।"""
    init_db()
    saved = _read_saved_settings() or {}
    def _report(raw):
        custom = sorted(k for k, v in raw.items()
                        if k in DEFAULT_SETTINGS
                        and v != DEFAULT_SETTINGS[k])
        defaulted = sorted(k for k in DEFAULT_SETTINGS
                           if k not in raw
                           or raw.get(k) == DEFAULT_SETTINGS[k])
        return {"ad_reward_coins": raw.get("ad_reward_coins"),
                "commission_pct": raw.get("commission_pct"),
                "settings_version": raw.get("settings_version"),
                "custom_keys": custom, "default_keys": defaulted}
    before = _report(saved)
    with db() as c:
        done = c.execute(
            "SELECT 1 AS n FROM meta"
            " WHERE key='settings_restore_20261228'").fetchone()
    if done:
        return {"ok": True, "already_done": True, "current": before}
    new = dict(saved)
    new["ad_reward_coins"] = 120
    new["commission_pct"] = 40
    _write_settings_raw(new)
    with db() as c:
        c.execute("INSERT OR IGNORE INTO meta(key,value)"
                  " VALUES('settings_restore_20261228','1')")
    after_raw = _read_saved_settings() or {}
    return {"ok": True, "already_done": False,
            "before": before, "after": _report(after_raw)}

def unlimited_20261228():
    """একবারের (জয়ের নির্দেশ 2026-12-28): unlimited mining
    (mine_daily_cap=0) + swap minimum নেই (sell_min_coins=0)।
    বাকি admin setting অক্ষত; flag থাকলে আবার চলে না, পরে admin
    panel থেকে বদলালে সেটাই থাকবে।"""
    init_db()
    with db() as c:
        done = c.execute(
            "SELECT 1 AS n FROM meta"
            " WHERE key='unlimited_20261228'").fetchone()
    saved = _read_saved_settings() or {}
    if done:
        return {"ok": True, "already_done": True,
                "mine_daily_cap": saved.get("mine_daily_cap"),
                "sell_min_coins": saved.get("sell_min_coins")}
    new = dict(saved)
    new["mine_daily_cap"] = 0
    new["sell_min_coins"] = 0
    _write_settings_raw(new)
    with db() as c:
        c.execute("INSERT OR IGNORE INTO meta(key,value)"
                  " VALUES('unlimited_20261228','1')")
    raw = _read_saved_settings() or {}
    return {"ok": True, "already_done": False,
            "mine_daily_cap": raw.get("mine_daily_cap"),
            "sell_min_coins": raw.get("sell_min_coins")}

def broadcast_unlimited_20261228():
    """একবারের broadcast (জয়ের নির্দেশ 2026-12-28): unlimited mining,
    ad 120 coin, swap 26 Feb 2027। Meta flag আগে বসে, duplicate নয়।"""
    init_db()
    with db() as c:
        done = c.execute(
            "SELECT 1 AS n FROM meta"
            " WHERE key='broadcast_unlimited_20261228'").fetchone()
        if done:
            return {"ok": True, "already_done": True, "sent": 0}
        c.execute("INSERT INTO meta(key,value)"
                  " VALUES('broadcast_unlimited_20261228','1')")
        ids = [r["id"] for r in c.execute(
            "SELECT id FROM users WHERE banned=0 ORDER BY id LIMIT 500")]
        total = c.execute(
            "SELECT COUNT(*) AS n FROM users WHERE banned=0").fetchone()["n"]
    text = ("♾️ JoyGram-এ এখন Unlimited Mining!\n"
            "📺 Ad দেখলেই +120 coin · 🔄 Swap 26 February 2027, "
            "সব coin swap হবে · live Swap rate app-এই 📈\n\n"
            "♾️ Unlimited mining is here! Watch an ad, get +120 coins. "
            "Swap opens 26 February 2027 — swap ALL your coins at the "
            "live Swap rate 📈")
    payload = {"text": text}
    if PUBLIC_URL:
        payload["reply_markup"] = {"inline_keyboard": [[
            {"text": "🚀 অ্যাপ খোলো / Open App",
             "web_app": {"url": PUBLIC_URL.split("?")[0].rstrip("/") + "/?v=20261229b"}}]]}
    sent = sum(1 for i in ids
               if tg_api("sendMessage", dict(payload, chat_id=i)).get("ok"))
    chan_text = "\n".join([
        "♾️🔥 Unlimited Mining চালু! 🔥♾️", "",
        "⛏️ যত খুশি tap, যত খুশি Joy Coin — কোনো সীমা নেই!",
        "📺 Ad দেখলেই +120 coin",
        "🔄 Swap: 26 February 2027 — সব coin swap হবে, live Swap rate app-এই 📈",
        "", "👉 এখনই শুরু করো: https://t.me/joygrom_bot"])
    chan = tg_api("sendMessage", {"chat_id": "@joygramofficial",
                                  "text": chan_text})
    chan_id = ((chan.get("result") or {}).get("message_id")
               if chan.get("ok") else None)
    return {"ok": True, "already_done": False, "sent": sent,
            "total": total, "truncated": total > len(ids),
            "channel_post": (f"https://t.me/joygramofficial/{chan_id}"
                             if chan_id else None),
            "channel_error": None if chan_id else str(chan)[:200]}


def promo_post_20261228():
    """একবারই: জয়ের promo post তিন channel-এ + সব user broadcast।"""
    init_db()
    with db() as c:
        done=c.execute("SELECT 1 AS n FROM meta WHERE key='promo_post_20261228'").fetchone()
        if done:
            return {"ok":True,"already_done":True,"sent":0,"channels":[]}
        c.execute("INSERT INTO meta(key,value) VALUES('promo_post_20261228','1')")
        ids=[r["id"] for r in c.execute("SELECT id FROM users WHERE banned=0 ORDER BY id LIMIT 500")]
        total=c.execute("SELECT COUNT(*) AS n FROM users WHERE banned=0").fetchone()["n"]
        cand=[]
        for q in ("SELECT DISTINCT channel AS ch FROM channel_members",
                  "SELECT DISTINCT channel AS ch FROM giveaways"):
            try:
                cand += [r["ch"] for r in c.execute(q) if r["ch"]]
            except Exception:
                pass
    text=("╔══════════════════╗\n   ✨ JOYGRAM MINING ✨\n╚══════════════════╝\n\n"
          "🔥 Everyone is mining coins.\n     Why are you late? 🔥\n\n"
          "💰 1 Ad = 120 Coins\n♾️ Unlimited Mining\n"
          "👥 Invite Friends = +40%\n🏆 Top Prize = 500,000 Coins\n"
          "⏳ Swap Day: 26 Feb 2027\n✅ Verified\n\n"
          "🚀 Start Now 👉 @joygrom_bot")
    me=tg_api("getMe",timeout=6)
    bot_id=((me.get("result") or {}).get("id") if me.get("ok") else None)
    def is_admin(ch):
        if not bot_id: return False
        r=tg_api("getChatMember",{"chat_id":"@"+ch,"user_id":bot_id},timeout=6)
        return bool(r.get("ok") and (r.get("result") or {}).get("status") in ("administrator","creator"))
    channels=["joygramofficial","freeapk24"]
    seen=set(channels)
    extra=[]
    for ch in cand+["freexhub","free_x_hub","freexhubofficial"]:
        ch=str(ch).strip().lstrip("@").lower()
        if ch and ch not in seen and ch not in extra:
            extra.append(ch)
    third=None; checked=[]
    for ch in extra:
        ok=is_admin(ch); checked.append({"channel":ch,"bot_admin":ok})
        if ok:
            third=ch; break
    if third: channels.append(third)
    posts=[]
    for ch in channels:
        r=tg_api("sendMessage",{"chat_id":"@"+ch,"text":text})
        mid=((r.get("result") or {}).get("message_id") if r.get("ok") else None)
        posts.append({"channel":ch,"link":(f"https://t.me/{ch}/{mid}" if mid else None),
                      "error":(None if mid else str(r.get("description") or r)[:200])})
    sent=sum(1 for i in ids if tg_api("sendMessage",{"chat_id":i,"text":text}).get("ok"))
    return {"ok":True,"already_done":False,"sent":sent,"total":total,
            "channels":posts,"third_channel":third,"checked":checked}

def save_settings(new):
    """যাচাই করে সেটিংস সেভ। ভুল মান বাদ/সীমার মধ্যে আনা হয়।"""
    # DB পড়তে না পারলে exception — default দিয়ে overwrite নয়
    cur = _merge_settings(_read_saved_settings()) if DATABASE_URL \
        else json.loads(json.dumps(DEFAULT_SETTINGS))
    def num(key, lo, hi):
        if key in new:
            try: cur[key] = max(lo, min(hi, int(new[key])))
            except (TypeError, ValueError): pass
    for k, lo, hi in [("daily_bonus",0,100000),("daily_streak_bonus",0,100000),
                      ("spin_min",0,100000),("spin_max",0,100000),
                      ("daily_bonus_noad",0,100000),
                      ("daily_streak_bonus_noad",0,100000),
                      ("spin_min_noad",0,100000),("spin_max_noad",0,100000),
                      ("promo_noad_pct",0,100),
                      ("extra_spin_daily_limit",0,100),
                      ("second_daily_enabled",0,1),
                      ("second_daily_bonus",0,100000),
                      ("second_daily_bonus_noad",0,100000),
                      ("ref_join_bonus",0,100000),("ref_first_task_bonus",0,100000),
                      ("commission_pct",0,100),("commission_days",0,3650),
                      ("daily_fee",0,1000),("hold_days",0,365),
                      ("qty_min",1,20000),("qty_max",1,1000000),
                      ("promo_min_coins",0,100000),("promo_max_coins",0,100000),
                      ("promo_max_uses",1,1000000),
                      ("ad_reward_coins",0,100000),("ad_daily_limit",0,1000),
                      ("ad_cooldown_sec",0,86400),
                      ("interstitial_interval_min",0,1440),
                      ("ref_share_ad_cooldown_min",0,1440),
                      ("interstitial_cooldown_min",0,1440),
                      ("auto_inter_enabled",0,1),
                      ("sell_enabled",0,1),
                      ("sell_coins_per_usd",1,100000000),
                      ("sell_min_coins",0,100000000),("reminders_enabled",0,1),
                      ("ad_watch_enabled",0,1),
                      ("streak_save_enabled",0,1),
                      ("task_double_enabled",0,1),
                      ("task_double_cap",0,100000),
                      ("daily_quest_enabled",0,1),
                      ("daily_quest_ads",1,1000),
                      ("daily_quest_coins",0,100000),
                      ("tab_switch_ad_enabled",0,1),
                      ("force_join_enabled",0,1),
                      ("daily_code_enabled",0,1),
                      ("daily_code_coins",0,100000),
                      ("daily_code_hour",0,23),
                      ("daily_code_hour_end",0,24),
                      ("daily_msg_enabled",0,1),
                      ("daily_msg_hour",0,23),
                      ("daily_msg_per_day",1,5),
                      ("daily_msg_hour_end",0,24),
                      ("new_task_msg_enabled",0,1),("mining_enabled",0,1),
                      ("mine_tap_coins",0,1000),("mine_energy_max",10,1000000),
                      ("mine_refill_hours",1,72),("mine_daily_cap",0,10000000),
                      ("mine_upgrade_base",1,1000000),
                      ("mine_refill_ad_limit",0,100),
                      ("swap_open_at",0,4102444800),
                      ("price_base_coins_per_usd",1,100000000),
                      ("price_pool_usd_cents",0,100000000),
                      ("price_base_supply",1,1000000000),
                      ("price_min_e9",1,1000000000),
                      ("price_max_e9",1,1000000000),
                      ("mod_enabled",0,1),("mod_warn_enabled",0,1),
                      ("mod_mute_enabled",0,1),("mod_strikes_limit",1,100),
                      ("mod_mute_hours",1,8760)]:
        num(k, lo, hi)
    if cur["spin_max"] < cur["spin_min"]: cur["spin_max"] = cur["spin_min"]
    if cur.get("spin_max_noad", 0) < cur.get("spin_min_noad", 0):
        cur["spin_max_noad"] = cur["spin_min_noad"]
    if cur["qty_max"] < cur["qty_min"]: cur["qty_max"] = cur["qty_min"]
    if isinstance(new.get("auto_inter_schedule_sec"), list):
        _sched = []
        for _it in new["auto_inter_schedule_sec"][:30]:
            try:
                _v = int(_it)
            except (TypeError, ValueError):
                continue
            if 1 <= _v <= 86400 and _v not in _sched:
                _sched.append(_v)
        if _sched:
            cur["auto_inter_schedule_sec"] = sorted(_sched)
    for _mk in ("mod_words_extra", "mod_words_removed"):
        if _mk in new:
            cur[_mk] = str(new[_mk] or "")[:2000]
    if "announcement" in new:
        cur["announcement"] = str(new["announcement"])[:500]
    if "force_join_channel" in new:
        _ch = str(new["force_join_channel"] or "").strip()
        _ch = _ch.replace("https://t.me/", "").replace("http://t.me/", "")
        _ch = _ch.lstrip("@").split("/")[0].split("?")[0]
        cur["force_join_channel"] = re.sub(r"[^A-Za-z0-9_]", "", _ch)[:64] or "joygramofficial"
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
    if isinstance(new.get("ad_watch_prizes"), list):
        out = []
        for it in new["ad_watch_prizes"][:3]:
            try: out.append(max(0, min(1000000, int(it))))
            except (TypeError, ValueError): pass
        if out: cur["ad_watch_prizes"] = (out + [0, 0, 0])[:3]
    if isinstance(new.get("ad_watch_min_ads"), list):
        out = []
        for it in new["ad_watch_min_ads"][:3]:
            try: out.append(max(0, min(100000, int(it))))
            except (TypeError, ValueError): pass
        if out: cur["ad_watch_min_ads"] = (out + [0, 0, 0])[:3]
    if isinstance(new.get("top_prizes"), list):
        out = []
        for it in new["top_prizes"][:10]:
            try: out.append(max(0, min(100000000, int(it))))
            except (TypeError, ValueError): pass
        if out: cur["top_prizes"] = (out + [0] * 10)[:10]
    if isinstance(new.get("weekly_prizes"), list):
        out = []
        for it in new["weekly_prizes"][:50]:
            try: out.append(max(0, min(1000000, int(it))))
            except (TypeError, ValueError): pass
        if out: cur["weekly_prizes"] = out
    if DATABASE_URL:
        _write_settings_raw(cur)
    return get_settings()

def public_settings(st=None):
    """ইউজারকে দেখানোর মতো সেটিংস — কমিশনের দিন/দৈনিক ফি গোপন থাকে।"""
    st = st or get_settings()
    out = {k: v for k, v in st.items() if k not in ("commission_days", "daily_fee")}
    out["prices"] = {t: st["rewards"][t] + st["margins"][t] for t in st["rewards"]}
    return out

WALLET_PROVIDERS = ["Binance", "Bybit", "OKX", "KuCoin", "MEXC", "Bitget",
                    "Trust Wallet", "MetaMask"]
WALLET_NETWORKS = ["USDT (BEP20)", "USDT (TRC20)", "USDT (TON)"]

def valid_wallet_address(network, address):
    a = (address or "").strip()
    if network == "USDT (BEP20)":
        return bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", a))
    if network == "USDT (TRC20)":
        return bool(re.fullmatch(r"T[1-9A-HJ-NP-Za-km-z]{33}", a))
    if network == "USDT (TON)":
        return bool(re.fullmatch(r"(EQ|UQ|kQ|0Q)[A-Za-z0-9_-]{46}", a))
    return False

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
        want_id = bool(re.match(r"INSERT INTO (campaigns|tasks|history|coin_sales|giveaways|giveaway_candidates)\b", s)) \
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
    # Fast path: schema আগেই তৈরি থাকলে প্রতিটা cold start-এ সব DDL
    # আবার চালানো নয় (Neon ঘুম থেকে উঠতে দেরি হলে balance আটকে যেত)।
    try:
        with db() as c:
            if c.execute("SELECT 1 AS n FROM meta WHERE key='schema_v20261228_price'").fetchone():
                _INIT_DONE = True
                return
    except Exception:  # noqa: BLE001 - meta না থাকলে নিচের পুরো init
        pass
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
            # দৈনিক promo code: দিনে একটাই (dedupe), পোস্টের message id সহ
            """CREATE TABLE IF NOT EXISTS daily_codes(
              day TEXT PRIMARY KEY, code TEXT, expires_at BIGINT,
              message_id BIGINT DEFAULT 0, created BIGINT)""",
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
            # bonus ad-gate: একবারের token, বিজ্ঞাপন শেষের প্রমাণ
            # bonus-gate বিজ্ঞাপন দেখার হিসাব (Top Ad Watchers-এর জন্য);
            # rewarded বিজ্ঞাপন ad_rewards-এই গণনা হয়, অটো (interstitial) নয়
            """CREATE TABLE IF NOT EXISTS ad_views(
              id SERIAL PRIMARY KEY, user_id BIGINT, kind TEXT,
              day TEXT, at BIGINT)""",
            "CREATE INDEX IF NOT EXISTS ad_views_user_day"
            " ON ad_views(user_id, day)",
            """CREATE TABLE IF NOT EXISTS ad_watch_payouts(
              week TEXT, rank INTEGER, user_id BIGINT, coins INTEGER,
              ads INTEGER, at BIGINT, PRIMARY KEY(week, rank))""",
            """CREATE TABLE IF NOT EXISTS ad_nonces(
              nonce TEXT PRIMARY KEY, user_id BIGINT, kind TEXT,
              code TEXT DEFAULT '', expires_at BIGINT,
              used INTEGER NOT NULL DEFAULT 0, created BIGINT)""",
            "ALTER TABLE history ADD COLUMN IF NOT EXISTS type TEXT DEFAULT ''",
            # promo মেয়াদ (দৈনিক code): 0 = মেয়াদ নেই (পুরনো code অক্ষত)
            "ALTER TABLE promos ADD COLUMN IF NOT EXISTS expires_at BIGINT DEFAULT 0",
            "ALTER TABLE promos ADD COLUMN IF NOT EXISTS daily_date TEXT DEFAULT ''",
            """CREATE TABLE IF NOT EXISTS coin_sales(
              id SERIAL PRIMARY KEY, user_id BIGINT, coins BIGINT,
              usd_cents BIGINT, rate BIGINT, provider TEXT, network TEXT,
              address TEXT, status TEXT DEFAULT 'pending',
              created BIGINT, decided_at BIGINT DEFAULT 0)""",
            "CREATE INDEX IF NOT EXISTS coin_sales_user"
            " ON coin_sales(user_id, id DESC)",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS wallet_provider TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS wallet_network TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS wallet_address TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS wallet_saved_at BIGINT DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS lang TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_reminder TEXT DEFAULT ''",
            # দৈনিক সুন্দর মেসেজ: কোন দিন কয়টা গেছে (additive)
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS daily_msg_day TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS daily_msg_count INTEGER NOT NULL DEFAULT 0",
            # নতুন task-এর খবর batch করার queue (additive)
            """CREATE TABLE IF NOT EXISTS task_news_queue(
              id SERIAL PRIMARY KEY, title TEXT, type TEXT DEFAULT '',
              reward INTEGER DEFAULT 0, exclude_id BIGINT DEFAULT 0,
              created BIGINT, sent INTEGER NOT NULL DEFAULT 0)""",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen BIGINT DEFAULT 0",
            # Mining (2026-12-28, additive — পুরনো balance/data অক্ষত)
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_energy BIGINT NOT NULL DEFAULT 1000",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_energy_at BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_power_lvl INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_energy_lvl INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_refill_lvl INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_day TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_today BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_total BIGINT NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_refill_day TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_refills INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS mine_boost_until BIGINT NOT NULL DEFAULT 0",
            """CREATE TABLE IF NOT EXISTS price_history(
              id SERIAL PRIMARY KEY, price_e8 BIGINT, pool_cents BIGINT,
              supply BIGINT, at BIGINT)""",
            # বিজ্ঞাপন দেখে extra spin + দ্বিতীয় daily bonus (additive)
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS extra_spin_day TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS extra_spins INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_daily2 TEXT DEFAULT ''",
            # বাকি বিজ্ঞাপন (additive): streak বাঁচানো + daily quest-এর
            # দিনের হিসাব, task coin দ্বিগুণের record (একবারই/task)
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS streak_saved_day TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS quest_claimed_day TEXT DEFAULT ''",
            """CREATE TABLE IF NOT EXISTS task_doubles(
              user_id BIGINT, task_id INTEGER, coins INTEGER,
              day TEXT, at BIGINT, PRIMARY KEY(user_id, task_id))""",
            # Giveaway ভোট (2026-12-26): channel পোস্টে username বাটনে ভোট
            """CREATE TABLE IF NOT EXISTS giveaways(
              id SERIAL PRIMARY KEY, title TEXT, prize TEXT,
              ends_at BIGINT DEFAULT 0, status TEXT DEFAULT 'draft',
              channel TEXT DEFAULT 'joygramofficial',
              message_id BIGINT DEFAULT 0, is_demo INTEGER DEFAULT 0,
              created BIGINT)""",
            """CREATE TABLE IF NOT EXISTS giveaway_candidates(
              id SERIAL PRIMARY KEY, giveaway_id INTEGER, username TEXT,
              adjust BIGINT NOT NULL DEFAULT 0,
              UNIQUE(giveaway_id, username))""",
            """CREATE TABLE IF NOT EXISTS giveaway_votes(
              giveaway_id INTEGER, user_id BIGINT, candidate_id INTEGER,
              at BIGINT, PRIMARY KEY(giveaway_id, user_id))""",
            """CREATE TABLE IF NOT EXISTS giveaway_adjust_log(
              id SERIAL PRIMARY KEY, giveaway_id INTEGER,
              candidate_id INTEGER, delta BIGINT, reason TEXT, at BIGINT)""",
            # সব user-কে একসাথে transfer: একই পাঠানো দুইবার যেন না হয়
            # Force-join gate: chat_member webhook থেকে membership সঙ্গে সঙ্গে
            # DB-তে, যাতে app খুললে API call ছাড়াই প্রায় সঙ্গে সঙ্গে সিদ্ধান্ত হয়
            """CREATE TABLE IF NOT EXISTS channel_members(
              channel TEXT, user_id BIGINT, status TEXT,
              member INTEGER NOT NULL DEFAULT 0, at BIGINT,
              PRIMARY KEY(channel, user_id))""",
            """CREATE TABLE IF NOT EXISTS admin_transfers(
              idempotency_key TEXT PRIMARY KEY, admin_id BIGINT,
              amount_each BIGINT, recipients INTEGER, total BIGINT,
              at BIGINT)""",
        ]:
            c.execute(stmt)
        c.execute("INSERT INTO promos(code,coins,max_uses) VALUES('JOY50',100,1000)"
                  " ON CONFLICT (code) DO NOTHING")
        # একবারের: JOY50 -> 100 coin (মূল 50-এর দুই গুণ), used/redemption অক্ষত।
        # meta flag থাকলে আর ছোঁয়া হয় না (admin পরে বদলালে সেটাই থাকবে)।
        if not c.execute("SELECT 1 AS n FROM meta WHERE key='joy50_100'"
                         ).fetchone():
            c.execute("UPDATE promos SET coins=100"
                      " WHERE code='JOY50' AND coins IN (50,250)")
            c.execute("INSERT INTO meta(key,value) VALUES('joy50_100','1')"
                      " ON CONFLICT (key) DO NOTHING")
        if c.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == 0:
            c.executemany(
                "INSERT INTO tasks(type,title,link,chat_id,reward) VALUES(?,?,?,?,?)",
                SEED_TASKS,
            )
        c.execute("INSERT INTO meta(key,value) VALUES('schema_v20261228_price','1')"
                  " ON CONFLICT (key) DO NOTHING")
    _INIT_DONE = True


def tg_api(method, payload=None, timeout=20):
    if not BOT_TOKEN:
        return {"ok": False, "description": "BOT_TOKEN not set"}
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
        data=json.dumps(payload or {}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        # Telegram-এর আসল error লেখা body-তে থাকে (যেমন
        # "message is not modified") — সেটা পড়ে ফেরত দাও
        try:
            return json.loads(e.read())
        except Exception:  # noqa: BLE001
            return {"ok": False, "description": str(e)}
    except Exception as e:  # noqa: BLE001 - report to caller
        return {"ok": False, "description": str(e)}


# ── Force-join gate: channel-এ join না হলে app খুলবে না ──
# বট channel-এর admin না থাকলে getChatMember fail করে — তখন fail-open
# (app খুলবে), নাহলে সব user আটকে যাবে। Admin panel-এ সতর্কতা দেখায়।
_GATE_CACHE = {}          # (channel, uid) -> (at, member_bool)
_GATE_BOT_CACHE = {"at": 0, "data": None}
_GATE_LAST_ERROR = {"at": 0, "error": ""}

def gate_channel(st=None):
    st = st or get_settings()
    ch = str(st.get("force_join_channel") or "joygramofficial").strip()
    ch = ch.replace("https://t.me/", "").lstrip("@").split("/")[0]
    return re.sub(r"[^A-Za-z0-9_]", "", ch) or "joygramofficial"

_GATE_WEBHOOK_OK = {"done": False}

def _gate_ensure_webhook():
    """chat_member update যেন webhook-এ আসে — প্রতি cold start-এ একবার।"""
    if _GATE_WEBHOOK_OK["done"] or not (BOT_TOKEN and PUBLIC_URL):
        return
    _GATE_WEBHOOK_OK["done"] = True
    try:
        tg_api("setWebhook", {"url": PUBLIC_URL + "/webhook/" + WEBHOOK_SECRET,
               "allowed_updates": ["message", "edited_message", "chat_member",
                                   "pre_checkout_query", "callback_query"]},
               timeout=4)
    except Exception:  # noqa: BLE001
        pass

def gate_member_save(channel, uid, status):
    """membership DB-তে রাখো (webhook join/leave + API যাচাই দুটো থেকেই)।"""
    member = 1 if status in ("member", "administrator", "creator",
                             "restricted") else 0
    try:
        init_db()
        with db() as c:
            c.execute(
                "INSERT INTO channel_members(channel,user_id,status,member,at)"
                " VALUES(?,?,?,?,?) ON CONFLICT(channel,user_id) DO UPDATE SET"
                " status=EXCLUDED.status, member=EXCLUDED.member,"
                " at=EXCLUDED.at",
                (channel.lower(), int(uid), status or "", member,
                 int(time.time())))
    except Exception:  # noqa: BLE001 - DB fail হলে gate API পথে চলবে
        pass
    return bool(member)

def _gate_member_db(channel, uid):
    """DB-তে থাকা membership: (member_bool, at) অথবা None।"""
    try:
        init_db()
        with db() as c:
            row = c.execute(
                "SELECT member, at FROM channel_members"
                " WHERE channel=? AND user_id=?",
                (channel.lower(), int(uid))).fetchone()
        if row:
            return bool(row["member"]), int(row["at"] or 0)
    except Exception:  # noqa: BLE001
        pass
    return None

def _gate_error_kind(desc):
    """getChatMember error-এর ধরন: 'not_admin' (বট admin নয়/channel নেই —
    fail-open), 'not_member' (user-ই নেই = member নয়), 'network' (সাময়িক)।"""
    d = str(desc or "").lower()
    if any(x in d for x in ("member list is inaccessible", "chat not found",
                            "bot is not a member", "not enough rights",
                            "have no rights", "chat_admin_required",
                            "bot was kicked", "bot was blocked")):
        return "not_admin"
    if "user not found" in d or "participant_id_invalid" in d:
        return "not_member"
    return "network"

def gate_status(uid, fresh=False):
    """{enabled, channel, member, blocked, error}
    member: True/False, অথবা None = যাচাই করা যায়নি।
    - প্রতিবার app খুললে fresh check (frontend fresh=1 পাঠায়); cache শুধু
      ৫ সেকেন্ডের dedupe, যাতে leave করার পর পুরনো ফলাফলে ঢুকতে না পারে।
    - বট সত্যিই channel admin না হলে fail-open (সবাই আটকে যাবে নাহলে)।
    - সাময়িক network error হলে একবার retry; তবু fail হলে blocked
      (gate স্ক্রিনে আবার check), সরাসরি ঢুকিয়ে দেওয়া নয়।"""
    st = get_settings()
    ch = gate_channel(st)
    out = {"enabled": bool(st.get("force_join_enabled", 1)),
           "channel": ch, "member": True, "blocked": False, "error": ""}
    if not out["enabled"] or uid in ADMIN_IDS:
        return out
    if not BOT_TOKEN:
        out["member"] = None
        out["error"] = "BOT_TOKEN not set"
        return out
    key = (ch, int(uid))
    now = time.time()
    _gate_ensure_webhook()
    if not fresh:
        # app খোলা: DB-তে membership থাকলে API call ছাড়াই সঙ্গে সঙ্গে
        # সিদ্ধান্ত (join/leave webhook দিয়ে DB update হয়)। ৬ ঘণ্টার বেশি
        # পুরনো হলে একবার API দিয়ে মিলিয়ে নেওয়া হয়।
        hit = _gate_member_db(ch, uid)
        if hit and now - hit[1] < 6 * 3600:
            out["member"] = hit[0]
            out["blocked"] = not hit[0]
            return out
    res = None
    for attempt in range(2):          # network error হলে একবার retry
        res = tg_api("getChatMember",
                     {"chat_id": "@" + ch, "user_id": int(uid)}, timeout=4)
        if res.get("ok"):
            break
        if _gate_error_kind(res.get("description")) != "network":
            break
    if not res.get("ok"):
        desc = str(res.get("description") or "getChatMember failed")[:200]
        kind = _gate_error_kind(desc)
        _GATE_LAST_ERROR.update(at=now, error=desc)
        out["error"] = desc
        if kind == "not_member":
            gate_member_save(ch, uid, "left")
            _GATE_CACHE[key] = (now, False)
            out["member"] = False
            out["blocked"] = True
        elif kind == "not_admin":
            out["member"] = None      # fail-open + admin panel-এ সতর্কতা
            out["blocked"] = False
        else:
            # সাময়িক সমস্যা: বট admin নয় বলে জানা থাকলেই fail-open,
            # নাহলে আটকে রেখে আবার check করতে বলা হবে
            bot_known_not_admin = bool(
                _GATE_BOT_CACHE.get("data")
                and _GATE_BOT_CACHE["data"].get("channel") == ch
                and _GATE_BOT_CACHE["data"].get("bot_admin") is False)
            out["member"] = None
            out["blocked"] = not bot_known_not_admin
        return out
    status = (res.get("result") or {}).get("status")
    member = gate_member_save(ch, uid, status)
    _GATE_CACHE[key] = (now, member)
    out["member"] = member
    out["blocked"] = not member
    return out

def gate_bot_status():
    """বট নিজে channel-এর admin কিনা — admin panel-এর সতর্কতার জন্য।"""
    st = get_settings()
    ch = gate_channel(st)
    now = time.time()
    if _GATE_BOT_CACHE["data"] and now - _GATE_BOT_CACHE["at"] < 60 \
            and _GATE_BOT_CACHE["data"].get("channel") == ch:
        return _GATE_BOT_CACHE["data"]
    out = {"enabled": bool(st.get("force_join_enabled", 1)), "channel": ch,
           "bot_admin": None, "bot_status": "", "error": _GATE_LAST_ERROR["error"]}
    if BOT_TOKEN:
        me = tg_api("getMe", timeout=4)
        bot_id = ((me.get("result") or {}).get("id")) if me.get("ok") else None
        if bot_id:
            res = tg_api("getChatMember", {"chat_id": "@" + ch, "user_id": bot_id}, timeout=4)
            if res.get("ok"):
                out["bot_status"] = (res.get("result") or {}).get("status") or ""
                out["bot_admin"] = out["bot_status"] in ("administrator", "creator")
            else:
                out["bot_admin"] = False
                out["error"] = str(res.get("description") or "")[:200]
        else:
            out["error"] = str(me.get("description") or "getMe failed")[:200]
    _GATE_BOT_CACHE.update(at=now, data=out)
    return out


# ── Giveaway ভোট: channel পোস্টে username বাটন, এক ID এক ভোট ──
# ভোট দিতে channel-এ join আবশ্যক (getChatMember)। Admin ভোট +/− করতে
# পারবে — এই নিয়ম পোস্টেই লেখা থাকে, গোপন নয়।
_GA_EDIT_AT = {}   # giveaway_id -> শেষ edit-এর সময় (rate-limit)

def ga_clean_username(u):
    u = str(u or "").strip().lstrip("@")
    u = re.sub(r"[^A-Za-z0-9_]", "", u)[:32]
    return u

def ga_load(gid):
    with db() as c:
        g = c.execute("SELECT * FROM giveaways WHERE id=?", (gid,)).fetchone()
        if not g:
            return None, []
        g = dict(g)
        cands = [dict(r) for r in c.execute(
            """SELECT gc.id, gc.username, gc.adjust,
                 (SELECT COUNT(*) FROM giveaway_votes v
                   WHERE v.candidate_id=gc.id) AS real_votes
               FROM giveaway_candidates gc WHERE gc.giveaway_id=?
               ORDER BY gc.id""", (gid,))]
    for cd in cands:
        cd["votes"] = max(0, int(cd["real_votes"]) + int(cd["adjust"] or 0))
    return g, cands

def ga_ends_text(g):
    if not g.get("ends_at"):
        return ""
    dt = datetime.fromtimestamp(int(g["ends_at"]), TZ)
    return dt.strftime("%d %b %Y, %I:%M %p") + " (ঢাকা সময় / Dhaka time)"

def ga_post_text(g, cands):
    # জয়ের নির্দেশ (2026-12-27): ভোট পোস্টে কোনো লেখা নয়, শুধু
    # username বাটন — 🎁/বিন্দু কিছুই নয়, লেখা সম্পূর্ণ অদৃশ্য
    # (zero-width অক্ষর, Telegram text ছাড়া message নেয় না)।
    # Leave নিলে ভোট মুছবে — এই সতর্কতা ভোটে click করলে popup-এ
    # জানানো হয়, পোস্টে নয়। Admin-ক্ষমতার ঘোষণা আলাদা পোস্টে।
    return "\u200b\u2060"

def ga_edit_posts_invisible():
    """চলমান সব ভোট পোস্ট edit করে লেখা অদৃশ্য করো (delete নয়,
    ভোটের হিসাব অক্ষত)। ফলাফলের তালিকা ফেরত।"""
    if not BOT_TOKEN or not DATABASE_URL:
        return False, "bot/db configured নয়"
    init_db()
    with db() as c:
        gids = [r["id"] for r in c.execute(
            "SELECT id FROM giveaways WHERE message_id IS NOT NULL"
            " AND status='open' ORDER BY id")]
    out = []
    for gid in gids:
        g, cands = ga_load(gid)
        if not g or not g.get("message_id"):
            continue
        res = tg_api("editMessageText",
                     {"chat_id": "@" + (g["channel"] or "joygramofficial"),
                      "message_id": int(g["message_id"]),
                      "text": ga_post_text(g, cands), "parse_mode": "HTML",
                      "reply_markup": ga_keyboard(g, cands)})
        ok = bool(res.get("ok")) or \
            "not modified" in str(res.get("description", ""))
        out.append({"channel": g["channel"],
                    "link": "https://t.me/%s/%d" % (g["channel"],
                                                    g["message_id"]),
                    "ok": ok,
                    "error": "" if ok else
                    str(res.get("description") or "")[:200]})
    return all(o["ok"] for o in out) if out else False, out

def _ga_esc(t):
    return (str(t or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))

def ga_keyboard(g, cands):
    # এক লাইনে ২টা বাটন (জয়ের নির্দেশ)
    btns = [{"text": "🗳 @" + cd["username"] + " — " + str(cd["votes"]),
             "callback_data": "gv:%d:%d" % (g["id"], cd["id"])}
            for cd in cands]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    # মজার বাটন (জয়ের নির্দেশ 2026-12-27): ভোট নয়, চাপলে শুধু উত্তর
    rows.append([{"text": "থামুন 🔴", "callback_data": "gvstop"}])
    return {"inline_keyboard": rows}

def ga_ensure_webhook():
    """callback_query যেন webhook-এ আসে (আগের allowed_updates-এ ছিল না)।"""
    if BOT_TOKEN and PUBLIC_URL:
        tg_api("setWebhook", {"url": PUBLIC_URL + "/webhook/" + WEBHOOK_SECRET,
               "allowed_updates": ["message", "edited_message", "chat_member",
                                   "pre_checkout_query", "callback_query"]})

def ga_publish(gid):
    """Channel-এ পোস্ট দাও (আগে থাকলে edit)। (ok, link_or_error)"""
    g, cands = ga_load(gid)
    if not g:
        return False, "giveaway পাওয়া যায়নি"
    if not cands:
        return False, "আগে প্রার্থী username যোগ করো"
    ga_ensure_webhook()
    payload = {"chat_id": "@" + (g["channel"] or "joygramofficial"),
               "text": ga_post_text(g, cands), "parse_mode": "HTML",
               "reply_markup": ga_keyboard(g, cands)}
    if g.get("message_id"):
        res = tg_api("editMessageText",
                     dict(payload, message_id=int(g["message_id"])))
        if res.get("ok") or "not modified" in str(res.get("description", "")):
            return True, "https://t.me/%s/%d" % (g["channel"], g["message_id"])
        # edit fail (পোস্ট মুছে গেছে?) — নতুন পোস্ট দাও
    res = tg_api("sendMessage", payload)
    if not res.get("ok"):
        return False, str(res.get("description") or "পোস্ট হয়নি")[:200]
    mid = (res.get("result") or {}).get("message_id")
    with db() as c:
        c.execute("UPDATE giveaways SET message_id=? WHERE id=?", (mid, gid))
    return True, "https://t.me/%s/%d" % (g["channel"], mid)

def ga_refresh_post(gid, force=False):
    """ভোট বদলালে পোস্টের সংখ্যা update (৫ সেকেন্ডে একবারের বেশি নয়)।"""
    now = time.time()
    if not force and now - _GA_EDIT_AT.get(gid, 0) < 5:
        return
    _GA_EDIT_AT[gid] = now
    g, cands = ga_load(gid)
    if not g or not g.get("message_id"):
        return
    tg_api("editMessageText",
           {"chat_id": "@" + (g["channel"] or "joygramofficial"),
            "message_id": int(g["message_id"]),
            "text": ga_post_text(g, cands), "parse_mode": "HTML",
            "reply_markup": ga_keyboard(g, cands)})

def ga_remove_votes_on_leave(channel, uid):
    """জয়ের নিয়ম (2026-12-27): ভোট চলা channel ছাড়লে তার আসল
    ভোট মুছে যাবে। শুধু ওই channel-এর খোলা (মেয়াদ বাকি) giveaway;
    admin-এর adjust করা সংখ্যায় হাত পড়বে না (adjust আলাদা কলামে)।
    আবার join করে ভোট দিলে নতুন ভোট পড়বে, কারণ পুরোনোটা আর নেই।"""
    channel = str(channel or "").strip().lstrip("@").lower()
    if not channel or not uid:
        return []
    init_db()
    now = int(time.time())
    with db() as c:
        gids = [r["id"] for r in c.execute(
            """SELECT g.id FROM giveaways g
               JOIN giveaway_votes v ON v.giveaway_id=g.id
               WHERE LOWER(g.channel)=? AND v.user_id=?
                 AND g.status='open'
                 AND (COALESCE(g.ends_at,0)=0 OR g.ends_at>?)""",
            (channel, int(uid), now))]
        for gid in gids:
            c.execute(
                "DELETE FROM giveaway_votes"
                " WHERE giveaway_id=? AND user_id=?",
                (gid, int(uid)))
    for gid in gids:
        ga_refresh_post(gid, force=True)
    return gids

def ga_handle_vote(cq):
    """Channel পোস্টের বাটন চাপলে। সব উত্তর callback popup-এ।"""
    cq_id = cq.get("id")
    frm = cq.get("from") or {}
    uid = frm.get("id")
    bn = str(frm.get("language_code") or "").startswith("bn")
    def answer(text, alert=False):
        tg_api("answerCallbackQuery", {"callback_query_id": cq_id,
               "text": text, "show_alert": alert})
    if str(cq.get("data") or "") == "gvstop":
        return answer("আমি আপনার কথা শুনবো না", True)
    try:
        _, gid_s, cid_s = str(cq.get("data") or "").split(":")
        gid, cid = int(gid_s), int(cid_s)
    except Exception:
        return answer("⚠️ ভুল অনুরোধ" if bn else "⚠️ Invalid request", True)
    g, cands = ga_load(gid)
    cand = next((x for x in cands if x["id"] == cid), None)
    if not g or not cand:
        return answer("⚠️ এই giveaway আর নেই" if bn
                      else "⚠️ This giveaway no longer exists", True)
    if g["status"] != "open" or (g.get("ends_at") and time.time() > g["ends_at"]):
        return answer("⏰ ভোট শেষ হয়ে গেছে" if bn else "⏰ Voting has ended", True)
    # channel membership আবশ্যক — যাচাই fail হলে ভোট নেওয়া হবে না
    res = tg_api("getChatMember",
                 {"chat_id": "@" + (g["channel"] or "joygramofficial"),
                  "user_id": int(uid)})
    status = (res.get("result") or {}).get("status") if res.get("ok") else None
    if status not in ("member", "administrator", "creator", "restricted"):
        return answer(("📢 আগে @" + g["channel"] + " channel-এ join করো, "
                       "তারপর ভোট দাও") if bn else
                      ("📢 Join @" + g["channel"] + " first, then vote"), True)
    with db() as c:
        prev = c.execute(
            """SELECT v.candidate_id, gc.username FROM giveaway_votes v
               JOIN giveaway_candidates gc ON gc.id=v.candidate_id
               WHERE v.giveaway_id=? AND v.user_id=?""", (gid, uid)).fetchone()
        if prev:
            return answer(
                "✅ You already voted for @" + prev["username"] +
                ". If you leave the channel, your vote will be deleted.",
                True)
        c.execute("INSERT INTO giveaway_votes(giveaway_id,user_id,"
                  "candidate_id,at) VALUES(?,?,?,?)",
                  (gid, uid, cid, int(time.time())))
    # জয়ের নির্দেশ: ভোটে click করলেই সহজ ইংরেজিতে জানাও —
    # channel থেকে leave নিলে ভোট মুছে যাবে (দুই channel-এই)
    answer("🎉 Vote counted for @" + cand["username"] +
           ". If you leave the channel, your vote will be deleted.", True)
    ga_refresh_post(gid)

def ga_result_text(g, cands):
    ranked = sorted(cands, key=lambda x: -x["votes"])
    lines = []
    if g.get("is_demo"):
        lines.append("🧪 <b>DEMO ফলাফল / Demo result</b> — আসল নয়")
        lines.append("")
    lines.append("🏆 <b>" + _ga_esc(g["title"]) + " — ফলাফল / Result</b>")
    lines.append("🎁 পুরস্কার / Prize: <b>" + _ga_esc(g["prize"]) + "</b>")
    lines.append("")
    medals = ["🥇", "🥈", "🥉"]
    for i, cd in enumerate(ranked):
        lines.append((medals[i] if i < 3 else "▫️") + " @" + cd["username"]
                     + " — <b>" + str(cd["votes"]) + "</b> ভোট/votes")
    if ranked:
        lines.append("")
        lines.append("🎉 বিজয়ী / Winner: <b>@" + ranked[0]["username"] + "</b>")
    return "\n".join(lines)

def ga_demo_seed_once():
    """একবারই: ৫টা demo username দিয়ে demo giveaway বানিয়ে channel-এ
    পোস্ট। meta flag দিয়ে আটকানো, পরে no-op। জয় admin panel থেকে
    demo বন্ধ/মুছে আসলটা শুরু করতে পারবে।"""
    if not BOT_TOKEN or not DATABASE_URL:
        return
    try:
        init_db()
        with db() as c:
            if c.execute("SELECT 1 AS n FROM meta WHERE key='ga_demo_v1'"
                         ).fetchone():
                return
            row = c.execute("SELECT id, message_id FROM giveaways"
                            " WHERE is_demo=1 ORDER BY id LIMIT 1").fetchone()
            if row and row["message_id"]:
                c.execute("INSERT INTO meta(key,value) VALUES('ga_demo_v1',?)"
                          " ON CONFLICT (key) DO NOTHING",
                          (str(row["message_id"]),))
                return
            if row:
                gid = row["id"]
            else:
                cur = c.execute(
                    "INSERT INTO giveaways(title,prize,ends_at,status,"
                    "channel,is_demo,created) VALUES(?,?,?,?,?,1,?)",
                    ("200 Stars Giveaway", "200 ⭐ Stars",
                     int(time.time()) + 3 * 86400, "open",
                     gate_channel(), int(time.time())))
                gid = cur.lastrowid
                for i in range(1, 6):
                    c.execute("INSERT INTO giveaway_candidates"
                              "(giveaway_id,username) VALUES(?,?)"
                              " ON CONFLICT (giveaway_id, username) DO NOTHING",
                              (gid, "demo_user%d" % i))
        ok, info = ga_publish(gid)
        with db() as c:
            if ok:
                c.execute("INSERT INTO meta(key,value) VALUES('ga_demo_v1',?)"
                          " ON CONFLICT (key) DO NOTHING", (info,))
            else:
                c.execute("INSERT INTO meta(key,value) VALUES('ga_demo_err',?)"
                          " ON CONFLICT (key) DO UPDATE"
                          " SET value=EXCLUDED.value", (info,))
    except Exception:
        pass

def ga_demo_restyle_once():
    """একবারই: demo পোস্টটা নতুন ছোট ধরনে (২ বাটন/লাইন) edit।
    meta flag দিয়ে আটকানো, পরে no-op। Demo মুছে ফেলা থাকলে কিছু নয়।"""
    if not BOT_TOKEN or not DATABASE_URL:
        return
    try:
        init_db()
        with db() as c:
            if c.execute("SELECT 1 AS n FROM meta WHERE key='ga_demo_v2'"
                         ).fetchone():
                return
            row = c.execute("SELECT id FROM giveaways WHERE is_demo=1"
                            " AND message_id IS NOT NULL"
                            " ORDER BY id LIMIT 1").fetchone()
        if row:
            ga_publish(row["id"])   # একই পোস্ট edit, নতুন পোস্ট নয়
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES('ga_demo_v2',?)"
                      " ON CONFLICT (key) DO NOTHING", (str(int(time.time())),))
    except Exception:
        pass

def ga_demo_expand_once():
    """একবারই: demo-তে ১০টা demo username (৫ লাইনে ২টা করে) সাজিয়ে
    একই demo পোস্ট edit। meta flag দিয়ে আটকানো, পরে no-op।"""
    if not BOT_TOKEN or not DATABASE_URL:
        return
    try:
        init_db()
        with db() as c:
            if c.execute("SELECT 1 AS n FROM meta WHERE key='ga_demo_v3'"
                         ).fetchone():
                return
            row = c.execute("SELECT id FROM giveaways WHERE is_demo=1"
                            " AND message_id IS NOT NULL"
                            " ORDER BY id LIMIT 1").fetchone()
            if row:
                for i in range(1, 11):
                    c.execute("INSERT INTO giveaway_candidates"
                              "(giveaway_id,username) VALUES(?,?)"
                              " ON CONFLICT (giveaway_id, username)"
                              " DO NOTHING", (row["id"], "demo_user%d" % i))
        if row:
            ga_publish(row["id"])   # একই পোস্ট edit, নতুন পোস্ট নয়
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES('ga_demo_v3',?)"
                      " ON CONFLICT (key) DO NOTHING", (str(int(time.time())),))
    except Exception:
        pass

def ga_demo_delete_once():
    """একবারই: জয়ের নির্দেশে demo giveaway ভোট পোস্ট channel থেকে
    মুছে demo DB record পরিষ্কার। meta flag দিয়ে আটকানো, পরে no-op।
    শুধু is_demo=1 — আসল giveaway ছোঁয়া হয় না।"""
    if not BOT_TOKEN or not DATABASE_URL:
        return
    try:
        init_db()
        with db() as c:
            if c.execute("SELECT 1 AS n FROM meta WHERE key='ga_demo_del_v1'"
                         ).fetchone():
                return
            rows = [dict(r) for r in c.execute(
                "SELECT id, channel, message_id FROM giveaways"
                " WHERE is_demo=1")]
        for g in rows:
            if g.get("message_id"):
                tg_api("deleteMessage",
                       {"chat_id": "@" + (g["channel"] or "joygramofficial"),
                        "message_id": int(g["message_id"])})
            with db() as c:
                c.execute("DELETE FROM giveaway_votes WHERE giveaway_id=?",
                          (g["id"],))
                c.execute("DELETE FROM giveaway_adjust_log"
                          " WHERE giveaway_id=?", (g["id"],))
                c.execute("DELETE FROM giveaway_candidates"
                          " WHERE giveaway_id=?", (g["id"],))
                c.execute("DELETE FROM giveaways WHERE id=? AND is_demo=1",
                          (g["id"],))
        with db() as c:
            # demo seed/restyle/expand যেন আবার তৈরি না করে
            for k in ("ga_demo_v1", "ga_demo_v2", "ga_demo_v3",
                      "ga_demo_del_v1"):
                c.execute("INSERT INTO meta(key,value) VALUES(?,?)"
                          " ON CONFLICT (key) DO NOTHING",
                          (k, str(int(time.time()))))
    except Exception:
        pass

GA_500_CANDIDATES = [
    "Thedarknight0777", "ronybhai1900", "khjoy90", "Mahadiowner",
    "Jimiixz", "parves999", "shahid946", "Farhan20900",
    "Muniyachowdhury", "Mahabub292", "whoami799", "kevintomru",
    "Rahat9078", "comebackrj", "M_WALIULLAH", "farzana_ak",
    "OWNER_SHAWON0", "Jannatul_Ferdous5", "Mim_Apu7", "Tanha_Akter1",
    "ASM_OWNER_SHAWON", "ASM_Admin_Rashad", "Nayeem9089",
    "Husburkwilliams", "abdul_hafez_7", "relax_bhai_17", "farisramil",
    "Dev_X_rishi", "opanan18", "gloriakell",
]  # ৩০ জন — এক লাইনে ২টা করে মোট ১৫ লাইন (জয়ের নির্দেশ 2026-12-27)

def ga_500_seed_once():
    """একবারই: জয়ের ৫০০ Stars giveaway ভোট — ৩০ প্রার্থী, শুধু
    username বাটন (body 🎁), @joygramofficial-এ পোস্ট, ভোট খোলা
    (শেষের সময় নেই, admin panel থেকে জয় বন্ধ/ফলাফল করবে)।
    meta flag দিয়ে আটকানো, দ্বিতীয়বার no-op (আগের link ফেরত)।"""
    if not BOT_TOKEN or not DATABASE_URL:
        return False, "bot/db configured নয়"
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE key='ga_500_v1'"
                         ).fetchone()
        if done:
            return True, done["value"]
        row = c.execute(
            "SELECT id, message_id FROM giveaways WHERE is_demo=0"
            " AND prize=? ORDER BY id LIMIT 1",
            ("500 ⭐ Stars",)).fetchone()
        if row:
            gid = row["id"]
        else:
            cur = c.execute(
                "INSERT INTO giveaways(title,prize,ends_at,status,"
                "channel,is_demo,created) VALUES(?,?,0,'open',?,0,?)",
                ("500 Stars Giveaway", "500 ⭐ Stars",
                 gate_channel(), int(time.time())))
            gid = cur.lastrowid
        for u in GA_500_CANDIDATES:
            c.execute("INSERT INTO giveaway_candidates"
                      "(giveaway_id,username) VALUES(?,?)"
                      " ON CONFLICT (giveaway_id, username) DO NOTHING",
                      (gid, u))
        c.execute("UPDATE giveaways SET status='open', ends_at=0,"
                  " prize='500 ⭐ Stars' WHERE id=?", (gid,))
    ok, info = ga_publish(gid)
    if ok:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES('ga_500_v1',?)"
                      " ON CONFLICT (key) DO NOTHING", (info,))
    return ok, info

def ga_500_repost_once():
    """একবারই (2026-12-27): 🎁 ছাড়া ভোট পোস্ট আবার দাও — পুরোনো
    পোস্ট থাকলে delete, ভোটের হিসাব নতুন করে শুরু, একই ৩০ প্রার্থী।
    meta flag ga_500_v2 দিয়ে আটকানো, দ্বিতীয়বার নতুন link ফেরত।"""
    if not BOT_TOKEN or not DATABASE_URL:
        return False, "bot/db configured নয়"
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE key='ga_500_v2'"
                         ).fetchone()
        if done:
            return True, done["value"]
        row = c.execute(
            "SELECT id, message_id, channel FROM giveaways"
            " WHERE is_demo=0 AND prize=? ORDER BY id LIMIT 1",
            ("500 ⭐ Stars",)).fetchone()
        if row:
            gid, old_mid = row["id"], row["message_id"]
            channel = row["channel"] or "joygramofficial"
        else:
            cur = c.execute(
                "INSERT INTO giveaways(title,prize,ends_at,status,"
                "channel,is_demo,created) VALUES(?,?,0,'open',?,0,?)",
                ("500 Stars Giveaway", "500 ⭐ Stars",
                 gate_channel(), int(time.time())))
            gid, old_mid, channel = cur.lastrowid, None, gate_channel()
        for u in GA_500_CANDIDATES:
            c.execute("INSERT INTO giveaway_candidates"
                      "(giveaway_id,username) VALUES(?,?)"
                      " ON CONFLICT (giveaway_id, username) DO NOTHING",
                      (gid, u))
        # ভোটের হিসাব নতুন করে শুরু
        c.execute("DELETE FROM giveaway_votes WHERE giveaway_id=?", (gid,))
        c.execute("DELETE FROM giveaway_adjust_log WHERE giveaway_id=?",
                  (gid,))
        c.execute("UPDATE giveaway_candidates SET adjust=0"
                  " WHERE giveaway_id=?", (gid,))
        c.execute("UPDATE giveaways SET status='open', ends_at=0,"
                  " prize='500 ⭐ Stars', message_id=NULL WHERE id=?",
                  (gid,))
    if old_mid:
        # পুরোনো পোস্ট থাকলে মুছে দাও (আগেই মোছা থাকলে error উপেক্ষা)
        tg_api("deleteMessage", {"chat_id": "@" + channel,
                                 "message_id": int(old_mid)})
    ok, info = ga_publish(gid)
    if ok:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES('ga_500_v2',?)"
                      " ON CONFLICT (key) DO NOTHING", (info,))
            c.execute("UPDATE meta SET value=? WHERE key='ga_500_v1'",
                      (info,))
    return ok, info

# ── একই ৫০০ Stars ভোট @freeapk24 channel-এও (জয়ের নির্দেশ
# 2026-12-27): আলাদা giveaway, আলাদা ভোটের হিসাব, ওই channel-এ
# join আবশ্যক। @joygramofficial-এর পোস্টে হাত পড়বে না।
# পোস্ট যাবে 2026-12-27 18:00 ঢাকা সময়ের আগে নয়।
GA_FREEAPK24_AT = 1798372800  # 2026-12-27 18:00 Asia/Dhaka

def ga_freeapk24_bot_status():
    """@joygrom_bot @freeapk24-এ admin কিনা।"""
    out = {"channel": "freeapk24", "bot_admin": False, "bot_status": ""}
    if not BOT_TOKEN:
        out["error"] = "BOT_TOKEN not set"
        return out
    me = tg_api("getMe", {}, timeout=6)
    bot_id = (me.get("result") or {}).get("id") if me.get("ok") else None
    if not bot_id:
        out["error"] = str(me.get("description") or "getMe failed")[:200]
        return out
    res = tg_api("getChatMember",
                 {"chat_id": "@freeapk24", "user_id": bot_id}, timeout=6)
    if res.get("ok"):
        out["bot_status"] = (res.get("result") or {}).get("status") or ""
        out["bot_admin"] = out["bot_status"] in ("administrator", "creator")
    else:
        out["error"] = str(res.get("description") or "")[:200]
    return out

def ga_delete_official_vote_post():
    """জয়ের নির্দেশ (2026-12-27): @freeapk24-এ ভোট পোস্ট সফল হলেই
    @joygramofficial-এর ভোট পোস্ট delete হবে। ভোটের হিসাব DB-তে
    থাকবে, শুধু channel পোস্ট মুছবে ও ওই ভোট বন্ধ হবে।"""
    init_db()
    with db() as c:
        rows = c.execute(
            "SELECT id, message_id FROM giveaways WHERE is_demo=0"
            " AND channel='joygramofficial' AND message_id IS NOT NULL"
        ).fetchall()
    for r in rows:
        tg_api("deleteMessage", {"chat_id": "@joygramofficial",
                                 "message_id": int(r["message_id"])})
        with db() as c:
            c.execute("UPDATE giveaways SET message_id=NULL,"
                      " status='closed' WHERE id=?", (r["id"],))
    return len(rows)

def ga_500_freeapk24_once():
    """একবারই: ৫০০ Stars ভোট @freeapk24-এ পোস্ট (meta flag আটকানো)।
    সময়ের আগে ডাকলে scheduled জানিয়ে ফেরত, পোস্ট নয়।
    পোস্ট সফল হলেই @joygramofficial-এর ভোট পোস্ট delete হবে।"""
    if not BOT_TOKEN or not DATABASE_URL:
        return False, "bot/db configured নয়"
    init_db()
    with db() as c:
        done = c.execute(
            "SELECT value FROM meta WHERE key='ga_500_freeapk24_v1'"
        ).fetchone()
        if done:
            ga_delete_official_vote_post()
            return True, done["value"]
    if time.time() < GA_FREEAPK24_AT:
        return False, "scheduled:2026-12-27 18:00 Asia/Dhaka"
    st = ga_freeapk24_bot_status()
    if not st.get("bot_admin"):
        return False, ("bot_admin_needed:@freeapk24 status="
                       + str(st.get("bot_status") or st.get("error") or "?"))
    with db() as c:
        row = c.execute(
            "SELECT id, message_id FROM giveaways WHERE is_demo=0"
            " AND channel='freeapk24' ORDER BY id LIMIT 1").fetchone()
        if row:
            gid = row["id"]
        else:
            cur = c.execute(
                "INSERT INTO giveaways(title,prize,ends_at,status,"
                "channel,is_demo,created) VALUES(?,?,0,'open',?,0,?)",
                ("500 Stars Giveaway", "500 ⭐ Stars",
                 "freeapk24", int(time.time())))
            gid = cur.lastrowid
        for u in GA_500_CANDIDATES:
            c.execute("INSERT INTO giveaway_candidates"
                      "(giveaway_id,username) VALUES(?,?)"
                      " ON CONFLICT (giveaway_id, username) DO NOTHING",
                      (gid, u))
        c.execute("UPDATE giveaways SET status='open', ends_at=0,"
                  " prize='500 ⭐ Stars' WHERE id=?", (gid,))
    ok, info = ga_publish(gid)
    if ok:
        with db() as c:
            c.execute("INSERT INTO meta(key,value)"
                      " VALUES('ga_500_freeapk24_v1',?)"
                      " ON CONFLICT (key) DO NOTHING", (info,))
        # @freeapk24 পোস্ট সফল — এবার official channel-এরটা মুছো
        ga_delete_official_vote_post()
    return ok, info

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
            row = dict(row)
            lang = str(tg_user.get("language_code", "") or "")[:8]
            now = int(time.time())
            if ((name and (row["name"] != name or row["username"] != tg_user.get("username", "")))
                    or (lang and row.get("lang") != lang)
                    or now - int(row.get("last_seen") or 0) > 3600):
                c.execute("UPDATE users SET name=?,username=?,lang=?,last_seen=? WHERE id=?",
                          (name or row["name"], tg_user.get("username", "") or row["username"],
                           lang or row.get("lang") or "", now, uid))
                row = dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
            return row, False
        referrer = None
        sp = str(tg_user.get("_start_param", ""))
        if sp.startswith("ref_") and sp[4:].isdigit() and int(sp[4:]) != uid:
            cand = int(sp[4:])
            if c.execute("SELECT 1 AS n FROM users WHERE id=?", (cand,)).fetchone():
                referrer = cand
        c.execute(
            "INSERT INTO users(id,name,username,balance,referrer,created,lang,last_seen)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (uid, name, tg_user.get("username", ""), 0, referrer, int(time.time()),
             str(tg_user.get("language_code", "") or "")[:8], int(time.time())),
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
               f"🎉 তোমার রেফারেল লিংকে {name or 'একজন বন্ধু'} যোগ দিয়েছে! "
               f"বন্ধু প্রথম টাস্ক শেষ করলেই তুমি পাবে 🪙 "
               f"{get_settings()['ref_first_task_bonus']} Joy Coin বোনাস।"})
    return user, True

# ── Bonus ad-gate (daily / spin / promo / milestone) ──
# User bonus-এ ক্লিক করলে আগে /api/ad/start থেকে একবারের nonce নেয়,
# Adsgram বিজ্ঞাপন দেখে, তারপর nonce সহ claim করে। Nonce ছাড়া claim
# reject — API সরাসরি ডেকে বিজ্ঞাপন ছাড়া bonus নেওয়া যায় না।
# এই বিজ্ঞাপনে আলাদা 20 coin নয় (bonus-টাই পুরস্কার, double নয়) এবং
# দিনের 20টা rewarded limit-এ গণনা হয় না (নাহলে limit শেষ হলে bonus
# আটকে যেত)। Daily/spin দিনে একবার, promo একবার/code — সেটাই সীমা।
AD_GATE_KINDS = ("daily", "spin", "promo", "milestone", "spin_extra", "daily2",
                 "streak_save", "task_double", "mine_refill", "mine_boost")
AD_GATE_TTL = 180        # nonce মেয়াদ (সেকেন্ড)
AD_GATE_MIN_AGE = 3      # বিজ্ঞাপন দেখতে অন্তত এত সেকেন্ড লাগবেই
AD_GATE_NOFILL_AGE = 8   # বিজ্ঞাপন না থাকলে (no-fill) অপেক্ষার পর claim

def ad_gate_issue(uid, kind, code=""):
    """একবারের nonce দেয়। একই kind-এর অব্যবহৃত nonce থাকলে সেটাই ফেরত।"""
    now = int(time.time())
    with db() as c:
        row = c.execute(
            "SELECT nonce FROM ad_nonces WHERE user_id=? AND kind=? AND code=?"
            " AND used=0 AND expires_at>? ORDER BY created DESC LIMIT 1",
            (uid, kind, code, now)).fetchone()
        if row:
            return row["nonce"]
        nonce = secrets.token_urlsafe(24)
        c.execute("INSERT INTO ad_nonces(nonce,user_id,kind,code,expires_at,"
                  "used,created) VALUES(?,?,?,?,?,0,?)",
                  (nonce, uid, kind, code, now + AD_GATE_TTL, now))
        # পুরনো মেয়াদোত্তীর্ণ nonce পরিষ্কার (টেবিল ছোট রাখতে)
        c.execute("DELETE FROM ad_nonces WHERE expires_at<?", (now - 86400,))
    return nonce

def ad_gate_consume(uid, kind, nonce, code="", nofill=False):
    """Nonce যাচাই করে একবারই consume করে। (ok, error) ফেরত দেয়।"""
    nonce = str(nonce or "").strip()
    if not nonce:
        return False, "আগে বিজ্ঞাপন দেখে bonus নাও 📺"
    now = int(time.time())
    with db() as c:
        row = c.execute("SELECT * FROM ad_nonces WHERE nonce=?",
                        (nonce,)).fetchone()
        if not row or row["user_id"] != uid or row["kind"] != kind \
                or (row["code"] or "") != code:
            return False, "আগে বিজ্ঞাপন দেখে bonus নাও 📺"
        if row["used"]:
            return False, "এই bonus আগেই নেওয়া হয়েছে"
        if row["expires_at"] < now:
            return False, "সময় শেষ — আবার বিজ্ঞাপন দেখে চেষ্টা করো 📺"
        if not get_settings().get("adsgram_reward_block_id"):
            min_age = 0  # বিজ্ঞাপনই চালু নেই — user আটকাবে না
        else:
            min_age = AD_GATE_NOFILL_AGE if nofill else AD_GATE_MIN_AGE
        wait = min_age - (now - int(row["created"] or now))
        if wait > 0:
            return False, f"একটু অপেক্ষা করো — {wait} সেকেন্ড পর আবার"
        cur = c.execute(
            "UPDATE ad_nonces SET used=1 WHERE nonce=? AND user_id=?"
            " AND kind=? AND used=0 AND expires_at>=?",
            (nonce, uid, kind, now))
        if cur.rowcount == 0:
            return False, "এই bonus আগেই নেওয়া হয়েছে"
        if not nofill and get_settings().get("adsgram_reward_block_id"):
            # সত্যিই বিজ্ঞাপন দেখেছে — Top Ad Watchers-এ গণনা হবে।
            # no-fill/বিজ্ঞাপন বন্ধ থাকলে গণনা নয়।
            c.execute("INSERT INTO ad_views(user_id,kind,day,at)"
                      " VALUES(?,?,?,?)", (uid, kind, today_str(), now))
    return True, ""

def ad_watched(nofill):
    """সত্যিই বিজ্ঞাপন দেখা হয়েছে কিনা — no-fill বা বিজ্ঞাপন বন্ধ থাকলে
    কম পরিমাণ, বিজ্ঞাপন দেখলেই বেশি পরিমাণ।"""
    return not nofill and bool(get_settings().get("adsgram_reward_block_id"))

def extra_spins_used(user, today):
    """আজ কয়টা extra spin নেওয়া হয়েছে (server-side হিসাব)।"""
    if (user.get("extra_spin_day") or "") != today:
        return 0
    return int(user.get("extra_spins") or 0)

def streak_at_risk(user, today=None):
    """Streak ভাঙার মুখে কিনা: streak ছিল, কিন্তু last_daily আজ/গতকাল
    নয় (দুই দিন আগে বা তার বেশি) — আজ bonus নিলে streak 1 থেকে শুরু
    হতো। বিজ্ঞাপন দেখে বাঁচানো যায় (দিনে একবার)।"""
    today = today or today_str()
    if not get_settings().get("streak_save_enabled", 1):
        return False
    if int(user.get("streak") or 0) <= 0:
        return False
    last = user.get("last_daily") or ""
    if not last or last >= (datetime.now(TZ) - timedelta(days=1)).strftime("%Y-%m-%d"):
        return False
    if (user.get("streak_saved_day") or "") == today:
        return False
    return True

def quest_progress(uid, today=None):
    """আজ সত্যিই দেখা বিজ্ঞাপন: rewarded (ad_rewards) + bonus-gate
    (ad_views)। no-fill গণনা হয় না (ওগুলো কোনো table-এই ওঠে না),
    quest বোনাস নিজেও গণনায় আসে না।"""
    today = today or today_str()
    with db() as c:
        n = c.execute(
            "SELECT (SELECT COUNT(*) FROM ad_rewards WHERE user_id=? AND day=?)"
            " + (SELECT COUNT(*) FROM ad_views WHERE user_id=? AND day=?) AS n",
            (uid, today, uid, today)).fetchone()["n"]
    return int(n)

def task_double_state(uid, task_id):
    """(যোগ্য কিনা, দ্বিগুণ coin, error) — task শেষের ২৪ ঘণ্টার মধ্যে,
    প্রতিটা completion-এ একবারই, cap admin setting।"""
    st = get_settings()
    if not st.get("task_double_enabled", 1):
        return False, 0, "দ্বিগুণ এখন বন্ধ আছে"
    cap = int(st.get("task_double_cap", 100))
    if cap <= 0:
        return False, 0, "দ্বিগুণ এখন বন্ধ আছে"
    with db() as c:
        row = c.execute(
            "SELECT t.reward, x.at FROM completions x"
            " JOIN tasks t ON t.id=x.task_id"
            " WHERE x.user_id=? AND x.task_id=?", (uid, task_id)).fetchone()
        if not row:
            return False, 0, "আগে task-টা শেষ করো"
        if int(time.time()) - int(row["at"] or 0) > 86400:
            return False, 0, "দ্বিগুণের সময় শেষ (task শেষের ২৪ ঘণ্টার মধ্যে)"
        if c.execute("SELECT 1 AS n FROM task_doubles"
                     " WHERE user_id=? AND task_id=?",
                     (uid, task_id)).fetchone():
            return False, 0, "এই task-এর coin আগেই দ্বিগুণ করা হয়েছে"
    return True, min(int(row["reward"] or 0), cap), ""

# ── Mining (2026-12-28): tap করে Joy Coin, energy, upgrade ──
def mine_params(user, st=None):
    st = st or get_settings()
    power_lvl = int(user.get("mine_power_lvl") or 0)
    energy_lvl = int(user.get("mine_energy_lvl") or 0)
    refill_lvl = int(user.get("mine_refill_lvl") or 0)
    base = max(1, int(st.get("mine_upgrade_base", 500)))
    boost = int(user.get("mine_boost_until") or 0) > int(time.time())
    return {
        "boost": boost,
        "power": max(1, int(st.get("mine_tap_coins", 1))) * (1 + power_lvl) * (2 if boost else 1),
        "energy_max": max(10, int(st.get("mine_energy_max", 1000))) + 500 * energy_lvl,
        "refill_sec": max(3600, int(st.get("mine_refill_hours", 6)) * 3600 - refill_lvl * 1800),
        "power_lvl": power_lvl, "energy_lvl": energy_lvl, "refill_lvl": refill_lvl,
        "costs": {"power": base * (power_lvl + 1) ** 2,
                  "energy": int(base * 0.8) * (energy_lvl + 1) ** 2,
                  "refill": int(base * 1.2) * (refill_lvl + 1) ** 2},
        "daily_cap": int(st.get("mine_daily_cap", 2000)),
    }

def mine_state(user, st=None):
    st = st or get_settings()
    prm = mine_params(user, st)
    now = int(time.time())
    energy = int(user.get("mine_energy") if user.get("mine_energy") is not None else prm["energy_max"])
    at = int(user.get("mine_energy_at") or 0)
    if at == 0 or now - at >= prm["refill_sec"]:
        energy = prm["energy_max"]; at = now
    energy = max(0, min(energy, prm["energy_max"]))
    today = today_str()
    mine_today = int(user.get("mine_today") or 0) if (user.get("mine_day") or "") == today else 0
    refills = int(user.get("mine_refills") or 0) if (user.get("mine_refill_day") or "") == today else 0
    return {"enabled": bool(st.get("mining_enabled", 1)),
            "energy": energy, "energy_max": prm["energy_max"],
            "power": prm["power"], "power_lvl": prm["power_lvl"],
            "energy_lvl": prm["energy_lvl"], "refill_lvl": prm["refill_lvl"],
            "costs": prm["costs"], "daily_cap": prm["daily_cap"],
            "today": mine_today, "total": int(user.get("mine_total") or 0),
            "refill_in": max(0, prm["refill_sec"] - (now - at)) if energy < prm["energy_max"] else 0,
            "refill_ad_limit": int(st.get("mine_refill_ad_limit", 5)),
            "refills_today": refills, "boost": prm["boost"],
            "boost_until": int(user.get("mine_boost_until") or 0), "_energy_at": at}

def mine_public(user, st=None):
    ms = mine_state(user, st); ms.pop("_energy_at", None); return ms


# ── Estimated swap rate (2026-12-28): ভুয়া/random দাম নয় ──
# দাম = (base pool + ad income pool) / (base supply + আসল coin supply)
# base pool এমনভাবে ধরা যাতে pool=0, supply=0 হলে দাম = base rate।

# ---------- comment/group bad-word moderation ----------
BAD_WORDS = [
    # বাংলা
    "মাগী","মাগি","খানকি","বেশ্যা","চুদি","চোদা","বাল","শালা","শালি","হারামজাদা",
    "কুত্তা","কুত্তি","শুয়োর","গাধা","বদমাইশ","লুচ্চা","নষ্টা","পতিতা","রেন্ডি",
    "মাদারচোদ","বোনচোদ","খানকির","চুতমারানি","ভোদা","ধন","লেওড়া","গু খা",
    # ছদ্মরূপে গালি (2026-12-28: "মাদারবোর্ডেরদের" ধরা পড়েনি বলে যোগ)
    "মাদারবোর্ড","মাদারবোড","মাদারফাকার","মাদারচুদ","মাদারচোদা","বোনচুদ",
    "বাইঞ্চোদ","বাইনচোদ","খানকিরপোলা","খানকিরছেলে","মাগীরপোলা","মাগিরপোলা",
    "চুদির","চোদার","চুদাচুদি","হোগামারা","হোগা","পুটকি","গুদমারা","গুদ",
    "শুয়োরেরবাচ্চা","কুত্তারবাচ্চা","হারামিরবাচ্চা","জারজ","ল্যাওড়া","নুনু",
    # Roman Bangla
    "magi","khanki","beshya","chudi","choda","madarchod","bonchod","baler",
    "shala","shali","haramjada","kutta","kutti","shuor","gadha","luchcha",
    "rendi","chutmarani","vodha","leora","khankir","bal","sala","putki",
    "chudbo","chudbi","chudse","gaand","gand","lund","bhosdi","randi",
    "motherbord","matherbord","madarbord","motherchod","madarchud",
    "maderchod","banchod","bainchod","khankirpola","magirpola","hogamara",
    "putkimara","chudachudi","jaroj","shuorerbaccha","kuttarbaccha",
    # English (সঠিক "motherboard" একা নয় — শুধু ছদ্ম বানান উপরে)
    "fuck","fucking","fucker","shit","bitch","bastard","asshole","dick",
    "pussy","whore","slut","motherfucker","nigger","nigga","porn","sex video",
    "fuk","fck","phuck","biatch","motherfuker",
]

def _mod_normalize(text):
    t = (text or "").lower()
    for a, b in (("0","o"),("1","i"),("@","a"),("$","s"),("3","e"),
                 ("ph","f")):
        t = t.replace(a, b)
    t = re.sub(r"[\u200b-\u200f\ufeff]", "", t)
    t = t.replace("\u09bc", "")  # ড়/ড়-এর নুকতা: বোর্ড = বোড একই ধরা
    return t

def _mod_squash(text):
    """space/dot/চিহ্ন বাদ + একই অক্ষরের পুনরাবৃত্তি একটায় নামানো।
    f.u.c.k, f u c k, fuuuck, মা দা র বো র্ড — সব এক রূপে আসে।"""
    s = re.sub(r"[^a-z\u0980-\u09ff]", "", _mod_normalize(text))
    return re.sub(r"(.)\1+", r"\1", s)

def mod_find_bad(text, st=None):
    st = st or get_settings()
    removed = {w.strip().lower() for w in
               re.split(r"[,\n]", str(st.get("mod_words_removed") or "")) if w.strip()}
    extra = [w.strip().lower() for w in
             re.split(r"[,\n]", str(st.get("mod_words_extra") or "")) if w.strip()]
    words = [w for w in BAD_WORDS if w not in removed] + extra
    t = _mod_normalize(text)
    squashed = _mod_squash(text)
    # এক-অক্ষরের token জোড়া দিলে f u c k ধরনের ফাঁকি ধরা পড়ে,
    # কিন্তু "salam"-এর ভেতরের "sala" ধরা পড়ে না
    singles = "".join(tok for tok in re.split(r"[^a-z\u0980-\u09ff]+", t)
                      if len(tok) == 1)
    singles = re.sub(r"(.)\1+", r"\1", singles)
    token_squashed = {_mod_squash(tok)
                      for tok in re.split(r"[^a-z\u0980-\u09ff]+", t) if tok}
    for w in words:
        wn = _mod_normalize(w)
        if not wn:
            continue
        if " " in wn:
            if wn in t or _mod_squash(wn) in squashed:
                return w
            continue
        if re.search(r"(?<![a-z\u0980-\u09ff])" + re.escape(wn) +
                     r"(?![a-z\u0980-\u09ff])", t):
            return w
        ws = _mod_squash(wn)
        # লম্বা শব্দ: suffix সহ (মাদারবোর্ডেরদের) ও ফাঁকি (f.u.c.k/fuuuck)
        if len(ws) >= 5 and ws in squashed:
            return w
        # ছোট শব্দ: আলাদা অক্ষরে (f u c k) বা অক্ষর টেনে (fuuuck)
        if len(ws) >= 3 and ws in singles:
            return w
        if len(ws) >= 4 and ws in token_squashed:
            return w
    return None

def mod_handle_group_message(msg):
    """Group/comment-এ খারাপ শব্দ হলে delete; admin-দের নয়। True = handled."""
    chat = msg.get("chat") or {}
    if chat.get("type") not in ("group", "supergroup"):
        return False
    frm = msg.get("from") or {}
    uid = frm.get("id")
    if not uid or frm.get("is_bot") or msg.get("sender_chat"):
        return True
    if uid in ADMIN_IDS:
        return True
    text = msg.get("text") or msg.get("caption") or ""
    if not text:
        return True
    st = get_settings()
    if not int(st.get("mod_enabled", 1)):
        return True
    bad = mod_find_bad(text, st)
    if not bad:
        return True
    # admin-দের message delete নয়
    try:
        r = tg_api("getChatMember", {"chat_id": chat["id"], "user_id": uid})
        status = ((r or {}).get("result") or {}).get("status")
        if status in ("administrator", "creator"):
            return True
    except Exception:  # noqa: BLE001
        pass
    tg_api("deleteMessage", {"chat_id": chat["id"],
                             "message_id": msg.get("message_id")})
    ensure_schema()
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS mod_strikes("
                  "user_id INTEGER PRIMARY KEY, count INTEGER DEFAULT 0,"
                  " last_at INTEGER DEFAULT 0)")
        row = c.execute("SELECT count FROM mod_strikes WHERE user_id=?",
                        (uid,)).fetchone()
        count = (int(row["count"]) if row else 0) + 1
        c.execute("INSERT OR REPLACE INTO mod_strikes(user_id,count,last_at)"
                  " VALUES(?,?,?)", (uid, count, int(time.time())))
    limit = max(1, int(st.get("mod_strikes_limit", 3)))
    name = frm.get("first_name") or "বন্ধু"
    if count >= limit:
        if int(st.get("mod_warn_enabled", 1)):
            tg_api("sendMessage", {"chat_id": chat["id"], "text":
                f"⚠️ {name}, খারাপ শব্দ ব্যবহার করায় তোমার {count}টা message "
                f"delete হয়েছে। আর করলে mute হতে পারো। সবাই ভদ্রভাবে কথা বলো 🙏"})
        if int(st.get("mod_mute_enabled", 0)):
            hours = max(1, int(st.get("mod_mute_hours", 24)))
            tg_api("restrictChatMember", {
                "chat_id": chat["id"], "user_id": uid,
                "permissions": {"can_send_messages": False},
                "until_date": int(time.time()) + hours * 3600})
        with db() as c:
            c.execute("UPDATE mod_strikes SET count=0 WHERE user_id=?", (uid,))
    return True

def estimated_price(st=None):
    """JoyGram swap rate: admin-এর range-এর ভেতরে, ad pool ও supply অনুযায়ী।
    pool বাড়লে দাম বাড়ে, supply বাড়লে কমে; range-এর বাইরে কখনো নয়।"""
    st = st or get_settings()
    pmin = max(1, int(st.get("price_min_e9", 3987))) / 1e9
    pmax = max(pmin, int(st.get("price_max_e9", 39870)) / 1e9)
    admin_pool = max(0, int(st.get("price_pool_usd_cents", 0))) / 100.0
    with db() as c:
        supply = int(c.execute(
            "SELECT COALESCE(SUM(balance),0) AS n FROM users WHERE balance>0"
        ).fetchone()["n"])
        ads_today = int(c.execute(
            "SELECT (SELECT COUNT(*) FROM ad_rewards WHERE day=?)"
            " + (SELECT COUNT(*) FROM ad_views WHERE day=?) AS n",
            (today_str(), today_str())).fetchone()["n"])
        last = c.execute("SELECT * FROM price_history ORDER BY id DESC LIMIT 1").fetchone()
    # আজকের ad থেকে আনুমানিক আয় (~$0.0017/ad, আগের Adsgram হিসাব)
    pool_usd = admin_pool + ads_today * 0.0017
    mid = (pmin + pmax) / 2.0
    ratio = pool_usd / max(1, supply)
    t = ratio / (ratio + mid) if ratio > 0 else 0.0
    target = pmin + (pmax - pmin) * t
    now = int(time.time())
    if last:
        last_price = int(last["price_e8"]) / 1e9
        # পুরনো scale-এর point range-এর বাইরে হলে mid থেকে শুরু
        if not (pmin * 0.5 <= last_price <= pmax * 2):
            last_price = mid
        dt = max(0, now - int(last["at"]))
        import math
        alpha = 1 - math.exp(-dt / 300.0)  # smooth movement
        price = last_price + (target - last_price) * alpha
    else:
        price = target if pool_usd > 0 else mid
    price = max(pmin, min(pmax, price))
    return {"price_usd": price, "target_usd": target,
            "coins_per_usd": (1.0 / price if price else 0),
            "pool_usd": pool_usd, "supply": supply, "ads_today": ads_today,
            "price_min": pmin, "price_max": pmax}

def price_payload():
    cur = estimated_price()
    now = int(time.time())
    price_e8 = int(round(cur["price_usd"] * 1000000000))  # e9 precision, column name পুরনো
    with db() as c:
        last = c.execute("SELECT * FROM price_history ORDER BY id DESC LIMIT 1").fetchone()
        if not last or now - int(last["at"]) >= 30:
            c.execute("INSERT INTO price_history(price_e8,pool_cents,supply,at)"
                      " VALUES(?,?,?,?)",
                      (price_e8, int(round(cur["pool_usd"] * 100)),
                       cur["supply"], now))
        rows = [dict(r) for r in c.execute(
            "SELECT price_e8,at FROM price_history ORDER BY id DESC LIMIT 300")]
    rows.reverse()
    hist = [{"p": r["price_e8"] / 1000000000.0, "at": r["at"]} for r in rows
            if cur["price_min"] * 0.5 <= r["price_e8"] / 1e9 <= cur["price_max"] * 2]
    day_ago = [h for h in hist if h["at"] <= now - 86400]
    ref = day_ago[-1]["p"] if day_ago else (hist[0]["p"] if hist else cur["price_usd"])
    change = ((cur["price_usd"] - ref) / ref * 100.0) if ref else 0.0
    st = get_settings()
    return {"ok": True, "price_usd": cur["price_usd"],
            "coins_per_usd": cur["coins_per_usd"], "pool_usd": cur["pool_usd"],
            "supply": cur["supply"], "ads_today": cur["ads_today"],
            "price_min": cur["price_min"], "price_max": cur["price_max"],
            "change_24h_pct": change, "history": hist,
            "swap_open_at": int(st.get("swap_open_at") or 0),
            "estimated": True}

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


# ── Weekly Top Ad Watchers ──
# সপ্তাহ: সোমবার 00:00 (ঢাকা) থেকে রবিবার শেষ। গণনা: rewarded বিজ্ঞাপন
# (ad_rewards) + bonus-gate বিজ্ঞাপন (ad_views)। অটো interstitial নয়।
def ad_week_bounds(now=None):
    """(week_key, start_day, end_day, ends_at_epoch) — চলমান সপ্তাহ।"""
    now = now or datetime.now(TZ)
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)
    sunday = monday + timedelta(days=6)
    return (monday.strftime("%Y-%m-%d"), monday.strftime("%Y-%m-%d"),
            sunday.strftime("%Y-%m-%d"),
            int((monday + timedelta(days=7)).timestamp()))

def ad_watch_standings(start_day, end_day, limit=3):
    """সপ্তাহে বিজ্ঞাপন দেখার হিসাব অনুযায়ী সেরা user-রা।"""
    with db() as c:
        rows = [dict(r) for r in c.execute(
            """SELECT u.id, u.name, COALESCE(a.n,0)+COALESCE(g.n,0) AS ads
               FROM users u
               LEFT JOIN (SELECT user_id, COUNT(*) AS n, MAX(at) AS last_at
                          FROM ad_rewards
                          WHERE day>=? AND day<=? GROUP BY user_id) a
                 ON a.user_id=u.id
               LEFT JOIN (SELECT user_id, COUNT(*) AS n, MAX(at) AS last_at
                          FROM ad_views
                          WHERE day>=? AND day<=? GROUP BY user_id) g
                 ON g.user_id=u.id
               WHERE u.banned=0 AND COALESCE(a.n,0)+COALESCE(g.n,0)>0
               ORDER BY ads DESC,
                        GREATEST(COALESCE(a.last_at,0), COALESCE(g.last_at,0)) ASC,
                        u.id ASC LIMIT ?""",
            (start_day, end_day, start_day, end_day, limit))]
    return rows

def ad_watch_my(uid, start_day, end_day):
    """নিজের সপ্তাহের/আজকের বিজ্ঞাপন সংখ্যা ও অবস্থান।"""
    today = today_str()
    with db() as c:
        def cnt(table, lo, hi):
            return c.execute(
                f"SELECT COUNT(*) AS n FROM {table}"
                " WHERE user_id=? AND day>=? AND day<=?",
                (uid, lo, hi)).fetchone()["n"]
        week_ads = cnt("ad_rewards", start_day, end_day) + cnt("ad_views", start_day, end_day)
        today_ads = cnt("ad_rewards", today, today) + cnt("ad_views", today, today)
        ahead = c.execute(
            """SELECT COUNT(*) AS n FROM (
                 SELECT u.id, COALESCE(a.n,0)+COALESCE(g.n,0) AS ads
                 FROM users u
                 LEFT JOIN (SELECT user_id, COUNT(*) AS n FROM ad_rewards
                            WHERE day>=? AND day<=? GROUP BY user_id) a
                   ON a.user_id=u.id
                 LEFT JOIN (SELECT user_id, COUNT(*) AS n FROM ad_views
                            WHERE day>=? AND day<=? GROUP BY user_id) g
                   ON g.user_id=u.id
                 WHERE u.banned=0) t WHERE t.ads>?""",
            (start_day, end_day, start_day, end_day, week_ads)).fetchone()["n"]
    return {"week_ads": int(week_ads), "today_ads": int(today_ads),
            "rank": int(ahead) + 1 if week_ads else 0}

def ad_watch_payout(now=None):
    """গত সপ্তাহের Top 3 Ad Watchers-কে অটো পুরস্কার (সোমবার থেকে যেকোনো
    সময় periodic job-এ)। ad_watch_payouts PRIMARY KEY(week,rank) দিয়ে
    double-payment অসম্ভব — দ্বিতীয়বার চালালে কিছুই হয় না।"""
    st = get_settings()
    if not st.get("ad_watch_enabled", 1):
        return []
    now = now or datetime.now(TZ)
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)
    prev_start = monday - timedelta(days=7)
    week_key = prev_start.strftime("%Y-%m-%d")
    start_day = week_key
    end_day = (prev_start + timedelta(days=6)).strftime("%Y-%m-%d")
    prizes = (list(st.get("ad_watch_prizes") or [1000, 500, 300])
              + [0, 0, 0])[:3]
    min_ads = (list(st.get("ad_watch_min_ads") or [100, 50, 30])
               + [0, 0, 0])[:3]
    top = ad_watch_standings(start_day, end_day, 3)
    paid = []
    for i, u in enumerate(top):
        coins = int(prizes[i])
        # Rank অনুযায়ী শর্ত: ১ম ≥১০০, ২য় ≥৫০, ৩য় ≥৩০ বিজ্ঞাপন।
        # শর্ত পূরণ না হলে ওই rank-এর পুরস্কার দেওয়া হয় না, পরের
        # জনকে সরিয়েও দেওয়া হয় না — rank যার, শর্তও তার।
        if coins <= 0 or int(u["ads"]) < max(1, int(min_ads[i])):
            continue
        with db() as c:
            cur = c.execute(
                "INSERT INTO ad_watch_payouts(week,rank,user_id,coins,ads,at)"
                " VALUES(?,?,?,?,?,?) ON CONFLICT (week,rank) DO NOTHING",
                (week_key, i + 1, u["id"], coins, int(u["ads"]),
                 int(time.time())))
            if cur.rowcount == 0:
                continue  # আগেই দেওয়া হয়েছে
        credit(u["id"], coins, f"📺 সাপ্তাহিক Top Ad Watcher পুরস্কার (#{i+1})")
        tg_api("sendMessage", {"chat_id": u["id"], "text":
               f"🏆 অভিনন্দন! গত সপ্তাহে সবচেয়ে বেশি বিজ্ঞাপন দেখে "
               f"#{i+1} হয়েছো ({int(u['ads'])}টা বিজ্ঞাপন) — "
               f"🪙 {coins} Joy Coin পুরস্কার পেয়েছো! 🎉"})
        paid.append((u["id"], i + 1, coins))
    return paid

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


# ── Retention reminder: দিনে সর্বোচ্চ ১টা message/user ──
REMINDER_TEXTS = {
    "bn": {
        "daily": "🎁 তোমার আজকের daily bonus ready — 🪙 {bonus} Joy Coin! বিজ্ঞাপন দেখে নিয়ে নাও, সঙ্গে spin-এ {spin_max} পর্যন্ত আর নতুন task-ও আছে। 👥 বন্ধু ডাকলে দুজনেই {ref_bonus} coin বোনাস! 🔄 {sell_min} coin হলেই swap — live Swap rate app-এ!",
        "streak": "🔥 তোমার {streak} দিনের streak ভাঙতে যাচ্ছে! আজ check-in করলেই streak বাঁচবে আর bonus পাবে।",
        "task": "🆕 নতুন task এসেছে! 🪙 {reward} Joy Coin আয় করো — অ্যাপ খুলে দেখো।",
        "btn": "🚀 অ্যাপ খোলো",
    },
    "en": {
        "daily": "🎁 Your daily bonus is ready — 🪙 {bonus} Joy Coin! Watch a short ad to claim it, plus spin up to {spin_max} and new tasks. 👥 Invite a friend and you both get {ref_bonus} coins! 🔄 Swap from {sell_min} coins — live Swap rate in the app!",
        "streak": "🔥 Your {streak}-day streak is about to break! Check in today to save it and get your bonus.",
        "task": "🆕 A new task is here! Earn 🪙 {reward} Joy Coin — open the app to see it.",
        "btn": "🚀 Open App",
    },
}

def _reminder_lang(user):
    return "bn" if str(user.get("lang") or "").startswith("bn") else "en"

def send_reminder(user, kind, **fmt):
    """একজন user-কে reminder পাঠায়, তবে দিনে ১টার বেশি কখনো নয়।
    last_reminder আগে mark করা হয় যাতে একসাথে দুই জায়গা থেকে ডাকলেও
    double message না যায়।"""
    st = get_settings()
    if not st.get("reminders_enabled", 1):
        return False
    today = today_str()
    uid = user["id"]
    if uid in ADMIN_IDS:
        return False
    with db() as c:
        cur = c.execute(
            "UPDATE users SET last_reminder=? WHERE id=? AND banned=0"
            " AND (last_reminder IS NULL OR last_reminder!=?)",
            (today, uid, today))
        if cur.rowcount == 0:
            return False
    t = REMINDER_TEXTS[_reminder_lang(user)]
    fmt.setdefault("bonus", st.get("daily_bonus", 25))
    fmt.setdefault("spin_max", st.get("spin_max", 40))
    fmt.setdefault("ref_bonus", st.get("ref_join_bonus", 200))
    _min = max(1, int(st.get("sell_min_coins", 15000)))
    _usd = _min / max(1, int(st.get("sell_coins_per_usd", 7500)))
    fmt.setdefault("sell_min", f"{_min:,}")
    fmt.setdefault("sell_usd", ("%.2f" % _usd).rstrip("0").rstrip("."))
    payload = {"chat_id": uid, "text": t[kind].format(**fmt)}
    if PUBLIC_URL:
        payload["reply_markup"] = {"inline_keyboard": [[
            {"text": t["btn"], "web_app": {"url": PUBLIC_URL.split("?")[0].rstrip("/") + "/?v=20261229b"}}]]}
    return bool(tg_api("sendMessage", payload).get("ok"))

def reminder_job():
    """সন্ধ্যায় (ঢাকা ১৮টা–২২টা) যারা আজ daily bonus নেয়নি তাদের মনে করায়।
    Streak থাকলে streak-সতর্কতা, নাহলে daily bonus reminder — একজনকে
    দিনে মাত্র ১টা (send_reminder-এই সীমা বসানো)।"""
    now = datetime.now(TZ)
    if not (18 <= now.hour < 22):
        return
    if not get_settings().get("reminders_enabled", 1):
        return
    today = today_str()
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    with db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id,lang,last_daily,streak FROM users WHERE banned=0"
            " AND (last_daily IS NULL OR last_daily!=?)"
            " AND (last_reminder IS NULL OR last_reminder!=?)"
            " ORDER BY id LIMIT 500", (today, today))]
    for u in rows:
        try:
            if u.get("last_daily") == yesterday and int(u.get("streak") or 0) >= 2:
                send_reminder(u, "streak", streak=int(u["streak"]))
            else:
                send_reminder(u, "daily")
        except Exception:  # noqa: BLE001 - একজন fail করলে বাকিরা চলবে
            pass

def _task_news_text(items):
    lines_bn, lines_en = [], []
    for it in items[:5]:
        title = re.sub(r"[<>&]", "", str(it.get("title") or "নতুন task"))[:80]
        lines_bn.append(f"• {title} — 🪙 {int(it.get('reward') or 0)} coin")
        lines_en.append(f"• {title} — 🪙 {int(it.get('reward') or 0)} coins")
    extra = len(items) - 5
    if extra > 0:
        lines_bn.append(f"• আরও {extra}টা নতুন কাজ!")
        lines_en.append(f"• Plus {extra} more new tasks!")
    return ("🆕 নতুন কাজ এসেছে! তাড়াতাড়ি শেষ করে coin নাও:\n"
            + "\n".join(lines_bn)
            + "\n\n🆕 New task is here! Finish it fast and earn coins:\n"
            + "\n".join(lines_en))

def flush_task_news(force=False):
    """Queue-তে জমা নতুন task-এর খবর এক মেসেজে সবাইকে পাঠায়।
    প্রথমটা সঙ্গে সঙ্গে, পরের ১০ মিনিটের মধ্যে এলে একসঙ্গে batch।"""
    if not get_settings().get("new_task_msg_enabled", 1):
        return 0
    init_db()
    now = int(time.time())
    with db() as c:
        row = c.execute("SELECT value FROM meta WHERE key='task_news_at'").fetchone()
        last = int(row["value"]) if row else 0
        items = [dict(r) for r in c.execute(
            "SELECT * FROM task_news_queue WHERE sent=0 ORDER BY id LIMIT 50")]
        if not items:
            return 0
        if not force and last and now - last < 600:
            return 0
        ids = [it["id"] for it in items]
        c.execute("UPDATE task_news_queue SET sent=1 WHERE id IN (%s)"
                  % ",".join("?" * len(ids)), tuple(ids))
        c.execute("INSERT INTO meta(key,value) VALUES('task_news_at',?)"
                  " ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                  (str(now),))
        exclude = {int(it.get("exclude_id") or 0) for it in items}
        rows = [dict(r) for r in c.execute(
            "SELECT id FROM users WHERE banned=0 ORDER BY id LIMIT 500")]
    payload_base = {"text": _task_news_text(items)}
    if PUBLIC_URL:
        payload_base["reply_markup"] = {"inline_keyboard": [[
            {"text": "🚀 অ্যাপ খোলো / Open App",
             "web_app": {"url": PUBLIC_URL.split("?")[0].rstrip("/") + "/?v=20261229b"}}]]}
    sent = 0
    for u in rows:
        if u["id"] in exclude or u["id"] in ADMIN_IDS:
            continue
        try:
            if tg_api("sendMessage", dict(payload_base, chat_id=u["id"])).get("ok"):
                sent += 1
        except Exception:  # noqa: BLE001 - block করা user সামলে চলবে
            pass
    return sent

def notify_new_task(reward, exclude_id=None, title="", ttype=""):
    """নতুন task/campaign এলেই সব user-কে bn+en মেসেজ (দৈনিক মেসেজের
    নিয়মের বাইরে, ঘটনাভিত্তিক)। অল্প সময়ে অনেক এলে ১০ মিনিটে batch।"""
    if not get_settings().get("new_task_msg_enabled", 1):
        return 0
    init_db()
    with db() as c:
        c.execute("INSERT INTO task_news_queue(title,type,reward,exclude_id,created)"
                  " VALUES(?,?,?,?,?)",
                  (str(title or "নতুন task")[:200], str(ttype or ""),
                   int(reward or 0), int(exclude_id or 0), int(time.time())))
    return flush_task_news()


# ── দৈনিক সুন্দর মেসেজ: প্রতিদিন unique bn+en, code ছাড়া ──
# দিনে default ২টা (সকাল+সন্ধ্যা), admin panel থেকে সংখ্যা/সময় বদলানো যায়।
# বিদ্যমান reminder-এর সঙ্গে মিলিয়ে: reminder গেলে সেটা দিনের একটা
# মেসেজ হিসেবে গোনা হয়, আর এই মেসেজ গেলে reminder আর যায় না —
# যাতে মানুষ বিরক্ত হয়ে বট block না করে।
DAILY_MSG_POOL = [
    ("🎁 আজকের daily bonus {bonus} coin অপেক্ষা করছে — নিয়ে নাও!",
     "🎁 Today's {bonus}-coin daily bonus is waiting — claim it!"),
    ("🎡 Spin ঘোরাও, {spin_max} coin পর্যন্ত জিততে পারো!",
     "🎡 Spin now and win up to {spin_max} coins!"),
    ("👥 বন্ধু ডাকলেই দুজনেই {ref} coin!",
     "👥 Invite a friend — you both get {ref} coins!"),
    ("🏆 Top Ad Watchers-এর ১ম পুরস্কার ১,০০০ coin — দৌড়ে আছো তো?",
     "🏆 Top Ad Watchers' 1st prize: 1,000 coins — are you in?"),
    ("🎯 ৫টা বিজ্ঞাপন দেখলেই বাড়তি ১০০ coin!",
     "🎯 Watch 5 ads, get 100 bonus coins!"),
    ("📺 এক বিজ্ঞাপন = {ad_coins} coin, দিনে {ad_limit}টা পর্যন্ত!",
     "📺 One ad = {ad_coins} coins, up to {ad_limit} a day!"),
    ("🔥 Streak বাঁচাও — ৭ম দিনে বড় bonus!",
     "🔥 Keep your streak — big bonus on day 7!"),
    ("♾️ Unlimited mining — সব coin swap হবে!",
     "♾️ Unlimited mining — swap ALL your coins!"),
    ("⭐ বন্ধুরা task করলেও তুমি commission পাও!",
     "⭐ Earn commission when your friends do tasks!"),
    ("🌅 নতুন দিন, নতুন task — coin জমাও!",
     "🌅 New day, new tasks — earn coins!"),
    ("💡 Task শেষে বিজ্ঞাপন দেখলে coin দ্বিগুণ!",
     "💡 Watch an ad after a task, coins double!"),
    ("⏰ আজকের bonus রাত ১২টায় শেষ — এখনই নাও!",
     "⏰ Today's bonus expires at midnight — claim now!"),
    ("🎲 আজ spin-এ কত উঠবে? ঘুরিয়েই দেখো!",
     "🎲 How much will today's spin give? Try it!"),
    ("🤝 একসঙ্গে আয় মজার — বন্ধু ডাকো, {ref}+{ref} coin!",
     "🤝 Earn together — invite a friend, {ref}+{ref} coins!"),
    ("🏅 Leaderboard-এ উপরে উঠতে আজকের task শেষ করো!",
     "🏅 Finish today's tasks to climb the leaderboard!"),
    ("🪙 প্রতিটা coin swap-এর এক ধাপ কাছে!",
     "🪙 Every coin is one step closer to withdrawal!"),
    ("🎉 পিছিয়ে পড়ো না — আজকের সুযোগ নাও!",
     "🎉 Don't fall behind — grab today's chance!"),
    ("🔑 প্রতিদিন এলেই coin বাড়ে — bonus নাও!",
     "🔑 Show up daily, coins grow — claim your bonus!"),
    ("🔄 Swap-এর দিন সব coin swap, live Swap rate-এ!",
     "🔄 Swap ALL your coins at the live Swap rate!"),
    ("🌟 নতুন task এসেছে কিনা দেখেছো?",
     "🌟 Checked for new tasks today?"),
    ("👑 সপ্তাহের সেরা হতে বেশি বিজ্ঞাপন দেখো!",
     "👑 Watch more ads to be this week's best!"),
    ("🌈 মন ভালো করতে একটা spin ঘোরাও!",
     "🌈 Spin once and lift your mood!"),
    ("🚀 থামলেই পিছিয়ে পড়বে — চলতেই থাকো!",
     "🚀 Keep going — stopping means falling behind!"),
    ("🎊 সপ্তাহ শেষে পুরস্কার — তুমি দৌড়ে আছো?",
     "🎊 Weekly prizes are coming — are you racing?"),
    ("💎 ছোট ছোট coin-ই একদিন বড় swap!",
     "💎 Small coins become a big withdrawal!"),
    ("🔔 Bonus, spin, quest — তিনটাই ready!",
     "🔔 Bonus, spin, quest — all ready for you!"),
    ("🌻 শুভ দিন! একটু হাসো, একটু coin জমাও!",
     "🌻 Great day! Smile a little, earn a little!"),
    ("🏁 যত coin জমাবে, সবই swap হবে!",
     "🏁 Every coin you earn can be swapped!"),
    ("👀 আজকের bonus এখনো নেওয়া হয়নি তো?",
     "👀 Haven't claimed today's bonus yet?"),
    ("🤔 দিনে ৫ মিনিটেই মাসে অনেক coin!",
     "🤔 Just 5 minutes a day adds up to a lot!"),
    ("🌙 দিন শেষের আগে bonus-টা নিয়ে নাও!",
     "🌙 Claim today's bonus before the day ends!"),
    ("📈 Balance {balance} coin — আজ আরও বাড়াও!",
     "📈 Balance {balance} coins — grow it today!"),
]

def _daily_msg_targets(day, st):
    """আজকের মেসেজের random সময়(গুলো): জানালার (default সকাল ৮টা–
    দুপুর ১২টা) মধ্যে, প্রতিদিন আলাদা মিনিটে।"""
    n = max(1, min(5, int(st.get("daily_msg_per_day", 1))))
    start_h = max(0, min(23, int(st.get("daily_msg_hour", 8))))
    end_h = max(start_h + 1, min(24, int(st.get("daily_msg_hour_end", 12))))
    window = (end_h - start_h) * 60
    seg = max(1, window // n)
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ)
    out = []
    for i in range(n):
        h = int(hashlib.md5(f"daily-msg:{day}:{i}".encode()).hexdigest()[:8], 16)
        minute = start_h * 60 + i * seg + (h % seg)
        out.append(base + timedelta(minutes=minute))
    return out

def _daily_msg_slots(st):
    return [t.hour for t in _daily_msg_targets(today_str(), st)]

def _daily_msg_index(day, slot):
    """তারিখ+slot অনুযায়ী pool ঘূর্ণন — পরপর দুই মেসেজ এক নয়।"""
    try:
        ordinal = datetime.strptime(day, "%Y-%m-%d").toordinal()
    except Exception:  # noqa: BLE001
        ordinal = 0
    return (ordinal * 5 + slot) % len(DAILY_MSG_POOL)

def daily_msg_text(user, day=None, slot=0, st=None):
    """একজন user-এর জন্য আজকের unique bn+en মেসেজ (code ছাড়া)।"""
    st = st or get_settings()
    day = day or today_str()
    bn, en = DAILY_MSG_POOL[_daily_msg_index(day, slot)]
    balance = int(user.get("balance") or 0)
    sell_min = max(1, int(st.get("sell_min_coins", 15000)))
    usd = sell_min / max(1, int(st.get("sell_coins_per_usd", 7500)))
    fmt = {
        "bonus": st.get("daily_bonus", 25),
        "spin_max": st.get("spin_max", 40),
        "ref": st.get("ref_join_bonus", 200),
        "balance": f"{balance:,}",
        "left": f"{max(0, sell_min - balance):,}",
        "sell_min": f"{sell_min:,}",
        "sell_usd": ("%.2f" % usd).rstrip("0").rstrip("."),
        "ad_coins": st.get("ad_reward_coins", 20),
        "ad_limit": st.get("ad_daily_limit", 20),
    }
    name = str(user.get("name") or "").strip()
    name = re.sub(r"[<>&]", "", name)[:40]
    greet = f"👋 {name}!\n" if name else "👋 হ্যালো! / Hello!\n"
    text = (greet + bn.format(**fmt) + "\n" + en.format(**fmt)
            + f"\n💰 {fmt['balance']} coin · swap আর {fmt['left']} / {fmt['left']} to go")
    # streak ঝুঁকিতে থাকলে বাড়তি লাইন (reminder-এর কাজটাও এখানেই)
    try:
        yesterday = (datetime.now(TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
        if (user.get("last_daily") == yesterday
                and int(user.get("streak") or 0) >= 2
                and user.get("last_daily") != day):
            text += (f"\n🔥 {int(user['streak'])} দিনের streak বাঁচাতে আজ check-in করো!"
                     f" / Save your {int(user['streak'])}-day streak today!")
    except Exception:  # noqa: BLE001
        pass
    return text

def _send_daily_msg(user, slot, st):
    payload = {"chat_id": user["id"],
               "text": daily_msg_text(user, slot=slot, st=st)}
    if PUBLIC_URL:
        payload["reply_markup"] = {"inline_keyboard": [[
            {"text": "🚀 অ্যাপ খোলো / Open App",
             "web_app": {"url": PUBLIC_URL.split("?")[0].rstrip("/") + "/?v=20261229b"}}]]}
    return bool(tg_api("sendMessage", payload).get("ok"))

def daily_msg_job(force_slot=None):
    """সময় হলে সব সক্রিয় user-কে আজকের unique মেসেজ পাঠায়।
    দিনে daily_msg_per_day-এর বেশি নয়; reminder আজ গিয়ে থাকলে
    সেটা একটা হিসেবে গোনা হয়। Miss হওয়া slot পরে জোড়া পাঠায় না —
    একবারে একটাই, বাকিটা বাদ। Banned-কে নয়, block করা user-এর
    error সামলে বাকিদের পাঠানো চলবে।"""
    st = get_settings()
    if not st.get("daily_msg_enabled", 1):
        return 0
    now = datetime.now(TZ)
    targets = _daily_msg_targets(today_str(), st)
    if force_slot is None:
        due = sum(1 for t in targets if now >= t)
        if due == 0 or now.hour >= 23:
            return 0
    else:
        due = max(1, min(len(targets), int(force_slot) + 1))
    today = today_str()
    with db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id,name,balance,lang,last_daily,streak,last_reminder,"
            "daily_msg_day,daily_msg_count FROM users WHERE banned=0"
            " ORDER BY id LIMIT 500")]
    sent = 0
    for u in rows:
        try:
            if u["id"] in ADMIN_IDS:
                continue
            count = int(u.get("daily_msg_count") or 0) \
                if u.get("daily_msg_day") == today else 0
            # আজ reminder/task-খবর গিয়ে থাকলে সেটাই দিনের একটা মেসেজ
            if count == 0 and u.get("last_reminder") == today:
                count = 1
            if count >= due:
                continue
            slot = due - 1
            # আগে mark, যাতে দুই জায়গা থেকে একসাথে ডাকলেও double না যায়
            with db() as c:
                cur = c.execute(
                    "UPDATE users SET daily_msg_day=?,daily_msg_count=?,"
                    "last_reminder=? WHERE id=? AND banned=0 AND"
                    " (daily_msg_day IS NULL OR daily_msg_day!=?"
                    "  OR daily_msg_count<?)",
                    (today, due, today, u["id"], today, due))
                if cur.rowcount == 0:
                    continue
            if _send_daily_msg(u, slot, st):
                sent += 1
        except Exception:  # noqa: BLE001 - একজন fail করলে বাকিরা চলবে
            pass
    return sent

def daily_msg_launch_once():
    """চালুর দিন (আজ সন্ধ্যা হয়ে গেছে) আজকের মেসেজটা একবার এখনই
    পাঠায়; meta flag-এ আর কখনো নয়। কাল থেকে সকাল ৮–১২টার মধ্যে।"""
    try:
        init_db()
        with db() as c:
            row = c.execute("SELECT value FROM meta WHERE key='daily_msg_launch2'").fetchone()
            if row:
                return 0
            c.execute("INSERT INTO meta(key,value) VALUES('daily_msg_launch2',?)",
                      (today_str(),))
            admins = [dict(r) for r in c.execute(
                "SELECT id,name,balance,last_daily,streak FROM users"
                " WHERE id IN (%s)" % ",".join("?" * len(ADMIN_IDS)),
                tuple(ADMIN_IDS))] if ADMIN_IDS else []
        sent = daily_msg_job(force_slot=0)
        # জয় নিজে দেখতে পারার জন্য admin-কেও আজকের মেসেজের একটা copy
        st = get_settings()
        for a in admins:
            try:
                _send_daily_msg(a, 0, st)
            except Exception:  # noqa: BLE001
                pass
        return sent
    except Exception:  # noqa: BLE001
        return 0

def daily_msg_info():
    """Admin panel-এর জন্য আজকের মেসেজের preview ও অবস্থা।"""
    st = get_settings()
    slots = _daily_msg_slots(st)
    sample = {"name": "বন্ধু", "balance": 0, "last_daily": "", "streak": 0}
    return {
        "enabled": int(st.get("daily_msg_enabled", 1)),
        "per_day": int(st.get("daily_msg_per_day", 1)),
        "hour": int(st.get("daily_msg_hour", 8)),
        "hour_end": int(st.get("daily_msg_hour_end", 12)),
        "slots": slots,
        "target_times": [t.strftime("%H:%M") for t in
                         _daily_msg_targets(today_str(), st)],
        "pool_size": len(DAILY_MSG_POOL),
        "preview": [daily_msg_text(sample, slot=i, st=st)
                    for i in range(len(slots))],
    }


# ── দৈনিক promo code (2026-12-26) ──
# প্রতিদিন ঢাকার সকালে নতুন code নিজে থেকে বানিয়ে @joygramofficial
# channel-এ পোস্ট হয়; মেয়াদ সেই দিন রাত ১২টা (ঢাকা) পর্যন্ত।
# বিজ্ঞাপন দেখলে পুরো coin, না আসলে promo_noad_pct% (আগের নিয়ম)।
DAILY_CODE_WORDS = ["STAR", "GOLD", "MOON", "FIRE", "KING", "LUCK",
                    "HERO", "DIAMOND", "SUPER", "MEGA", "ROYAL", "POWER"]

def _dhaka_day_end(day):
    """ঢাকার ওই দিনের রাত ১২টা (পরের দিন 00:00) epoch সেকেন্ডে।"""
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ)
    return int((d + timedelta(days=1)).timestamp())

def daily_code_post_text(code, coins, noad_coins):
    return (
        "🎟️ আজকের ফ্রি কোড! Today's Free Code! 🎟️\n\n"
        f"কোড / Code: <code>{code}</code>\n"
        f"🪙 বিজ্ঞাপন দেখলে {coins} coin, বিজ্ঞাপন না এলে {noad_coins} coin\n"
        f"🪙 {coins} coins with ad, {noad_coins} coins without\n\n"
        "⏰ মেয়াদ: আজ রাত ১২টা পর্যন্ত (ঢাকা সময়)\n"
        "⏰ Valid until tonight 12 AM (Dhaka time)\n\n"
        "কীভাবে নেবে: বট খোলো → প্রোমো কোডের জায়গায় কোডটা বসাও → বিজ্ঞাপন দেখো → coin পেয়ে যাও!\n"
        "How: open the bot → enter the code in Promo Code → watch ad → get coins!\n\n"
        "👉 https://t.me/joygrom_bot")

def daily_code_target(day, st):
    """ওই দিনের random পোস্টের সময় (ঢাকা): জানালার মধ্যে প্রতিদিন
    আলাদা মিনিট, দিনের hash থেকে — তাই সব run-এ একই সিদ্ধান্ত।"""
    start = max(0, min(23, int(st.get("daily_code_hour", 8))))
    end = max(start + 1, min(24, int(st.get("daily_code_hour_end", 12))))
    span_min = (end - start) * 60
    h = int(hashlib.sha256(("daily-code-" + day).encode()).hexdigest()[:8], 16)
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ)
    return base + timedelta(hours=start, minutes=h % span_min)

def ensure_daily_code(force=False, manual_new=False):
    """আজকের code না থাকলে বানিয়ে channel-এ পোস্ট করো (dedupe সহ)।
    force=True হলে সকালের সময় না হলেও; manual_new=True হলে আজকেরটা
    বদলে নতুন code পোস্ট (admin বাটন)।"""
    if not DATABASE_URL:
        return None
    st = get_settings()
    if not st.get("daily_code_enabled", 1) and not manual_new:
        return None
    now_dhaka = datetime.now(TZ)
    day = now_dhaka.strftime("%Y-%m-%d")
    if not force and not manual_new and now_dhaka < daily_code_target(day, st):
        return None   # আজকের random সময় এখনো আসেনি (পরে catch-up হবে)
    init_db()
    with db() as c:
        row = c.execute("SELECT * FROM daily_codes WHERE day=?", (day,)).fetchone()
        if row and row["message_id"] and not manual_new:
            return dict(row)
        if row and manual_new:
            c.execute("UPDATE promos SET active=0 WHERE code=?", (row["code"],))
            c.execute("DELETE FROM daily_codes WHERE day=?", (day,))
            row = None
        if row and not row["message_id"]:
            code, expires = row["code"], int(row["expires_at"])
        else:
            coins = max(0, int(st.get("daily_code_coins", 100)))
            expires = _dhaka_day_end(day)
            word = DAILY_CODE_WORDS[now_dhaka.toordinal() % len(DAILY_CODE_WORDS)]
            base = f"JOY{word}{now_dhaka.strftime('%d%m')}"
            code = base
            n = 0
            while c.execute("SELECT 1 AS x FROM promos WHERE code=?",
                            (code,)).fetchone():
                n += 1
                code = f"{base}{n}"
            c.execute("INSERT INTO promos(code,coins,max_uses,active,expires_at,daily_date)"
                      " VALUES(?,?,100000,1,?,?)", (code, coins, expires, day))
            claimed = c.execute(
                "INSERT OR IGNORE INTO daily_codes(day,code,expires_at,message_id,created)"
                " VALUES(?,?,?,0,?)", (day, code, expires, int(time.time()))).rowcount
            if not claimed:   # অন্য run আগে বানিয়ে ফেলেছে — দ্বিতীয় পোস্ট নয়
                c.execute("UPDATE promos SET active=0 WHERE code=?", (code,))
                r2 = c.execute("SELECT * FROM daily_codes WHERE day=?",
                               (day,)).fetchone()
                return dict(r2) if r2 else None
        promo = c.execute("SELECT coins FROM promos WHERE code=?",
                          (code,)).fetchone()
        coins = int(promo["coins"]) if promo else int(st.get("daily_code_coins", 100))
    noad = int(coins * max(0, min(100, st.get("promo_noad_pct", 50))) / 100)
    res = tg_api("sendMessage", {
        "chat_id": "@" + gate_channel(st),
        "text": daily_code_post_text(code, coins, noad),
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": [[
            {"text": "🤖 বট খোলো / Open Bot",
             "url": "https://t.me/joygrom_bot"}]]}})
    mid = (res.get("result") or {}).get("message_id") if res.get("ok") else 0
    if mid:
        with db() as c:
            c.execute("UPDATE daily_codes SET message_id=? WHERE day=? AND code=?",
                      (mid, day, code))
    return {"day": day, "code": code, "expires_at": expires,
            "message_id": mid or 0, "posted": bool(mid),
            "error": "" if mid else str(res.get("description", "post failed"))}

def daily_code_job():
    try:
        ensure_daily_code()
    except Exception:  # noqa: BLE001 - periodic-এর বাকি কাজ চলবে
        pass

def daily_code_info():
    """Admin panel-এর জন্য আজকের code-এর অবস্থা।"""
    day = today_str()
    info = {"day": day, "code": "", "expires_at": 0, "message_id": 0,
            "redeemed": 0, "link": "",
            "target_time": daily_code_target(day, get_settings()).strftime("%H:%M")}
    try:
        init_db()
        with db() as c:
            row = c.execute("SELECT * FROM daily_codes WHERE day=?",
                            (day,)).fetchone()
            if row:
                info.update(dict(row))
                info["redeemed"] = c.execute(
                    "SELECT COUNT(*) AS n FROM promo_redemptions WHERE code=?",
                    (row["code"],)).fetchone()["n"]
                if row["message_id"]:
                    info["link"] = ("https://t.me/%s/%d"
                                    % (gate_channel(), row["message_id"]))
    except Exception:  # noqa: BLE001
        pass
    return info


# ── Free Opportunities Daily channel (@freeopportunitiesdaily) ──
# জয়ের channel, @joygrom_bot admin হলে post যাবে। দিনে ৪টা: 09/13/17/21 Dhaka।
FREEOPP_CHAN = "@freeopportunitiesdaily"
FREEOPP_LAUNCH = [('welcome', '🌍 Welcome to Free Opportunities Daily! 🎉\n\nEverything you need, every day — in one place!\n\n🎓 Scholarships & study\n💰 Money & online income\n💻 Jobs & AI tools\n📚 Free courses with certificates\n🗣️ Daily English words\n📰 World news & amazing facts\n⚽ Sports | ❤️ Health tips\n⚠️ Scam alerts — never pay anyone\n🧠 Daily quiz\n\n✅ Verified only. No fake news.\n📌 Turn on notifications so you never miss anything!\n👇 Share this channel with a friend who needs a chance.', {'type': 'video', 'url': 'https://joygram-official.vercel.app/api/health?setup=freeopp_video&name=welcome.mp4'}), ('1.1', "🎓 FULL SCHOLARSHIP — HUNGARY 🇭🇺\n\nStipendium Hungaricum 2027/28 is OPEN!\n✅ Tuition FREE\n✅ Dormitory or housing money\n✅ Monthly stipend + medical cover\n✅ Bachelor's, Master's & PhD\n\n⏰ Deadline: 1 February 2027, 2 PM CET\n⚠️ You must also apply through your own country's partner — check its date, it can be earlier.\n💸 Applying is FREE. Never pay an agent.\n\n🔗 Apply: https://apply.stipendiumhungaricum.hu", {'cat': 'scholarship', 'title': 'FULL SCHOLARSHIP - HUNGARY', 'sub': 'Tuition FREE + monthly stipend'}), ('1.2', '📚 FREE CERTIFICATE — AI COURSE 🤖\n\nCareer Essentials in Generative AI\nby Microsoft + LinkedIn\n✅ 100% FREE through 2027\n✅ About 4 hours, beginner friendly\n✅ Pass the final exam → get your certificate\n\nPerfect first certificate for your CV!\n🔗 Start FREE: https://opportunity.linkedin.com/skills-for-in-demand-jobs\n(find "Career Essentials in Generative AI" under AI — if it asks for payment, open it from this free page)', {'cat': 'course', 'title': 'FREE CERTIFICATE - AI COURSE', 'sub': 'Microsoft + LinkedIn, free through 2027'}), ('1.3', '🗣️ DAILY ENGLISH — 5 WORDS\n\n1. Opportunity = a good chance\n   "This scholarship is a big opportunity."\n2. Deadline = last date\n   "The deadline is 1 February."\n3. Apply = ask officially\n   "I will apply today."\n4. Free = no money needed\n   "The course is free."\n5. Future = time ahead\n   "I am building my future."\n\n💬 Write one sentence with "opportunity" in the comments!', {'type': 'video', 'url': 'https://joygram-official.vercel.app/api/health?setup=freeopp_video&name=english.mp4'}), ('trends-2026-12-29', '⚽ TRENDING TODAY — CRICKET 🏏\n\nSouth Africa vs England, 2nd Test (Centurion):\n🇿🇦 South Africa 405/9 — lead by 385 runs\n⭐ David Bedingham smashed 182 runs!\n🏴\U000d0067\U000d0062\U000d0065\U000d006e\U000d0067\U000d007f England must chase a record total to win.\n\nCan England do it? Tell us in the comments! 👇\n📰 Source: Reuters\n🔗 Read: https://www.straitstimes.com/sport/bedingham-ton-puts-south-africa-180-runs-ahead-of-england', {'type': 'video', 'url': 'https://joygram-official.vercel.app/api/health?setup=freeopp_video&name=cricket.mp4'})]
FREEOPP_QUEUE = [('2.1', "🎓 FULL SCHOLARSHIP — TÜRKİYE 🇹🇷\n\nTürkiye Bursları 2027 opens soon!\n✅ Tuition FREE + monthly stipend\n✅ Accommodation + health insurance\n✅ Flight ticket + 1 year Turkish language course\n✅ Bachelor's, Master's & PhD\n\n📅 Apply: 10 January – 20 February 2027\n💸 Application is FREE, online only.\n⚠️ No agent can guarantee a place. Apply yourself.\n🔗 Apply: https://www.turkiyeburslari.gov.tr", {'cat': 'scholarship', 'title': 'FULL SCHOLARSHIP - TURKIYE', 'sub': 'Tuition FREE + monthly stipend'}), ('2.2', '📚 LEARN CODING — 100% FREE 💻\n\nfreeCodeCamp gives FREE certifications:\n✅ Web development, JavaScript, Python\n✅ Learn by building real projects\n✅ Certificate after finishing projects\n✅ No payment, ever\n\nStart today, even 30 minutes a day.\n🔗 Start: https://www.freecodecamp.org', {'cat': 'course', 'title': 'LEARN CODING - 100% FREE', 'sub': 'freeCodeCamp certifications'}), ('2.3', '🧠 QUIZ TIME!\n\nWhich country gives the Stipendium Hungaricum scholarship?\nA) Germany\nB) Hungary\nC) Canada\nD) Japan\n\n👇 Vote in the poll below! Answer tomorrow.'), ('3.1', "🎓 STUDY IN EUROPE — €1,400/MONTH 🇪🇺\n\nErasmus Mundus Joint Master's:\n✅ NO tuition fee\n✅ €1,400 every month\n✅ Study in at least 2 European countries\n✅ Students from almost every country can apply\n\n⏰ Each programme has its own deadline — most close in January!\nExamples: Euroculture 15 Jan, GLODEP 31 Jan 2027.\n🔗 Catalogue: https://www.eacea.ec.europa.eu/scholarships/erasmus-mundus-catalogue_en", {'cat': 'scholarship', 'title': 'STUDY IN EUROPE', 'sub': 'Erasmus Mundus - EUR 1,400/month'}), ('3.2', '📚 FREE GOOGLE CERTIFICATE 🎯\n\nGoogle Skillshop certifications are FREE:\n✅ Google Ads\n✅ Google Analytics\n✅ Digital marketing skills companies want\n\nPass the free exam → certificate for your CV.\n🔗 Start: https://skillshop.withgoogle.com', {'cat': 'course', 'title': 'FREE GOOGLE CERTIFICATE', 'sub': 'Google Skillshop - Ads & Analytics'}), ('3.3', '🗣️ DAILY ENGLISH — 5 WORDS\n\n1. Scholarship = free money for study\n2. Certificate = paper that proves your skill\n3. Skill = something you can do well\n4. Practice = do again and again to improve\n5. Success = reaching your goal\n\n💬 Which word is new for you? Tell us below!', {'cat': 'english', 'title': 'DAILY ENGLISH - 5 WORDS', 'sub': 'Scholarship, certificate, skill...'}), ('4.1', '⏰ DEADLINE ALERT — 6 JANUARY 2027 🎓\n\nGates Cambridge Scholarship (UK) 🇬🇧\n✅ Full cost of a postgraduate degree at Cambridge\n✅ For students from outside the UK\n⏰ Some courses close 6 January 2027 — only days left!\n\nCheck your course deadline NOW on the official Cambridge site.\n💸 Never pay anyone to "secure" this scholarship.\n🔗 Official: https://www.gatescambridge.org', {'cat': 'deadline', 'title': 'DEADLINE ALERT - 6 JANUARY', 'sub': 'Gates Cambridge Scholarship (UK)'}), ('4.2', '🤖 FREE AI TOOL FOR STUDENTS 📖\n\nNotebookLM (Google) — FREE with a Google account:\n✅ Upload your notes/books\n✅ Ask questions, get simple answers\n✅ Make study guides, flashcards & quizzes\n✅ Listen to an Audio Overview of your notes\n\nYour personal tutor, free.\n🔗 Try it: https://notebooklm.google.com', {'cat': 'ai', 'title': 'FREE AI TOOL FOR STUDENTS', 'sub': 'NotebookLM by Google'}), ('4.3', '⚠️ SCAM ALERT — READ THIS! 🚨\n\nA real scholarship NEVER asks you to pay to receive it.\n\n🚩 "Pay a processing fee" = SCAM\n🚩 "Guaranteed scholarship/visa" = SCAM\n🚩 "You won!" (but you never applied) = SCAM\n🚩 Asking bank/card/OTP details = SCAM\n\n✅ Always check the offer on the official website yourself.\n✅ Real government scholarships are FREE to apply.\n\nShare this to protect a friend. 🙏', {'cat': 'scam', 'title': 'SCAM ALERT - READ THIS', 'sub': 'A real scholarship never asks you to pay'}), ('5.1', "⏰ ERASMUS DEADLINES COMING! 🎓\n\n€1,400/month + free tuition (Master's in Europe):\n🌱 SUSTAGRI (Sustainable Agriculture) — 7 January 2027\n💻 EDISS (Software Systems) — 12 January 2027\n🌍 Euroculture — 15 January 2027\n\nDon't wait for the last day — servers get slow!\nApply on each programme's official website.\n🔗 Catalogue: https://www.eacea.ec.europa.eu/scholarships/erasmus-mundus-catalogue_en", {'cat': 'deadline', 'title': 'ERASMUS DEADLINES COMING', 'sub': 'EUR 1,400/month + free tuition'}), ('5.2', '📚 FREE MARKETING CERTIFICATE 📈\n\nHubSpot Academy — FREE certifications:\n✅ Digital marketing, content, SEO, email\n✅ Short video lessons, beginner friendly\n✅ Certificate for your CV / LinkedIn\n\nCompanies hire for these skills. Start free today.\n🔗 Start: https://academy.hubspot.com', {'cat': 'course', 'title': 'FREE MARKETING CERTIFICATE', 'sub': 'HubSpot Academy'}), ('5.3', '🗣️ DAILY ENGLISH — 5 WORDS\n\n1. Job = work you do for money\n2. Remote = from home, online\n3. Experience = skill from doing work\n4. Interview = meeting to get a job\n5. Honest = truthful, never cheating\n\n💬 "I want a remote job." — write your dream job below!', {'cat': 'english', 'title': 'DAILY ENGLISH - 5 WORDS', 'sub': 'Job, remote, experience...'}), ('6.1', "🎓 FULL SCHOLARSHIP — SWEDEN 🇸🇪\n\nSwedish Institute Scholarships for Global Professionals:\n✅ Master's study in Sweden\n📅 Apply to a Swedish university by 15 January 2027\n📅 Then apply to SI: 9–25 February 2027\n\nTwo steps — don't miss step 1!\n🔗 Official: https://si.se/en/apply/scholarships/swedish-institute-scholarships-for-global-professionals/", {'cat': 'scholarship', 'title': 'FULL SCHOLARSHIP - SWEDEN', 'sub': 'Swedish Institute Scholarships'}), ('6.2', '💻 REMOTE WORK — WHERE REAL JOBS ARE\n\nBeginner-friendly remote roles: customer support,\nvirtual assistant, data entry, content moderation.\n\n✅ Real boards: We Work Remotely, Remotive, Wellfound, Upwork\n🚨 A real job NEVER asks you to pay for training/equipment.\n🚨 Interview only on Telegram/WhatsApp = danger sign.\n\nStart with one skill + a simple CV. We post CV tips every week!\n🔗 Boards: https://weworkremotely.com | https://remotive.com | https://wellfound.com', {'cat': 'job', 'title': 'REMOTE WORK', 'sub': 'Where real jobs are'}), ('6.3', "🧠 QUIZ TIME!\n\nErasmus Mundus scholarship pays how much per month?\nA) €400\nB) €900\nC) €1,400\nD) €3,000\n\n👇 Vote below! (Answer: in yesterday's post 😉)"), ('7.1', "⏰ THIS MONTH'S DEADLINES — SAVE THIS 📌\n\n🇬🇧 Gates Cambridge — 6 Jan 2027\n🌱 Erasmus SUSTAGRI — 7 Jan\n🇹🇷 Türkiye Bursları opens — 10 Jan\n💻 Erasmus EDISS — 12 Jan\n🇸🇪 Sweden university apply — 15 Jan\n🇭🇺 Stipendium Hungaricum — 1 Feb\n🇹🇷 Türkiye Bursları closes — 20 Feb\n\nWhich one are you applying for? Tell us! 👇\n🔗 Links: https://www.gatescambridge.org | https://www.turkiyeburslari.gov.tr | https://si.se | https://apply.stipendiumhungaricum.hu", {'cat': 'deadline', 'title': "THIS MONTH'S DEADLINES", 'sub': 'Save this post'}), ('7.2', '📚 FREE AI + DATA COURSES 🤖\n\n✅ Elements of AI (University of Helsinki) — free AI basics + certificate\n✅ Kaggle Learn — free Python, SQL & machine learning + certificates\n\nNo money needed. Just start.\n🔗 Start: https://www.elementsofai.com | https://www.kaggle.com/learn', {'cat': 'ai', 'title': 'FREE AI + DATA COURSES', 'sub': 'Elements of AI + Kaggle Learn'}), ('7.3', '🗣️ DAILY ENGLISH — 5 WORDS\n\n1. Dream = what you hope for\n2. Plan = steps to reach a goal\n3. Brave = not afraid to try\n4. Together = with each other\n5. Thank you = words of gratitude 🙏\n\n🌍 One week together! Share this channel with one friend\nwho dreams of studying or working abroad. Together we grow.', {'cat': 'english', 'title': 'DAILY ENGLISH - 5 WORDS', 'sub': 'Dream, plan, brave...'})]

def _freeopp_admin():
    chat = tg_api("getChat", {"chat_id": FREEOPP_CHAN}, timeout=10)
    title = ((chat.get("result") or {}).get("title")
             if chat.get("ok") else None)
    me = tg_api("getMe", timeout=10)
    bot_id = ((me.get("result") or {}).get("id") if me.get("ok") else None)
    status = can_post = None
    if bot_id:
        r = tg_api("getChatMember",
                   {"chat_id": FREEOPP_CHAN, "user_id": bot_id}, timeout=10)
        res = r.get("result") or {}
        status = res.get("status")
        can_post = res.get("can_post_messages")
    ok = status in ("administrator", "creator") and can_post is not False
    return ok, {"title": title, "bot_status": status,
                "can_post_messages": can_post,
                "chat_error": None if chat.get("ok")
                else str(chat.get("description"))[:200]}

# ── ছবি/video (জয়ের নিয়ম 2026-12-29): যেখানে যেটা ভালো মানায় সেটাই —
# কোথাও ছবি, কোথাও video, কখনো কোনোটাই না। জোর করে সব post-এ media নয়।
# media spec: {"cat","title","sub"} = নিজের বানানো poster card (copyright নেই,
# ভুয়া photo নয়), {"type":"photo"/"video","url":https} = যাচাই করা
# free-license/নিজের media, None/"none" = শুধু লেখা (যেমন quiz poll)।
FREEOPP_CATS = {
    "scholarship": ((8, 20, 70), (70, 20, 120), "SCHOLARSHIP"),
    "course": ((4, 50, 70), (10, 110, 110), "FREE COURSE"),
    "english": ((60, 20, 90), (150, 40, 120), "DAILY ENGLISH"),
    "ai": ((10, 10, 60), (0, 110, 160), "AI TOOL"),
    "scam": ((80, 10, 20), (160, 40, 30), "SCAM ALERT"),
    "deadline": ((90, 40, 0), (180, 90, 0), "DEADLINE"),
    "job": ((0, 60, 40), (0, 130, 80), "JOBS & MONEY"),
    "sports": ((0, 70, 30), (20, 150, 60), "SPORTS"),
    "news": ((20, 30, 90), (90, 30, 140), "TRENDING"),
    "health": ((0, 80, 80), (40, 160, 140), "HEALTH"),
    "welcome": ((8, 20, 70), (120, 60, 160), "WELCOME"),
    "generic": ((8, 20, 70), (70, 20, 120), "FREE OPPORTUNITIES"),
}

def _freeopp_clean_poster_text(s, limit):
    s = str(s or "")
    s = s.replace("\u2014", "-").replace("\u2013", "-")
    s = s.replace("\u20ac", "EUR ").replace("\u2022", "|")
    s = "".join(ch for ch in s if 32 <= ord(ch) < 127)
    return re.sub(r"\s+", " ", s).strip()[:limit]

def freeopp_poster_png(cat, title, sub):
    """নিজের বানানো branded poster card (PNG bytes)। Pillow লাগে
    (requirements.txt); না থাকলে exception — caller fallback করবে।"""
    from PIL import Image, ImageDraw, ImageFont
    top, bottom, label = FREEOPP_CATS.get(cat, FREEOPP_CATS["generic"])
    title = _freeopp_clean_poster_text(title, 90).upper() or "FREE OPPORTUNITIES"
    sub = _freeopp_clean_poster_text(sub, 110)
    W = H = 1080
    im = Image.new("RGB", (W, H), top)
    d = ImageDraw.Draw(im, "RGBA")
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)],
               fill=tuple(int(top[i] + (bottom[i] - top[i]) * t)
                          for i in range(3)))
    for (x, y, r, a) in [(920, 120, 220, 40), (80, 940, 260, 35),
                         (980, 880, 140, 45), (120, 140, 90, 35)]:
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, a))
    for (x, y) in [(150, 220), (900, 300), (820, 760), (220, 820),
                   (540, 120)]:
        d.ellipse([x - 6, y - 6, x + 6, y + 6], fill=(255, 215, 90, 200))
    gold = (255, 205, 70)
    bf = ImageFont.load_default(size=40)
    tw = d.textlength(label, font=bf)
    d.rounded_rectangle([(W - tw) / 2 - 36, 110, (W + tw) / 2 + 36, 190],
                        radius=40, fill=gold)
    d.text(((W - tw) / 2, 128), label, font=bf, fill=(20, 20, 50))
    lines, tf, size = [], None, 60
    for size in (96, 84, 72, 60):
        tf = ImageFont.load_default(size=size)
        lines = textwrap.wrap(title, width=max(10, int(880 / (size * 0.58))))
        if len(lines) <= 4:
            break
    y = 300
    for line in lines[:4]:
        tw = d.textlength(line, font=tf)
        d.text(((W - tw) / 2, y), line, font=tf, fill=(255, 255, 255))
        y += size + 18
    d.rounded_rectangle([W / 2 - 90, y + 10, W / 2 + 90, y + 24],
                        radius=7, fill=gold)
    y += 70
    if sub:
        sf = ImageFont.load_default(size=46)
        for line in textwrap.wrap(sub, width=34)[:3]:
            tw = d.textlength(line, font=sf)
            d.text(((W - tw) / 2, y), line, font=sf,
                   fill=(220, 235, 255))
            y += 60
    ff = ImageFont.load_default(size=38)
    foot = "Verified only  |  @freeopportunitiesdaily"
    tw = d.textlength(foot, font=ff)
    d.text(((W - tw) / 2, H - 110), foot, font=ff, fill=(255, 225, 150))
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()

def _freeopp_media_url(media):
    """media spec -> (type, url) বা (None, None) শুধু লেখা হলে।"""
    if not media or media == "none":
        return None, None
    if isinstance(media, str):
        media = {"url": media}
    url = media.get("url")
    if url:
        mtype = media.get("type") or (
            "video" if re.search(r"\.(mp4|mov|webm)(\?|$)", url, re.I)
            else "photo")
        return mtype, url
    base = PUBLIC_URL or "https://joygram-official.vercel.app"
    qs = urllib.parse.urlencode({
        "setup": "freeopp_img", "cat": media.get("cat", "generic"),
        "title": media.get("title", ""), "sub": media.get("sub", "")})
    return "photo", base + "/api/health?" + qs

def _freeopp_caption(text):
    """Telegram caption সর্বোচ্চ 1024 অক্ষর; লম্বা হলে link লাইন রেখে ছোট।"""
    if len(text) <= 1024:
        return text
    links = [l for l in text.split("\n") if "http" in l]
    keep = "\n".join(links)
    body = text[:1024 - len(keep) - 4].rstrip()
    return body + "\n" + keep if keep else text[:1024]

def _freeopp_send(pid, text, media=None):
    # quiz = poll; poll-এ ছবি মানায় না, শুধু poll-ই যাবে
    if pid in ("2.3", "6.3") or text.startswith("\U0001f9e0 QUIZ"):
        lines = [l for l in text.split("\n") if l.strip()]
        q = next((l for l in lines if l.endswith("?")), "Quiz time!")
        opts = [l[3:].strip() for l in lines
                if len(l) > 3 and l[1] == ")" and l[0] in "ABCD"]
        if opts:
            r = tg_api("sendPoll", {"chat_id": FREEOPP_CHAN,
                                    "question": "\U0001f9e0 " + q,
                                    "options": opts,
                                    "is_anonymous": True})
            mid = ((r.get("result") or {}).get("message_id")
                   if r.get("ok") else None)
            return {"id": pid, "message_id": mid, "media": "poll",
                    "link": (f"https://t.me/freeopportunitiesdaily/{mid}"
                             if mid else None),
                    "error": None if mid
                    else str(r.get("description"))[:200]}
    mtype, murl = _freeopp_media_url(media)
    media_error = None
    if mtype and murl:
        method = "sendVideo" if mtype == "video" else "sendPhoto"
        payload = {"chat_id": FREEOPP_CHAN, mtype: murl,
                   "caption": _freeopp_caption(text)}
        if mtype == "video":
            payload["supports_streaming"] = True
        r = tg_api(method, payload, timeout=30)
        mid = ((r.get("result") or {}).get("message_id")
               if r.get("ok") else None)
        if mid:
            return {"id": pid, "message_id": mid, "media": mtype,
                    "link": f"https://t.me/freeopportunitiesdaily/{mid}",
                    "error": None}
        # media fail হলে post হারাবে না: শুধু লেখা fallback
        media_error = str(r.get("description"))[:200]
    r = tg_api("sendMessage", {"chat_id": FREEOPP_CHAN, "text": text,
                               "disable_web_page_preview": True})
    mid = ((r.get("result") or {}).get("message_id")
           if r.get("ok") else None)
    return {"id": pid, "message_id": mid, "media": "text",
            "media_error": media_error,
            "link": (f"https://t.me/freeopportunitiesdaily/{mid}"
                     if mid else None),
            "error": None if mid else str(r.get("description"))[:200]}

def freeopp_repost_media_20261229():
    """একবারই (জয়ের নির্দেশ 2026-12-29): আজকের ৫ post মানানসই ছবিসহ
    নতুন করে post, welcome আবার pin, পুরনো ৫টা delete। Text/link একই।
    Meta flag-এ duplicate আটকানো; নতুন post fail হলে পুরনোটা delete নয়।"""
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_repost_media_20261229'").fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    ok, info = _freeopp_admin()
    if not ok:
        return {"ok": False, "bot_admin": False, **info}
    old_ids = {"welcome": 4, "1.1": 6, "1.2": 7, "1.3": 8,
               "trends-2026-12-29": 9}
    posts = []
    for item in FREEOPP_LAUNCH:
        pid, text = item[0], item[1]
        media = item[2] if len(item) > 2 else None
        p = _freeopp_send(pid, text, media)
        p["old_message_id"] = old_ids.get(pid)
        posts.append(p)
        if pid == "welcome" and p["message_id"]:
            pin = tg_api("pinChatMessage",
                         {"chat_id": FREEOPP_CHAN,
                          "message_id": p["message_id"],
                          "disable_notification": True})
            p["pinned"] = bool(pin.get("ok"))
    deleted = []
    if all(p["message_id"] for p in posts):
        for p in posts:
            r = tg_api("deleteMessage",
                       {"chat_id": FREEOPP_CHAN,
                        "message_id": p["old_message_id"]})
            deleted.append({"id": p["id"],
                            "old_message_id": p["old_message_id"],
                            "deleted": bool(r.get("ok")),
                            "error": None if r.get("ok")
                            else str(r.get("description"))[:200]})
    result = {"ok": all(p["message_id"] for p in posts)
              and all(d["deleted"] for d in deleted),
              "posts": posts, "deleted": deleted}
    if all(p["message_id"] for p in posts):
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES"
                      "('freeopp_repost_media_20261229',?) "
                      "ON CONFLICT (key) DO NOTHING",
                      (json.dumps(result, ensure_ascii=False),))
    return result

# নিজের বানানো ছোট video (ffmpeg animated poster, copyright-free),
# backend থেকে serve হয় যাতে Telegram sendVideo URL দিয়ে নিতে পারে।
FREEOPP_VIDEOS = {
    "welcome.mp4": (
        "AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAABvDbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAFYiAAKF/wAAQAAAQAA"
        "AAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAwAA"
        "DXB0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAKF/wAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAA"
        "AAAAAAAAAAAAAABAAAAAAtAAAALQAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAChf8AAAEAAABAAAAAAzobWRpYQAAACBtZGhk"
        "AAAAAAAAAAAAAAAAAAAwAAABaABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAAMk21p"
        "bmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAADFNzdGJsAAAAr3N0c2QA"
        "AAAAAAAAAQAAAJ9hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAtAC0ABIAAAASAAAAAAAAAABFUxhdmM2My4yNC4xMDAgbGli"
        "eDI2NAAAAAAAAAAAAAAAGP//AAAANWF2Y0MBZAAo/+EAGGdkACis2UC0FuhAAAADAEAAAAwDxgxlgAEABmjr4XLIsP34+AAAAAAU"
        "YnRydAAAAAAAAmZoAAAAAAAAABhzdHRzAAAAAAAAAAEAAAC0AAACAAAAABRzdHNzAAAAAAAAAAEAAAABAAAFiGN0dHMAAAAAAAAA"
        "rwAAAAEAAAQAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAGAAAAAAEAAAIAAAAAAQAABgAAAAABAAACAAAA"
        "AAEAAAYAAAAAAQAAAgAAAAABAAAGAAAAAAEAAAIAAAAAAQAABgAAAAABAAACAAAAAAEAAAYAAAAAAQAAAgAAAAABAAAKAAAAAAEA"
        "AAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAA"
        "AAAAAQAAAgAAAAABAAAGAAAAAAEAAAIAAAAAAQAACAAAAAACAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAA"
        "AQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAYAAAAAAQAA"
        "AgAAAAABAAAIAAAAAAIAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAA"
        "AAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACAAAAAACAAACAAAAAAEAAAYAAAAAAQAAAgAAAAAB"
        "AAAEAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAK"
        "AAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAABAAAAAABAAAGAAAA"
        "AAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEA"
        "AAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAABgAAAAABAAACAAAAAAEAAAQAAAAAAQAABgAAAAABAAACAAAAAAEAAAYA"
        "AAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAA"
        "AQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAA"
        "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"
        "AAEAAAARAAAAAgAAAAEAAAAVAAAAAQAAAAEAAAAWAAAAAgAAAAEAAAAaAAAAAQAAAAEAAAAbAAAAAgAAAAEAAAAfAAAAAQAAAAEA"
        "AAAgAAAAAgAAAAEAAAAkAAAAAQAAAAEAAAAlAAAAAgAAAAEAAAAoAAAAAQAAAAEAAAApAAAAAgAAAAEAAAAtAAAAAQAAAAEAAAAu"
        "AAAAAgAAAAEAAAAyAAAAAQAAAAEAAAAzAAAAAgAAAAEAAAA3AAAAAQAAAAEAAAA4AAAAAgAAAAEAAAA8AAAAAQAAAAEAAAA9AAAA"
        "AgAAAAEAAABBAAAAAQAAAAEAAABCAAAAAgAAAAEAAABGAAAAAQAAAAEAAABHAAAAAgAAAAEAAABKAAAAAQAAAAEAAABLAAAAAgAA"
        "AAEAAABPAAAAAQAAAAEAAABQAAAAAgAAAAEAAABUAAAAAQAAAAEAAABVAAAAAgAAAAEAAABZAAAAAQAAAAEAAABaAAAAAgAAAAEA"
        "AABeAAAAAQAAAAEAAABfAAAAAgAAAAEAAABjAAAAAQAAAAEAAABkAAAAAgAAAAEAAABoAAAAAQAAAAEAAABpAAAAAgAAAAEAAABt"
        "AAAAAQAAAAEAAABuAAAAAgAAAAEAAABxAAAAAQAAAAEAAAByAAAAAgAAAAEAAAB2AAAAAQAAAAEAAAB3AAAAAgAAAAEAAAB7AAAA"
        "AQAAAAEAAAB8AAAAAgAAAAEAAACAAAAAAQAAAAEAAACBAAAAAgAAAAEAAACFAAAAAQAAAAEAAACGAAAAAgAAAAEAAACKAAAAAQAA"
        "AAEAAACLAAAAAgAAAAEAAACPAAAAAQAAAAEAAACQAAAAAgAAAAEAAACTAAAAAQAAAAEAAACUAAAAAgAAAAEAAACYAAAAAQAAAAEA"
        "AACZAAAAAgAAAAEAAACdAAAAAQAAAAEAAACeAAAAAgAAAAEAAACiAAAAAQAAAAEAAACjAAAAAgAAAAEAAACnAAAAAQAAAAEAAACo"
        "AAAAAgAAAAEAAACsAAAAAQAAAAEAAACtAAAAAgAAAAEAAACxAAAAAQAAAAEAAACyAAAAAgAAAAEAAACzAAAABAAAAAEAAAUgc3Rz"
        "egAAAAAAAAAAAAABQwAAABcAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAXAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAC3HN0Y28AAAAAAAAAswAAW4cAAF3eAABe8wAAX9UAAGSDAABlmgAAf5kA"
        "AIFSAACJUQAAiw8AAJHkAACTagAAoooAAKORAACoxgAAqaQAAK+tAACxSwAAsh0AALLiAAC5SAAAujQAALrNAAC7ZQAAwC8AAMFI"
        "AADB0QAAwpEAANKXAADTmwAA2SEAANovAADbDgAA4aAAAOMYAADj8QAA5MUAAOm+AADq1gAA62EAAOvgAADxKAAA8nIAAPMtAADz"
        "0AABB3gAAQhkAAEOfQABD94AARDlAAEXCwABGFAAARlCAAEZ2gABH8sAASEbAAEh3QABIn8AAShIAAEpgQABKgQAASqYAAE+vgAB"
        "P8IAAUCMAAFHPAABSFoAAUt1AAFR3gABU1cAAVRHAAFVIAABWt4AAVvwAAFcfgABXQ0AAWIWAAFjIgABY8YAAWQxAAF1kgABdsQA"
        "AXd2AAF4OQABe1sAAYERAAGCFQABiI0AAYnjAAGKlAABi0gAAY/CAAGQnAABkTQAAZG+AAGWLwABlzYAAZfPAAGYYAABp0gAAagQ"
        "AAGrpQABsVkAAbJwAAG4rAABuecAAb/dAAHBDQABwcsAAcJqAAHHVwAByGAAAckHAAHJkgABzpoAAc+gAAHQKwAB0OEAAdWKAAHW"
        "XQAB1uIAAdeFAAHbaAAB3CwAAdyrAAHdFAAB+4wAAfyMAAH9FAAB/ZcAAgOeAAIK5gACE8oAAhU5AAIWKwACFyIAAh1+AAIeoQAC"
        "H90AAiBhAAIlxQACJuQAAid5AAIoIQACLacAAi6nAAIvJwACL6oAAjVSAAI2cgACNwkAAjexAAI8qgACPakAAj46AAI+zgACRAwA"
        "AkVGAAJF5gACRqQAAkuCAAJMqwACTVAAAk3iAAJSOQACU2IAAlQJAAJUkAACWH4AAlmUAAJaWwACWu4AAl2zAAJe6QACX4wAAmA4"
        "AAJhzQACYuwAAmORAAAAGnNncGQBAAAAcm9sbAAAAAIAAAAB//8AAAAcc2JncAAAAAByb2xsAAAAAQAAAUMAAAABAAAAYnVkdGEA"
        "AABabWV0YQAAAAAAAAAhaGRscgAAAAAAAAAAbWRpcmFwcGwAAAAAAAAAAAAAAAAtaWxzdAAAACWpdG9vAAAAHWRhdGEAAAABAAAA"
        "AExhdmY2My4xNi4xMDAAAAAIZnJlZQACR75tZGF0AAACrgYF//+q3EXpvebZSLeWLNgg2SPu73gyNjQgLSBjb3JlIDE2NCByMzEw"
        "OCAzMWUxOWY5IC0gSC4yNjQvTVBFRy00IEFWQyBjb2RlYyAtIENvcHlsZWZ0IDIwMDMtMjAyMyAtIGh0dHA6Ly93d3cudmlkZW9s"
        "YW4ub3JnL3gyNjQuaHRtbCAtIG9wdGlvbnM6IGNhYmFjPTEgcmVmPTMgZGVibG9jaz0xOjA6MCBhbmFseXNlPTB4MzoweDExMyBt"
        "ZT1oZXggc3VibWU9NyBwc3k9MSBwc3lfcmQ9MS4wMDowLjAwIG1peGVkX3JlZj0xIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRy"
        "ZWxsaXM9MSA4eDhkY3Q9MSBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0tMiB0aHJl"
        "YWRzPTYgbG9va2FoZWFkX3RocmVhZHM9MSBzbGljZWRfdGhyZWFkcz0wIG5yPTAgZGVjaW1hdGU9MSBpbnRlcmxhY2VkPTAgYmx1"
        "cmF5X2NvbXBhdD0wIGNvbnN0cmFpbmVkX2ludHJhPTAgYmZyYW1lcz0zIGJfcHlyYW1pZD0yIGJfYWRhcHQ9MSBiX2JpYXM9MCBk"
        "aXJlY3Q9MSB3ZWlnaHRiPTEgb3Blbl9nb3A9MCB3ZWlnaHRwPTIga2V5aW50PTI1MCBrZXlpbnRfbWluPTI0IHNjZW5lY3V0PTQw"
        "IGludHJhX3JlZnJlc2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj0yMS4wIHFjb21wPTAuNjAgcXBtaW49"
        "MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAAuBmWIhAC/n4EsyfGJ0NRd+FkezTS74EmklyuT"
        "imycI6LWzJiDnqRRcaQg8kinJ4GH/Rev0P47SPz2CM74qnQ1pKuUOzohgAAAAwAAJthP3Kog5XTs1WKBX51oNvNSSfeqHLiB8AE4"
        "7qb9Y+/H0tsxte76J+qlpfOCEK1rRB6RRpLa2swtA5Y5k9pXK/osSKRBJE//rPYMkDtHDq+MEIpN4WF1j0bVhaRax6HAxZa0AABh"
        "Fgg+4uDnYFYxLWYq3t+xNB1bJM3JjN0ghJ06tdnXcr7w843mW3vWXDLZJ7zXbpBZikNYAv2bl3cUQHx635HWdBRYgzfzEoEbnxH4"
        "B0lPqCqGCIRzjupsYkgZg8ARsGACaAoVZ3qRaKbS6C6aNVAWG6AACTz1x9oYP/cK05d6JHwKP/Zmu7q7APQCelZzDgUwmCmn/zDi"
        "FbXap2qTcss0GphmAXNB6pXtEIiKpkQLG2VbvZH986WqwoepfpiAR3EYnQLGfSBspgvTJY2Z6vAMOgN5Jqd6Bx6xG5yNjIPABc2l"
        "B3A+yWnH7Z48ypItuE6o/VEBCoB+dtgU3etMxZRqpGGwcW7mUdom3Vilsc9hHXALDMiCJ4+ierKAB6Hb7/ZoH/zse2zshlpYzgU2"
        "CODB+nPupcgG3tupdLM4J0YGBWcVxBU0VnO9T/2FwHAIRQ2z76iIb1QlaG4qDwGlGpmE3IJUJbtJF7CaOAjHXKX+gFY4MNS4avhH"
        "iWSh/relVueTWwSA+l/D5zfxY/Gk/gKPVHZt7Nl4mdyTW8c+r7j07CPbc7sv/6d60XvkgqrBMu4x9N1metEnjjNrq9s0qVUUhor/"
        "wmhSFzXl8K89ad/pPuKsqBf6kXgV7X/zaGGvrxK59wmXqBY4pzBqBT6Dd2z10Zu95mfNi82CYBq1rl+rtcvqIDt4mXKbJWd0dPF2"
        "xufl7fZ1/NJB/29BmwWlOJBoK9mUYBv/9eU4IjUjlSuooYjX/Rqg96MwOiCMvsPPf/cB+1/rv/AD6Iqq+An4gpehCwQIOyeoO9YP"
        "37IfszHywXrIDLeySRfpyWQfcw3JdkCxr4bqKC6IwNoa15H+MPAyGcKrbqb3HdfmtXSZVDGOgN3L/roQydb4lmJfVKReud16rjPp"
        "kF1i+rn7yMAKibTWBMMojkluP3UnhsuWuDVSR+H6Ph+4g8eRQz1alFJUfNAgh8fC5ZOgmiBvHzgnNKcEQm2VUUqaEIELsIcqNiVM"
        "s2bAr/73L4Tk06P9YeP67ees3/Hnr35nvVufM5hdZphJ8jLwdTOucg64i/JauyxTJGFWeKAr/gWqX2iUGoY9+o+4wyJBnugHV3LZ"
        "fC0mGbbzMwOmPU3e6RYnkPHxUY/7uclGP0hXkqKzUY5rInscv9Q5E2663FkvE7de7zqtCfCA6p5PzOWXHwy5oL6u20wCXP2RLNDV"
        "Otn6hGidPp5DDf2aPJM6F3kgW379W8eBfLZHSxzMFneRVCtvQWe3+3dzP+b/FVq7KlVeF6vtx4R6Mj8fYhHIHRokBVeERFbP2PdS"
        "13P27NO+ak4Rk+oMR9KeFx7g+mgpdxDlncZNTRweU2+3j/mtSe7qFb7tzljP/vcFL/A+RXWSQX088EwhBs1mQWwJbeAoX1SG4Ifh"
        "6fnedVLoQM6gOGniFppAsbKa1L5OY+UJORlNkmicHOgZwsLFfm7kkPIKP6PDwCkCE0d485rWxEJI04csLzRfsVGkFfYaHEFaYZ6j"
        "hl6sUXO6NIr3OjTKD6OtHyuPQADfulaPFBm2V2SjrzkkkhYOEGQPHS3GtRHDuaGt3JOycKBX6JMQRpZ6qDzOGtLQiptKxdJHl08k"
        "gDAvm+Ie3kgODD1wqdk5BloAdg9V1CyByx+G/6VBnZ4I7ihxHW+schydOQcQbQYKatbYBY3ZdfiiZUmJvchXfqa+e/W/0UGWeJUn"
        "DpjhNYQE6ffl7kF6SysMZPudVnCPBOhn87cWLar3UvLClpep2PepU+RVLVGk3Qwfn1MPSFra2q2rqblXK02meyCJBjOJKkEiGhaK"
        "fP8ZbR3cJdfgkYZqEgnpcLJX95G6EICU3csdDGyLyCWHW3UnuGgJi4T/HuACJt8YzIRHPwyuSLSDStZa8W1OedS/HSGIngKR9ZuM"
        "xrNTkZDirL6WUJkL/o6x3iJKyxDGMqUxgJtnPue/y/RXVMcF5gLdIXY/DBvIAnr31dLUiH+P7Zar0bjhMGKLRF+j6M9CU9qSiAzw"
        "9gbKl8ByZzbBVqb6QvyY37D5CRjq73zbAgGDY82oxu1o93yIfT/sFJFVxM/Qx3ff1irTs/pQ0kw3tsf1/ro9UJ5RfI/8NSayMScy"
        "lia/ljU16lFkmlLoZomue+J/0RuyQqrNI7LOGhir/qgaX7LBisnfsdZiEVoKKTCGEZvpS7J/PLrM4JNOecQmAUFmo8my/WQd9ZU3"
        "YW2UeI2Nwgm1pksPL8Bn4iQj0TVrlZ6znIYezcwnqSAt5GkomgkB3KFshivYtPPyJsXzRlfrkEEufWC7LTiNQACOcgrpmDE75gcd"
        "PYEcMpqRZViKlAJXnoDi0/nT8nzKhgk3lRgEi3vExpvzpKgXSTKmU0D5J7LlUoaTZ3jENMgKTby3oE4NZJGdW2BCbErgq90lQVWn"
        "48U2ge2J3x4fSujzE1KH48COcj6nkHOJY3khT1SXSB+cAYK2nksC3IAzfhYOGUtd8iuYJcMlv+uQTyEXNCLWwprFsvrdoI51QfvV"
        "IONst9P6JtfNBgMlR/mkbdjlLVh+Mywj4VzhTQCC2SiGMGEmqFWaSkuYF/+J2rdDvLXCwaA+NBgpxstnwmpxLxXenaAAQccTX970"
        "q41Jy7YkrlJSctCLhBh6mY4v/O1zEqmID8rx4fZPxeykHxGaC0G/lhpkDB/uuDIvpR46tUNdC+w6zNr+aopMuu+jFcvHrNaWPO3T"
        "+WdT+yr+kTrBrMMlcQxa/UVnPkvzB9lLseP7ksAF3tlPgkZYcsly3H1sqKkn5yTyleA0fK/RLjSaFv+kKDDyyiyiYzTwAAIzepxK"
        "GaL0jJbLz6f8YTeJhFOP3IIbYwAmSQpcJKZeY94D7ywsIwMbHFNa3r3Vur8hfioAjWiqzkv4U/8Zs4z2aoYJatsrK9jG7Pit3Nks"
        "dQSloGYBZVxjLv8OWfmNt2DpJaODOiExaBlrrMQuJSQwRORe7TvbwtVUTSySkpNlRYWw/2tgnc8IyJRBJSauti+/2cP9oErmmfr0"
        "KUpsvekZQeZb1w8MUNoX4eWLBvrAwvX/Dnbn7pXSkL2stWQ8+YjFUlmLZEZoOB1qQoH9+29NLGjiwPrh2NkGEyIlkRir6okMtD2E"
        "YCdvA6RRDd/Z8H0wehdsF5DomnFdrItvwlDPPprsALc+dPBhf27gvouB6yY2xFqymn90W/s61NNsHMQQ+jWU4LYsOi83CkTMLm+N"
        "+wbylSNbGPchzhgLZyKnJyte1ur9tPtCFL/luW4Zl3aWx8SGskF+OXbFzQSg/BVhT8bocuDBuFGeQjLD6HgGYJVNhzEqj9+yDJgW"
        "YcO3q1Up2JwYOBzmVV2QaT5x/43QdBVv4Jq6oIx20Y8HO+EUVux/zilRmuCnvhz48T17bmjabn+RQAnCMI6sxSAomQCXqReFEOng"
        "rZJz3jALcADtZ4i2Rns6M+K9YC0pPRHA74AU4N9a9xzUyUy//uZ/+nHAYSp08eXjuCbMU8yFj2DIBdNwghA6O3f6x8I79G0G28rz"
        "FRsjK4I0sshGIAZdTsahTHZ3kYi/+j6ipoq8C9Mg6KUjYyDIEUDkBQ2fOuFhgfAHBLc4R+RKOl9wtLbHNVELhEp8nkkEWn/x2WlC"
        "K+e/0jbHkX875LAPTmziaxChBtVcNrWCqnF91dxxAEs3s/Ei05fI8/MYNpFPss5aAAVliYP/hW1mbHqBbDrEfwwEcKTaleevR4yo"
        "WGRkS2KMaRCBRdiWC5LLZR7K+SRo3SNNBSvLSmn6C/DV416IAJC3Zxr0/ewvbWaBTHN/53cz4BXbKG6n1ONrbTno5lGizc5EM/ly"
        "aYvW94SA72sZMCpBasQKR1uX8NqRYqULOe3QAAabF8AjBVZMlQpDU/YHADh6gs4Uw6/NauoZ45OTCFJcKneDZ5doS295jseS/zwJ"
        "ogOOkr8gugdBc5PnNoPzxKYnm3hlgYMTAcMM7K1mdy4+68KiUJs1NOohgro0KCdgUNtCwCltwZJde3xooe1bBueMOYtyVGnu9cMN"
        "g0gqIhpKHhYq5vRbk2/UiatQOD9EnAIga6MGw046uuNvnvcfnr/XNd1wCXxXTAzieyZ5AzDiOgDAC6G0UBO0NxIsy4/O0dOG8EqM"
        "3yz1KWrTwF2ypEuKYwMn8Qt3GVqtoIOp/OeyJbpFqMgp2EJkF4HVpemfnUxFp/Z+SKUrhyDXu8C6xvPOJGolBvyagT5zzxLleNQb"
        "a+ESum0sU2dAz34cNuU9LBXl3ROkraVLaIoUS+WbOkFCqfptcPULP73CyVPAHWFHGl1qs9aDMAWFQN/jKpn2eBpFOifzSaVZ/ota"
        "ce2BxdaRY0wtpbi7u4HKbreKPG3fGDbfNTnBxnu0JqoADE3yJNOixbsX4lphr5JBZtEowGDIJJHP4AAHeNBPCJZOudh5nKS38MBq"
        "uNcObJPNGuQF3AAAAwAAsEmf+9u5uaet7FBFSaUJwCs1YlfDq8prmZhuad3a/OIAB+owbvUr2Sqk8aCtPBdK73ylBcDwYu6RIzC5"
        "xQOGb3K6OYtaZRgZ+pv7SiYf3Pc9iISNu6DTnm8Mabe7Z7xzBACwMinIHSAvFtc/PDQkd03U3tjAkZgFeqovgR7RT1t/8fU2eOc7"
        "VBCKKg5uyFuMmjX6xkiXQi/ACsIA3EgEvbp86gBMF4TZCE19equAjkMgFBFLa9vkLVpj9cMuDwbJ6Lv0s+XErNWceDMJUcIg3qcH"
        "t/zkG37ZdKBqy8eaXP5+qxyIGOUIfHkOBxSTerENjcOMOK1emM8LRyg+d+Oj8h6O54tlwHv+OzT4d9xDVZ1SwIy/pe3nZ7XEiwqx"
        "6d81sV7nVoC9r51v/L4j06c3ePuJ3b6At6i/BHNARD4hizkQO2B5lHf7SzBfudvH+cDn0/uM7liXNG/5JmyZTUIOPUbf4GV0AJk0"
        "d0yevL9cexZbkiBukn4zQWxuwBnpFUErDWZjcTCQE3J5wAuxLwKQDfw2jQ+NvyESBsZiikiJXwO8RgOYwPJYgFSS2Ww4iqf+wLbn"
        "g6fhi/xKMSB7E617iCyI6GL/vamRpJLIDMDOQy1jCSakvgkW1vPMIDgCKNnMMgpnSq//z8iXgr/tZoIEW3KPHaYeAtbqpy+eEUYk"
        "b/FDMrm/rEtWZvMnCKjHgz8vAd4KnLJkN/WHzRfuH8Z09vqs1JugIlVYAB9U14ixRWeid75SAoRRpQ8GA3OmIr8DpJmXRCtPh8qP"
        "43goUjg0mOrr77nB/4L79N3YS9q2OwtflvqqwL0AnpSxUTJ7air/1sOcdn7jewcgbh0sZ1rcgKOq0rwZ0xhOAUDl9m0uRlD6ZyRO"
        "Sz1XgvCs81etnbPfVgE8RxcneFHR7lx8BKFBuBrpjf1B9Q4kXP681tW3hZ5TFFIm4ztS9u0MXTs/8PwCHTtk19L8F6lZ67m1n4O0"
        "zKAbdXAtnJI5w9rc1hJIhexPWAzWCfA0ZdmCCjg3NOk1leaMpJarlftiHsyDkjam/Y9+vFm0WcJKFmrQA33bZBb4XgK1oLWcYm7v"
        "6FWlRFqh1AJ4fIPkB25V9gM9dPVnHhgGeFLD5tqxR79nAWOiDFOl3PaFUmmsl4ja12mOXfIhmrp0ZvBPvrOaOHBZVLwkoda02ksX"
        "evR1d4cZ3uEhruKimzdzFqs2iWvuC/4XddS92OAygyhAyYkpScAcT0N2ae1GBm6UvWP+OIWAeu2ogNI1hrdjJ9IyoiAkrwups88/"
        "bobaCMFEZSLJn33///v/ZKeE3QXL+ko0DYAAAKAJUhPhOqPjEZoSZaJPDVYRCeHANiDti/Y8dC7EgEOulk6oKBqLBdS8d/GwvLK+"
        "BKMGDq7+ddYlWH3PsvTBOiFifA6zpcAyQD+YQ29pVpIHfiVrSHAY4joqgQm+Xa24Xcs/DhEt5m0dCMPEelCiNMxTnvtVkoi/MBos"
        "MxbuRunlz+ddL4ADXzsALuVsz4Qs5Wlmxfq5uCQ03o8N4IZZP7LPzhi1lgaCKHGPVJQZ2MWhBY9WrLU11hDCc43z+sae7fO61WOh"
        "QKyVMsoFallnV45YrAtjcvfqsFqdryEjqGjPPRerkTgHRFCo82qbluOfNbAqnkwNJeJd75bvG3bvqs4isZgSDCn/mJA/Y5Gh3ocm"
        "joY6zAjMErWAZNJV9wIfwilwleulNEk1avuNOJ89Z+zGoF9Y6jbh23gs+1n5hqLfWfPLcWO9wuur8T1qXyHOcA+/1idcI+RjrLA6"
        "haSNNlxobL+3Ug2tJIY7jBlDnoFdangOQIs/tvoi4ve0ikC+S96Mszla2jfxV6STaqSIAFgD6LBXxnBzha3/MT4D1TnaNmm1FdCF"
        "7XCy7S71AalWH12TXcszS5bnVvnMpzyW82kcAncYmXDzUrqwZXZhLmXwl99InQOUra9ioQN3Yg/5pUwdhjAKuBnr8uiuS8KIE7DU"
        "wePMchBTL0d2wT/YQg+G63h4Ukm7bOAxlHS76SyXYhwV9mtpE4RZ6yceFou6QC4Uo4d321TxQpiqLf/AxtH3R3H66t6yvlfeJege"
        "TnV56+jEE5M2NVwAIT7wkX92i8L1Wd5MlhU4APS1ueMlkLEmJxh/y27vSuNyp1MPyKw3gDF5U+gTXhA6qXC3bNuP1kIv8elQFYcV"
        "9let521p4enAqto1rhFu4X2YcCtoW4IXnE8YMBfgEw0wGI8alzhruL6zcryUcK5ETvPsPijZ1DUmVprOwH7MAeVuBri/BHdnmGYS"
        "pJKA4MPfSmtOs8QtbSz6SzM+YY+zWrNpxT58KE8NjsNIasoknvXjmm7Yrw8F4vOzR1uQAvR+Bie0TdlSUP9EYa76DIEKV3pO8yD5"
        "rKdmybCOtFO4FSrPep5eRaVrNPhFmYrj2wsAC/QQOFIZS9OGto36vaNQnhwSbJTdYzY8Axf0EWBFCYJuWZRSUWGSYa4ZV3XvRTpn"
        "ieVsn36+p4IdXQkDwJj2IswoGyItwQyUOQaat3Eax82JZB82U10/LwodbMSAxvjOmIdEj/pTBNbfkNV4cpAsIP/h8QcY9aFMQSDZ"
        "5uQcBDHiJSi8dyAhTL9Hw4FlMFNwBm/c+Vm9yZWw71T5zU2C6PH4Il+Ho4U+VJqRUATUDGhhvL3RLYVyEZ4EsRREchpIA9ApJtIy"
        "NPAfd7/8Vhsm+OQEkTEk16qhnpd7SPzDV3fy5/c6oVGKcJf2HCojT9Z8eBxW5BQFkQTHx9O4EBtDLv/Iqezc3polxZUGpE9ftAPY"
        "4cNLRKjxVnxyNFp8EgYPGHSSQtvZwtbU+IIsMb5408r4g8wg18nAQ1F79hZTsQ2Nz1GumPBwn2YhWATi9QCEyCnaCTBvihTPndNX"
        "3jtn2UduoCgAVGv2PKa+BTd9NcRDQhD8mpFmeKZJnAOhA+Hs0e4jrGw3nKgIYavFpia3wzgiHWxeARfjLxl5Nn5+Iume6Z6Jw9jA"
        "Lu0dZU/cJwSd6XKl9BiAQB2VgXVYeWNraKr8IGMGZSIZuh/o/g2FkGtTv/aQcFkSGx10GFpAcrvyn8zEllTnbAfYsY8FHEK4zb1i"
        "nDjgDx2/ocH9peMgVjlMx7EUUNHM26N02yqsZHejADvq6yb7w941P15dCTV571YIAFiQ2pCPfoqEZjYKPSROuEmiqsrbCVCD2R/2"
        "jBUC57IBCoJnznje/omO8KqcFAW9LcGuuSCppy6hnm9FgB/mXQG6TIg4i/R8Ecn+ptNdd9OK4MW/22eBMfqCA/DfEBpodo4/ADp2"
        "jDg2rFsUlxuAlzqMc1nBsX7Bax5DxWDYCrMUPIDM4jEdxVD2xNrGHc/Ns8OjeKvRa32RB2SyIfhQZr0SX1vYP/w7vlhicfU2MedL"
        "mIsEwSlcuca1KqVkS7Poun1SY9q/hgwcGobnyO0FBdwfZn+2CBgE9LcwIEXGLHiU6OP8chNtqSGTck0yvTE6cVa0huUNnUahL5Nk"
        "BUc/iZG371VmwjIcpPBdOm+icxWHvDUH5Tm5Kv1UXd5fog0lpHmcYDqX3YLKEkstHKUQwMJVp43vzbgFw4XjBJnNTsN7ch4Ezfaw"
        "SAfB0I5jHRgXY47nVV2R7R80RPVC+e6umbjtUZNtuByYaWoSW7h0USnhYaTaHWg9JYSW4y1Pt5Yvf7zvLGkFsxZ9+I8VpUt+IusD"
        "n3cSElrQsXbl2BcvnFvpF350e1ZLLgGi9vzSLafEU5pmwGwTtRz4FQRODERauLNvcDnMP3VdemnLBVLQvtO+cZlFOK/eEcMnx4AL"
        "NIQIBQow+BtzkwZQiryA0lGuP39I9wmQ+JwsL9xtKYU7PTaVsIkkXqr+izeINBOn53gWB3QCZenV5z+IfJuESv6+cJ/dBEhmRjm2"
        "LdzURjU/N4TseXOygCCSGIDjNMwrGbpce5m/zUO9vCWltLu7Tw+SSMbtPVki8n5I5waicD/H4i+AQba8K9L5yVSvevLbNw3ax+en"
        "WBjQ59abHCD90J6lTS7p5Ns59IzE2FTImm4Ahg5lLupb9N/WJUZ2mbaB8ChekoTUcXZDoaojs67qXkfaariRJCCgxkF4bn2WQERX"
        "cKNP7sJ0vS+BMQs4aBIlCe+HLAstGINU4HLlJpBZ9PLYn5nN7mlLXtZDyARry0Vn6NfiJCXToZWhEGSTJNoEraLGUyBaec/p0pvB"
        "/DVpEHNz82CcyUNzwyp03w2oXqd3mVHUjZHGzx73qMLZKBsKYmGwOQleMGADUuS2MZDq/aH1Ozvl57CwZBoBW6jUAhvL46mcPua3"
        "IXs7DRWc3yY2wetY560wjcbSDQsChsX3/Y74ZGEk+8rsNHR2Ex/aNhn6e/QMrSOF7qgD1MMUFXVWWjLpBIEtYuoLy3SLcwyYRO4F"
        "vKbz62trVdtTSZxvFfyMHz3Lu+aZlcUprVY8Go+VEaPtzWZx8Iq8WTM/uyNg0JVSw1Aig0RcI1uITDduchBEem6paeYBrlSf+mpt"
        "B+KnBnJtig5tnnRcov8U8DeDUS/uHDinYn3vmOPMet+e/+x193O8MpvVSBM6JP6fZDSLByrs8QEK4fDbzZuoeFehuTc2Qj2xJLPL"
        "ADUZ88gvHYVezQf1W8aC09x2LrIY5MCKUyMXZIpVzgSBgr1inksXFhgdW9OJs0NfVlg5hdPUm26yptAZJCExl1fJDUGUfFKPl3ch"
        "F4Hy5FfM1uT+9EhtX+PRt09r0tzoI3jCkaVhBBwAnGbqpSZwgfH6+qZt1ctEnUd+3PRumgkG12jYHY4uSmb4BnI0J3B3XIis2W0J"
        "dAY3jUhresJrGyY9LqX33H8QA8WHwqD5IIEFW/+hf3BxZl+amUDzE1mP2viVqMN52miPLRHDjthUHSQzSIxWjtAn0NiKTSY+Ov02"
        "KRb3PyS97Msgf1y9PfAulI8+42xkC+FWYUj0yGlURd/Axru+zqvikq1Z4dHQhn0FUQYUlMhW8TMR/ojdKT15JtbtPX24spVuXErC"
        "fOptaK/qbahywhM8mwMP45ijJ6L/DJm9O6Gun7MFb8ykymt54M7nuiJGmJJvUj9GHE0jbnrCSilq4gjKzigQ+5g1yn9CVQhkXUZn"
        "06wckqws1XbSz06Qy3M7WljUchMIbdA+C///Azyye2r+z3zGOwKPEKHOxL9DH884EjgwlRWNPNliiM6ppJ4a2VNyB6tPpELIbU8e"
        "tpkMSarads+KGIoeA5aTYBD24qvYgvU0k74BupzgrE44NzqG8dyX7CAtiah4jGdSG/4PnU9vqqkDA5EuYhhQRdGXOIzs8q/h+4VA"
        "qB8RxIDy6vf9qJveINr2Re4SkCFdlWsPL1fm0h/wjgLHj2tfSlfrO8cMbbnlTlvJq6qTU4fgUPiqiO3UZ9TcwIYrtXejrfNVp1AG"
        "d46Hv98IDlS+m1c4AkxidiKCrg1qCGcuYw0c/XVxZdpP50DPYcKUaFWh6+7kQMshxRGeoPkwDIQUaIqqSIj/uoHTzrcxcgAILtvW"
        "voZnGgid46fddaGJboF7IqyEfbc1mPYmMVVzXoJSkQx6c3HwWq3cPgH00zQ8TbfZSGH/Ji4kX8dNYMCluzQbqkIB+5S2HHpjsZFm"
        "F3C/KV2dmXULdNrP5G973UUfK4kAsQKRTyZe+fJ4baiGTWcAbJO+ZLy2NQ7Z+b+oL04BFIcPvChIVeu3G7A7K013+gcK44TUQ9KQ"
        "hSuG2oefab6AI0MPiTAb5rYjHqEnBm7i3+80k65i8ErYWjwPcAmD4fJ3QTfVkG9ucwquoitKj2U5MthWVw6+sEvXw7iVyASoZtUh"
        "0m/eAHBsaJPY78JuiAgbH56RdmPMWJI6O2qgTaBaKPfR7qgM5X7i8hKJiJSyDPX0DkF1FhIuQGQHflZcoZa79O793b/K14XsBvkM"
        "fUxJlPdiSTZL/907f6CxBmUpEwm4Q5JRihnM3dEN+HJeU2qxp4kR2+7GEp4pbeSHjx3PLTvvReCPVXrnndvwlGTFKy891IjUtbAi"
        "jxINOfnb8VmSf/2szROfGpGZU4tvSwSizlwjpV5qO3A3izB4TkpXXp+gf0hUxKmu7qQl63SkCr1fWg2E1A0d/tQoKnZtUihUefAz"
        "GWrQOD2hICNNnMBP+o4VCwBi0ubYCHpoSNswwYx9uauJdRGgsKKLbn6kOLJUaUyL1HCXbQZjUDhoVS9VgN3NlNp9o63XpHk0viv8"
        "UY55rKqYyAbYef3xgVNoQYIAx98IsqCGwyMttOxToQKEg50rXBt9I6Ox/Oao5oAJUErLnCA5tpVJ3kQ6pwHk5o9J5wduM5G5ZIdo"
        "MfEzhnn09lVu1/aqwoP9yJvJmKYV4jc0KWEj/XUSwubNiPV6bcxQxKBCEoCXsm/OvGKMvGypmyYm2xRZzc5zLjXxhfoxl/H9ew04"
        "YL6EKddgqMhfP1yCGOUXct0gDetrJcm1Bbjx7ShruXhGWO6Z38Lp+M0XMUyr/lcurT7V4ZSZSssMoljHvHwcWEENteiTF6bA7al0"
        "G01Xwoyb6bhp8BR3JzYA6FDnZjQgrqfLJP94qvu2zw5MIhLjyLnd4iYASqBSkPY/9VssZLlrXvQZ/mXiQ9Dwde2AT98lwhtciC/H"
        "J9aQ7hneJ93+uiOsnQsXnVtJRdPw8/aF8wOIEOreiZXVzerDDfnwP9sjp+1U27IIbRjwAj2ZGjcVHTEl1xokDBT1GAmRWAA3tUBF"
        "vf7myUMUWbmR7e3nLqwEDIxt+szxaFomJVtpDBj4QNmMusleFuIhGKm3KHDS4iUhUmN69yN8DlExWpUt8qGtGkl3M4Hoq4lojzO/"
        "D1xsxQxmAbB/uGzYkAMbuEJ/dOVavRn+c796ge1h8bOmJFom391doku9fBHlGP/L3C0CqY9M0OHvFsRCoD/cs+4Kww7qKCcnzYpD"
        "QVaIe69aH0OV3lAZwsTMdOojvmuStpJNx8+dgaU4i0PIO7n3UZbAsJ3o0rfuvMfXo1UeSJT9a3BsLzJauXFrndC8V3OJ7lhFnOBt"
        "ZOzoWUiDd1ryYkYa4njqT8+vPWPoAWdBi79nPLI7fYPVbB3x9l+I0MicnGu34nhR3ngA30ni84hKbC4auGIcYmoSv1t3lovKBX57"
        "cTvvuhGUq4hXVvH70g/ldVMOeBtEahMQ4gELEBN+LFbSO3qrC7pqYQmSA94+qUmlQdbqZaUXlR5fbl5m0sj7aTjDGS4raWYwHEVd"
        "UNGZ9mLXU8oo6SABT8z3VohYaRTjHqijSQeDWIqpYGxXSC0pLhD9N4MbRRV2FcGGUfsootL5j5QgnW5YP77bhtys2kS+Sng5dt2y"
        "kO0wfIFyRfBldofVZB9ku1Bu0x3LWrd6zzVUP0FAshQs7ZUJsFm42rPiQpwZKQtr2HCwJhADm0XXkfzpgQONHV7lv4NVLizSUlDP"
        "NK5a4ENkt4G+qeJadDvxmt3kj8J3lBBEJSxdgbUf5FhG3YRMERmw44ephJn0rLOK3xmT85MuFmELhe/e2+AsCmobxB7rWQduXs0Q"
        "05ZlqgCJW9cu1DmFnTDu5+rMoianZARVhtu6ktyueFP4jt56tY1pcKW0RSFQVj3ySQTsHuLNoXzX/aT2R3lZ2ymC5cgqzyNqpUc3"
        "MDCC+eiewV0qVPFZoMr5y3sS6YQWCJz/y814bTKfTx8M1r43Kgeo3GcTndQaF3cYlgRPh+05z7sx9GadU1CFkX7xJeMtIVNAr8uV"
        "ziE3nArT88hHPHT63fNhEwoQwArMMVYAEY6yY6HqrhJwOU2/BwjR0t2HwmFLNYTzr4vb+6g2IMFsmJVbqaIwsSxpcqHr4N+YcaNh"
        "y+CYuwUjZ5sXr4GbU7ZESGiAr4wlPp2Pzimt33A9QlwXWHdQaF3dtnMuVh4XA1xCFmC4iVsgdn2DXwRSO6HJkDRO0jU4qCyOiIOI"
        "3RvL7xDD32ry74hHspHac4LFrOCCShklt90YS3eSttLCCTIKQwU8n84/lU1St9xJ2D/toLZg5+SmIAWozTq/NXc5zJMMs8bvQFQz"
        "AfTCh6rZzQIkVgs2pEzT6HHJUyVnnBccnoa9944nRNHvit0EP/qXdAI3MQX1+p7GQuV2sAxH5Q5qCAa0LofppPDeDPSA0waiqHkS"
        "qJul0AbeEvYy6Env8lT4GFYHD3PjskQQmncWHA6ldIjqaI6ASSish+cSL0i6+QomjBhYS9aIzvhOm/uDb2Y+MdeQgkQN1AnMB/3a"
        "iICCS4yxHlYllGN9HjHyo0NWN+kpBavHHchgWels/TTYLmlrgLZlxfIEhFMwO4tlQTN21dm13U6uApUimZ69T/yJiRPedcXjg7eI"
        "6fnhJcmt44NtFrPom2numkjkqMRtaHDrj5xTTIAV9Sgj0w10IRM5L8Yz5DaQ3SA8EjUUim8kL58r9D2Nu9Ghrly4oKTWXw//Nn2m"
        "iuENGUfLuMWBrqMWIIfpAodLiOF5BhI+wLhc3yWMnGjtHnNBCxsWHTc+Y1JxMvWLodctAGhSa388rqt4o/WRQNEwWL8VAPipCfm2"
        "kv40kgCsUInkwc0+n/VYK2qUWS8s+2Lb2A/DqaNVraXMSGP94U653FA3KiURqzAoxwx3e0mbRi5sonv0RSscEIr2ZQiExcWoqjcq"
        "9Flwt2H7vjHWBZ+Sa/cnK4+VDqoVtkG5jFOgIQSR+XwNz9DT9KLk9PrCsNboB+C9Y5n+YHwgkni7JquxMnLSsd8JdYR8gn9Gcodi"
        "LE5oNpfoBr4QvInnqoDhuU3qWREUjBlaDlzQF5XTxw/hUsj/NUbH1beC6ALqp+aRx4i5cDRfPWQsL/OmuHAVS14Bu4Xt2imAtAuf"
        "LRDMOV88WuE9ljZfdckHrtzNioIWFLLUt1w2Eo/wMIh0151C3dkaF0iosPsiiVIkDvgz2wGlh0MqlLaKvI7ey0sZHUogwEBBUEbx"
        "OGzqfWBwX44dgJJd7OUznLRwJ6JSP/mD5W0qylZXKEUceN9puL6BNj0oNTEQS6P/t7mmOwTfcKNqJQe0uHvIEccm2wiSe73CxvJz"
        "oIzRQkna/lEQZF1csQ/0ZfDx1iUITYf7slKTOYNwr8ztCY9dEfiJ8KjHzy/jt82Rzb4mqHins8QvI5AFS5RvquZu9+C1CIXxfleH"
        "RMejPYWP3SjTQoO1UOs3tXtm4WsZtmBbCTcx+8PKGRjFzki07T8k5T6wNhfZuMf+4iot260siLuhdZwKOEr1ySycEATcGux8QCaB"
        "W8n3Sn372XXE/VPPCmvDmJF3qmt25u2ZOqHjlcx8z6U0M8sbBgfYcyaM5pYr6FcBmkiadz1f8ZThi+7eL60G6rEF86DO3thDbucp"
        "Srx0DcBIfxwHMTXVDCVgBOjv2zXVZ4vJk4PoxtSOYocXypreH/w6CVtK61bc06/a38Bi7lP8/7FTKFNIIdgJ3oeEV5J3WiYJnrFU"
        "m8KgMUjatuDh6L0mFGllXILs8NGfyKt/CG5KO+H0Ko3lkL6t/waYyO7qZ841oJbvd+/3ZRcx0D+9GSlEQf+3WSjD5kxcDb3rQTh4"
        "xRuMjzs5lPkXNBgAAZkcLTJGxEvZkSNHwWlcjYK3b3+6V0Xl3Svgbq7Ob7+LAV7YBoyNWb0SZufxkPZG3LZk5b/O4jPhKFQWXy9B"
        "J2CvTHehQrDHJduHXZRbXp8npHYcxC1F0gO3xyHRDXPCRejrBt4fWCsUBvaBdTYg7JRJjS/UZDaFE7340Za3ZBMiUG72LpCzrjBR"
        "HgGQQ/PTlQQtVjJSmnejmaye4muLc4d49Fgar278FVM2qbT2c97H1YEydSc+qHvRG31/ylMVvslFt3jrXlfo/W7KY2Ze5gii+Jf5"
        "0oH5Kt9ERp7ulmOi5RkWjl3EkDzNw1/35Vc/Y0+TLH+GECSqLngtYfgrR2GTzB9Y4mbAs23CIMTwIOIxD1tRH38Rv4BPcYw5bq9k"
        "KTvQK9AqPMbXfybdc5EhxBIFpcKpnsollmfy1eVWixhgXK/Uhz9Lih43l+s9vs/S2FPeFs6RyoldLtXo3yJ0Z6579Ki3fzke6LiA"
        "wUnNIvxu9LRUA+jL0njr0kM/o/cxNN73JYhVa6Pxt8dHudUWLgQkUmL+pzMy3s6UiCBnzjD8bbGfyctsd5YmTfm7/RK+gO1fgJmF"
        "KWFkfxNLRGjcUwkSBeqM0BW0W3xkTyR6Lx/6JHssPYjV4lyRknSgFb/ypJFKsn8XAXPjYdtiWigMeGCU/OgCM4+I4hi0+RkNKGIW"
        "Imw4wNmbn/DC7FI8OGBcRZ1Woq6X1mZeMCXOOjwXT60NUbEZEmOfaj+O2LKquFVMq05K/bWm3fhEK8iQB/WjpIdY5P3Bf7qxGKBd"
        "kj+iPIledRCfHPCzQBVQScDCkN9rf0B9IW49CSJXxQ0NpspgEFbbsOZ9hEXsKa/T5XjbMsCcc46mP6K6H43/bv2+31v3QKHFyHMQ"
        "BZ+/3UAsMapz5bGrY1lClC6PW6qIOjg5eTtTQb3aWmspX9htrx1SJEkMjmX+Fy0idlaVbW66bGA6GhQWastxV4/nMbbV7ULWnZB2"
        "R8eYDPsxFFU2c1VG7FALEsE3tf1FpD1HY60c+xtwQWAmGQRo3sccqijwhu2Ge/LvNvpAYsPaaZzc00J/kf37JnuIHJsKrC3eyzIL"
        "aJ0RoKGPZkyWE7LRjhZY4594PM973S9SXUnXZk/0HZOmmZ/W7cvrrUvGs2wxOY60qNe7p2cez5WOEj1cDWOzigh7yUsbi9n+yZcD"
        "VUone6qh+HKcQRkwbOSYip1Xhv8/qTLifefuX4YD/9BSjVZJ+s7IPSbA2EeMil0AgWZhPHLFHr+6RWd7noUZfpKEtcDlo0BPqk40"
        "bwJ7l8Yf4UvBkTz4KC0flkQBkVr+7PCxBIXtaSoONIl3uk1wawk1xcmiaDgXqijvuDvTBwK0Zpf/s4mbhfNYRB8dR4W6zT15rSaW"
        "/9VVKRyb79kZfkvYz9jhZn0Jb97WgwQTn6oIhseHlxcDh9nnYajheDXmt06pL+Q06mGz5SqG3rm80tB69r9NyfT/tzTMLrDMFlJv"
        "9v3cd3zvht+hgrGNfVD92wsA0LatcW+0QjFoTGRwTFO2IbHvEpYbeZmNBVX9xrDRaE4jeM08+8EAAA7UQZokbF9j+UCkF+dMd6XZ"
        "N7EE9uk4AAADAAADAEXqpCOM99kZPgzEqGoBpckHsz++1/ekV8HzTK+4pLbVMtK5R3uMUqizMpRsw1ogHkTDHRQe3rYVHICC92hN"
        "Ki0KpDhWeW8k7P7BPPBwZG8UITuaR0ch7F3B56eBJ0capFqyJVtM65lTJAX2kxfo2K7XyhB6ui296jhfHgnj1d/ZsYR526X2POvw"
        "dD0ZtVHPMWR1WlAO7H/ygD7arazygMSzSiS5t/VJ6F0AXSBuyM78jIAUWmg3ck0TDqGqk1x7daKdXvShhsPYAsowc/e+Tq5vR8vy"
        "nLNpabeGQQ4wXW8F0gs2FbQn2PWSchvwJIj/zLo99yAjcxxDbgSVUKVP5znAX6xgE88MHobnwm0E/ShPNyhUq4eW/e3dQYeKPcqr"
        "DoPebXV9HS7ho4c2OyY+Uqm1CwDyp+s/U0tLQuB1dz30fu570622eoIlEEjd7FolWY5WSZ/E+VInAl6bJO4RTU3pEL/2mJ2eSft2"
        "wIwqRPUNsWaJ5aU+ruSrzu+n8nmFgBtYBzOKNPCchxHw6HZ+djGXzyVOwhT2uVOTq2V3RJ1CAiUEwa1ytDULBh8hAa7voKTTcQ0R"
        "Fg76c7Z7akusXW+T7fvDDhSA7Is7V2ao1179FBAEpYVn4iT9KMb3is6SIxQoBWJGTx9zKaMKn9lOd6ZdlFfU0epQoTvNOJif90EU"
        "6xWPfWk4M3IE3u/zukKk7xHEnD2B+Q4PGSRKuhgi6b8qCVJHBf4tzhuLGGgoA1zK8FOcS1cbbuTiikEYNDQm68LvZL4SNwMxl8R5"
        "KzEU4CjZQyibXTZmPiTMfQKGDDlYes7Ie3HuIJ5a/A9bAu2HXuWf7drA23ChkG1ibpuz2LAGZpC53dNerl8FgPAflDHgSctnle3K"
        "oPcslrEs/X8MCsYOCUR2UzhmzC44KrG7f6MlLVHAYHeWiGkkxDU3Ze6uCuv8a/BxGwI2Mkci0//91emANWpCa/ka0nngbLLS7n6c"
        "A/+VsqIiBrJ+AJM/QRE2/5swcPC5BbeWHKjm6Srw5bW/Zd42NqAHSUHUYa+m0cESXS28dBDGYQDr/0yUD7qS0dv8KsV9ByCS5BN7"
        "eOgqwY0qaebPvatTy9cwcBXz1w3BCmsy5HANh1DyK/L0ndoGjCmtFD7LpPRgEb8f5eqQgE3aaaA+GhRp2jc5XpjFMyF59RmITiT2"
        "al79t3eAKAQ+uWqgB7hDgymJao2hnax8FQBtHU9MIqwE/qJkLLeGrpbKU0OD6HU3Jnj3GsbHWEm6jhgAMaDM/YDs/S4jKLxjSHXV"
        "EM0THjUfvvJwYaG/ZgC/ds8z5G+s2UTVe4kR5o9YzOc0cxHy3RMUjUlq2jn1hVcGSGLqHVC2ye1/ne7+lgeXCNwujfNB1IAKYndZ"
        "DXZ1bgyCjjiV8oUHYytLFbU3TC0u6kTuSoGnifGB8X+Xmtnz91f+JO2CT9G9h8K3VQ01EBSzSUFNeaOQJzOGqvl+H+16Ea2b5CdL"
        "b2AsH5A2e4PMwWxUCZaN0xTRzUHMbEPVy0vXI/otjw724l+3UFnBvfz1pE5liOTjnAqhilVu4FEshEFA/6XFgtTrxEsyqwCRfG00"
        "RjRNLF1k8xh3X3kMJkdGUXupzyglQjX8NUi5xxsoPqD4sF18R5nHwsCVQJIQLv4rnFNvcXrry0t9j16ULFg5rL2C6nfoAqrw4Sn3"
        "gjGk+3IY9AgXmu5Cf0Ror/MlZNjE7GgQ8IWcoq3ueY1c7XbY95Va/qea1jaN2FtuLXhX7s1/pBorOGy4cmXJalg0VvyvwxoFqcVz"
        "JnHqAkn1dcxrxqYF+zkJyI/BQXbWtUI4kP+UhOOqQYVAnVefmuehgkmbaNdaVdSVjygsBDt0FBRJygNEMngYNrF6GvzcZ19oPQlr"
        "Wx1lANUI2Mm+Geu8jRf0L3UlfPa6B8kFq6DAfnMgh+h7MZpPpjAwo0bxjFu399Aum60782trs+XrOMQzXqCXoItVXlfb+M8/KTST"
        "9lqgtcO5JiygwAM5z6GUHbjyazz3JLTqLg1eVTbyC0DgjV17yOAh6IgAu0H+fmtvec+l7eiG4eMP6bNSGnqTdrwZY9WndIGcFBvm"
        "yNAujOKpyGZVKTgk6nRcn29cOKb4eb4yI2VGFJIlkHtPMJNq7wFWYKc+zcz7IpKqhIUeRJVlX7j7nDNfG7oYPBaSEWCc04qEd3a9"
        "xgQU5Teef8TgxQyLKxZX00xt+tw90K0VNFUX4AOxxtY/WY5y6u2mqk2FHjgKT3uM9SPZQVpew0TtyhCw8ZVHcCbWaoEH57rKivhx"
        "q6froCcq7XJRwI+9n8AirT3dTKSa7T0Ouwe7mufX2rpoQ+kdPpvhNknnbhrkdcT2JmKegXFdou5zD/21K1AYp7YBrXnowGNAwaru"
        "GvD2EsQCMAiALJf9urUCYCZlXJ37g1Okki0v+Oxryy/7p72tvO+U8ZGa2ip6jFGRtPlU24AJno3qCRDKAPZX0VL7aZOlgoU3+JF+"
        "9e43NOoYbtqUDmg9QIVnSCSdU5kYMbe9JjiIK+1g6UHwa344mUn53unKns9OMN+6lpwraLJ0wK5jGUuW8s9yn6cRLUVpgSesqv6C"
        "ZnGzQQ0HTze4GiCYX/0by2USzGusqC0+e9cTJe22srVB6sT6+GErrfbqGd/i05nHVwNvwH/GFEYA15bvXS1lx28oNGXjqM/1UPd8"
        "efWUMc8Bb/E0c2EFMofDb3N4Gm5qV++9NcY+rGxz/msJO3Haox0GIdi3bYCpYZXc/yg+Sf8wRM6U04yblDC5Z+rTzlZ/0mvzRdRR"
        "cTnjq8Q23vlfvRM6G/2gQWa+AqYbEagQkkmyobjDlWb8iGDcZo0WULKcdE8XEc8QAL0aZ22gJpEy30AVZ5Gzru46ejkmur7FjMGX"
        "ey+wMpB9GZNBx3fi14RlJgSFzIhkAH4N4LRsy2d3I2+IZBj46oiLcdU18R8sxlJ+9SpKo6E6Pg/kHMmSZ/0EedNVIln8jH/3Qi7y"
        "8uiL2pOjRTgJjjFS3RYJ+jkd+NigFLK5CyFS/8g4pKSXamkIiha9+qOrAwy0Ck/DT56lcpQeLFaScOGEmmPizCSeH/tkV28xRmnZ"
        "I3KsuUJq9JDRrcyxNpIJXGuz+jqKJNW8P20nuUIVynrtdvQKOlF9JUii1Rhe0IPXVBMDe5Vx5gRkMEcBPCRLVHOYAOPwnSzLmUiK"
        "MFMiMSPCC0r0PWtbRXzU/662GCgqLq3OF//9obU6afiGxdoG9/xXZh5XUhFiIF8Oterj1TRzSnQCFEiAuWmlQ8pekCa2vLqaMdxd"
        "6llfzJSAeOQKQoTAFeDMj9H/ADj6HPDDG4585Mlr0/iB/XScGDemx5hx6b+V+f0eOZRv1f429dlVQzHo5pt8aSqPD9ixbSSGvXFy"
        "+/gEI8Pe6RR4/EoMChnDmYEaWoZg+tCmjbJ3II8hdk+Uizwnolz7yZo7/IQUrafZGu/mfl5CkFB6dLV5SfAxsrYW25CgQREhgI3e"
        "GMy2glfVFlBXnOtr1x/99oGx1g6ymdysBCPstpyOBXbAZwJewdAAOAkzn7JV1EOMfAx8dRX82v6Y6gLcTHH/pts7fHaxf1Dqp27x"
        "dKrX1FtTFIMYHfdeSOXR5M6ALu6tCey4CQLcUwPBL3ixFjxlxSeHGk3+UkI1miiRrqmrfw4zCaP6hYB0Znk4MJrFshznwp4Zg+Bx"
        "FuxZzvQRnpVrqYFT23/qvK238KdQsfa1RJuZVZY7alkNVaE52Ey5Hm+EXACFlNnktN4OaSCdFM+98FgUpg5lQGme07ZAq4EabgFw"
        "IwcJEHHjEbBnRsZP4nx4Uav6U2plQpZbx0M/6kUX2cl9Y2o7DtQykc/bJGmIPOpUosQxs3iELaZ/gPnBnl3x0pc37UPdvSABpPUs"
        "PKir9N/mHfoTGmHGDbR241sKxyofrefgp0TUrI04hHCvsHa9uNxUMEx8qxD4K1sxpOffs5PQeb5r/nEmd5QaziT50XBcanGRJ1dA"
        "MyFOXOb0WNUywOIj5/w6xJ/WH4s7D7oD7ndCbKNYBrM2qD15vzCVrb1EOHCvBjf9m3pKzl7iZrZETlteA4lY9v2Ln8bBSXa0hCYE"
        "i1Otcp1p6UCWRwNzuNL3lQJ5CNkqcsPY+mdfSPCHw41tm54NnLylSZTjLRLvvhKbOL/GsB60F7AsVOrJFX5xdmykWdD941yAUVoh"
        "MlbPyFCR211dn+Fq0RfZJyOKXIzi8mgIMr2f8GhOlPW5zid13Ht3MHO6BTyVprozYpjO/D3wpludzkKWzoMD3Gd8dPqjzn8yT98M"
        "eiJTROtXFuUAV6AreKit/Sin4li3dmSn3PqieT8nXpBAZDcgtYZLHmMJlKRdtseS/UoYyOn5D+0f3nn4aQP8X+dr7VraG39pCCgI"
        "/d9h2V2TewkP3cMww20M0lD4pRN5tdAePpxEVghZVvtzh5QJ0JAwExZS9UUWcyp7XlbHZlXGv4moC1SLQmEweCmOhstIU36s26rc"
        "0hzNcTWoCyMNaN88h0RI+jtS/a+BahlkpT6oxK5sVDVqN/UD5Ri6A8I6P3sqY15m9+KmvvT90N/4+345t6MKslgDkvYYYVP7jWcJ"
        "mJK5nt9coDi/ZqwaAA7HoHvZlnLAgefsdwP99fi4B4xRvEtLUF3iMqdpR7uHYd4RxYjGymFeBwt9qg1u2PfxTnThiyieLUw81QUS"
        "lokzMU5p3vPxwfl2RlCn1vUiKJGCzE57MgoPgsG9R4zxSoT1cG4fvQsi35dZESeN46vxMYmtmlTvS+Zoo4FCWSkCdklcowLWCpHY"
        "myZ1hR2I6DdylgfNhUS2VUnp+hFfgRpTWEM5iOy4QVFmIpDur3bKgy/ezTYZcvycnfILnE8cQDOTIMqL7BdsZnvYrq2jc3wQJQjO"
        "uzGGW0KMt8qWfBxilYeTbLvk6R5iO85gv8TxW/AXAB8hRE3iwbrI1sN7WODuN8eRBPpMFK8C7Fx0nnfrNsYH8oFpJLq7t06ngu+/"
        "Qyzz9QzN+7KqXDcLQXQ9V7vqj9rvrrxeVkfQg28r7N4CAExhdmM2My4yNC4xMDAAQiAAAAA4AAACPEGeQniK/9A9CIBo7WW0hkBW"
        "gPlmx7AFX24AAOCRNaOShkRfk3jdcuB05KX+e9Jbc2db2KHob+7TMiCd9LswA9bYFWvOiY4K84syBlh0MQD4CAwYKZXG9f+as7Fu"
        "woJeWE4WnFHHgS6QISj++BsSlCswVpg+OsgNwVo7++C6CUOTHBBT4iZXRm2CkV+aPI/4foEZcgQE8UXac235+T7JeNOTHiJihKDs"
        "ew/2OOPU/r+0XCA+FyN73N7BEsBCim1Ony5oWgy03ubA0isRJhoFoKcC/9KKEfIpin8x5kzEwG1zqBKtTXgeK6bRmtmxQZBFz2gc"
        "FVzwp2mSCb3DNh1dkcSPMDegAAAFCpNfACmST/QNgfEcPVsJsqhxbewad6FcliJC0RtvuYcLA9+6pQ8vVXEOGR+N6VHvFc2c9M+X"
        "h8YV+LUvwdmzpn1tYS6Woao3IMWEDe2WC+JRycJsDbzxAFRHqYuFxRS+vQAHqB4s54Z2C8AAAAMAJUUFFC2qVQHGyFvtEepFF1QB"
        "UHQryr7LfQstVQbVAutSMgfnBThtpT/55VcO5gcD/tUq0PhiSsWbVuK1Qe66/2eMBVeFXKfoNnfTE75EM7AYEus4DkFyGmnsEFsS"
        "OJ3IhTEIuL7U7x6s2bkpbfx/7a3nnHRUFPcNEABUNuwNyABU0kDK1uWFLyMDwzGmpm1RQ1YzRAV3dS7D4A8YvBwYzBkNgl1jqYXc"
        "9SkoYwkiHU11fANKAcki6Jq7PvonvAkz3Tq2cMMxIRAAAAAcIRAAAAAcAAABBQGeYXRGf82NECgrq+A+CkAK9aatyDno5w46O74Y"
        "C9nnulkX/T1fnxwsrDBQddrjk8DGSLKIpY1kii3XoDfVdzomlZsJjpdJw/oMt8BkTu973uPopbIo+7T1OAZweHxr8lXc5yANMltf"
        "yA4eF0w9rxo12M/MXoHQ1v8jZDZtPCpCVCvXzJgZJMEPYQuHKsl1WvVOBgn8mTge18AAp9MgAEiKgF9xeVodt062AACTJtaplhPY"
        "T8sFBhudgarvmbQGLTLOhcGtrqwHy/bOPU3HCI5OI1j+Fwp3Gc4IVH+ZeVyhVUm/aRRYqwgjqk5Ed+3CMPm47RdLoxpOHjLITz0G"
        "e4nrPNXSMCEQAAAAHCEQAAAAHAAAANIBnmNqR38p6fsW3OoqcWdCPCAX4WLKTVGkDhGJa3doq1Y0/viMA6cXUhSjjhZm4xz7Y18Y"
        "DJnm8ebs0RDR+OH5qDSdrRoyW8kgJ/05oepjF6BGrWwqi7/ovcwK4bb8TRJwRYe+pvMj/yAjeDnhrV5GLg7AACJaO/s8PIYkmRFh"
        "h/rkUsoGq6ZZxOfqdrUoWnsvAOx6AIbhlweB/yeM+2Q6Ney/Dq3HdHmkomB8TdiXkYykETGiPGlxNqSsgWiVzZZ9u1qht4VrgkLB"
        "NoRj7LUNvCkhEAAAABwhEAAAABwAAASeQZpmSahBaJlMFPf/WSCiYXRSKnLS33GQS5Ki976OAwJPoOlvkAqHoAAAAwJuBzj8zZQn"
        "BqlIJmgqnIDKOS3VM1yyf52gTa5gH0+V+O/VyQZECvPkQnfQEmc+DHuJNrQoAOjb9QaWRKqAfmGVCab/Mbf9fLVZNbDkZcvsblNc"
        "6G5mwyYeYJB91Cvg0WjMPuc+iBEg2EUwerCgceID0pq6CWdm6saLfy0LUtx6lter6/R2B7V7pW+glQViXb1NPgJ9ANl7yTey0pwL"
        "YtrAG9kjmw4fgm089I7UuB/W06JTOork5AtZL1jnua+lt31AVnYu7NY9ogLkpbl3K/prwmY5wDO+COI6VIiPho/YJUoIV8/wJehm"
        "LOsFybtlAKS53OejJDwshADzmhtxxKma0G3eFKW7t0D6Pa/TxrsYrggtn8lCi2CmtmMbe23kSwZr0bsgcB1AAAN4J2QTZN8gbCXe"
        "AkD7mJjAWC9XN0jUF0nYjdhaBx2nWiyPO6NhoZk2dJYRlgrUrTmL6Dw1/7RRRphoBapfvHxptS9VIvZyoJk3IKIecif4flesGF+0"
        "WSHeH6iyFy2S0vNe6SAARJFK9yOCNrdqZYoryxm2dvqryuFf+sr1WDNe0Jdcfl3bPc61EcP6GcIS/uITEu3jD2MDAmTNPUvEOn3B"
        "Kj3WxCYEe0U+MNgSIyBK07YZufHFlykKJLmzaakorLGNPNkirRXlMwCO0LP8rnbUr0zzeetQEjh9+HONwAcxnm1cc9M+5gmxhUqf"
        "0mBcxIRKFfuFSKMJYWh8kWLMgxSm+TSjpKDtNJ7e2VDg7665WzDyA8D1gTeORHBB25zmVQxqe3O6FdbbDqCj44bwu9vtiVQqvE80"
        "/sYufuYKlCAgC9PNyQpyyodPf2aOT9UP5woZ723uNXwZUHfJRSWMiBEoYt18bKKu3iVe/44/kADP1JYhJfd3/5s9GNEAJJKp/xlQ"
        "rnm9M7y1vACybOat1FBCxttlSE8CpYfKmlY+EQS6j/x4uNeNwJIPIzEe6yvS+Vi2s4uc33B6+bLjkmZsJlWCapxA2K/av1MvhXhf"
        "rOYdRm/uJ0XHf2Hs/GSGd5d47sIInpMdehY7w0s4d9NnUcgVBUp9UlfoIAKNn41n5Nm9FFJQoB5Hd8noFKmnvue4T6d4zN5B50v2"
        "ZjXH8uuUmwE9MviVtmhQOE/WdEQ5BTtMUwS7mm4AvRYy4JsMGu1TLAl0bS5OtzTLOwuMIOSG/pgVskWrBayw6/flyaWmzls8mEN8"
        "CHLSghGfQQYrPZWKn3xDFQlbxBo3zTmLzrfHUZeXu7+ZfVD5hG70Kq0RHqNT/lY9wOeSKB7syy1h0WxZduzRkB8ia7RolCouuIHs"
        "FB1JVudnobD9klrmPzQ0s7BSdk8UxnK6x3vSSpT3J31UJXcXz/uhtmCz/kcQkAlQBgy9zP93E/lwT8eOGwEdf3S7LN1Hu/PNXFtz"
        "ZVFO83zIu5uqvLofSU14J9MhtQrqX77ZpzEKRTL60HhuaA8KML8KVcLwhEpaXJOwsdec3jkTRpMgUy6vnEAF+KEZAAADAAADAAAD"
        "AAAVKDP7IRAAAAAcIRAAAAAcAAABBwGehWpHfyoeOl+9HycAAAMAAAMAABHArPGOGg1UqoTn4wouSWwCac0kofS/aw2E1HKTaqOh"
        "ttI+6hoGZhN1aZOgw4pv2u6MVEOl8608/wG5RLis6XHdd0dIiYPWEeTb9RFbWno1ST7IVUSRlc6NxFXWtS/lfBdBAH79InA+vyTk"
        "hh0mtoJGczuhegRqlWGxlMBxTMxbxSwK18WR0b/9SlOkc4P+o1wrFqk/krjBhkoqCVz44XmhK6RJtfdeWgJpDaQDfSsagQNCucMB"
        "drV5db4buaNtbYDMMSAPXrykCxbusF3N+K+khdjvcBFIDyUI9GgeBOVrpA9eNDixC8iE7M/zwcFvpO2hIRAAAAAcAAAZ9UGaiEnh"
        "ClJlMFLfWSClh9hpwTL38LH7nDOsH9EQpIufuwT58KhxbSphozfLcS76KI6jWFsoVAAAAwCONwBTSFQm+joSplFcVP1qHSuhdUzD"
        "YWKbnl9shkESeYdjo+wkZXXMswYzpeFh0SS46q5AQ/ULlU+ZnVFIIj1JOOXoTkcKVODh/YQlDia0EBA685MfkmPmXNUbdVTl/rYx"
        "hegJFZwH1mpdGguYgmXdpzW4yMD3Bhs/GcIshnk889RDlp1yCFM88IA8fws6/GsCUbKGqTwkoK6sfdpKIiPbpYTqMRnHLUkp7lWq"
        "vmGCSg7hPslm0a8vNABhzOEL6CcKnSrEvSyV9rQlpT87lUjFo98Yc40rThLU5Ui5TWiDUoc5xXKFMoEvn4S23HHNkhKAkAweXIT3"
        "sPVY9cwZJQyYH23o7Xp2mKJF+nurTGX9wupRMDuYKJ2qyOyGNPBRBbZwIkhGlMwakAeYKGNJ9Wh61ZriyHKubhXfbT2lXSIrkUfH"
        "8Vgr3GpgIU/NJ2sH+wPNkzJkMKBzb2qP17oc0nZh3KB1BCEomr3xvy8PBjRdoV0hCcibwNOytrXNw/WDHfLmB6pO4YVjcfLtd07p"
        "Vyyvh7EPV0EE80iqW1nksBDvikab8AzcnG/gf2Wd9iox3kwkDM5NuNvTsk3q5rzVrXifh2DEo7B16F1Si7Xzq7tRdtYkk1KLh5er"
        "zHQbahH24LykmS1wuXb8dJcdezhS95Ulu3rAS1ImO/f8KZ7QrYwFctg8svTOR0KKb3cO+v03ItzvOx5talNEAndRHql5Q5QH1jPR"
        "VxTT+qqA2fUg2QFi+EbRJPXhYmDU01N0NDRmNX5BlhQi/jpb+o6Xorxrnd3hVfoZn4uwPdD2A2O8uminHghPS1Fdmsxx/NzbC5oM"
        "0I1TaNe1IhiJTJdO/WghltewkzjjvjWZ9BTpidrwuiun7bAFAHCKFwKSFF78nV70kfp1WkQX2ZvzppsKf6vAWjOYsm3b7dMRRlPH"
        "VFC6fqlQc0uZALt5svdUOtNIGa30OgZl8gJvvnzkyxyVU6VAkBtR5LfwFT4g44nJBhZxXhv4gUvlfmNvcM4lEpt5dRHvu9GtCAn5"
        "XAjVYv4Lhj12cQ5/WDcNr+4zB6paXTuvJFrPnC/8HgEUDlRUFWah5+P0HTclvJ0D5rqPFFrKOmJ3GEsLLm5wwiUMiiMYCCQPmP+d"
        "X7pGKtgCcWTx1MUrtaIUurdIHGx+XickLQf3LwCjF6DCmqEEbdP96bMrysNZoDXkurQuPxhr/ydBLkk5OXgJhK7lu6/oUQQ3DkRa"
        "4QZvnilxRIndouC/hBlRC4uzSHaifT3yhdSui085iqlWTpkzr1BKg+YEzAtDGc8f9+KnIDIbmfjy4hhn8DfzjK6gskKy1AG/z0S+"
        "u1yXf7v/IEKadFLvDNrLdK88rCJkwIsJgASM/bOib7Qb4JVpBxdvWhdWwGWVMpqjgKuI7/AWNd1lFSOfEAx2LZ+QMywXkzI+2tsj"
        "u7rUX4MEJHMwoPNr09pFR6iot9QE3Ysvwd6+qav45nHL6tbf9sO12H+BVk7ONJDl/h3ZPSf0/sUKL9O7OunaL4hV5uJ26sStJoKh"
        "U3cGbJzlRRV3UKL3mvkazZbDvhInZVqFkWt4rsKI8VIdo9uytaZQVISnFQPgN0d7CYq6kgpr0SOZbQRcRa9cCS/1Fvezx1rFBVag"
        "jj94YMyoBOqeQrJDBZ/9Ynx8I4cAg9TSNfaN/qlXV/CV26X2fws8Q7RTUtRi3FyPBUkt1OtdLDUXrTuqT3wxvTdGrcg9TF9EAW5d"
        "KkDjydSTHXMxZe0UjqpsPzH7RnVaiMbr+XL9BywAHxH4eAAzMEx02Rb+nSPidJkV8FDUu8WlBDBRpMYw4z4VaPiu7BH71lATwFgs"
        "rZnr1OcFsKmf345rm6oKtPS/H8memWhq6Wbnb2AVq2DCYxMmEvLC4WzuMrC+cduJPywyStDF2F8G0Xtbf9rYmSDe8tkOIX2rPiBU"
        "ldye5UKJzG1qylcDCAqnK30zRlhpjXqB32VvVY/U7aX8LEs4qh1dPKXbnVgJPTjZkjr7YRfBAJ/nx5kAmqDnTlz1sKw9UnZiHh8J"
        "ptv8E1PRlx52SgnfLGNiMEeMJTOixUARVn3s/U0axq8f28X2YynZABdVCbRMRBDBaHvtpUBoNy6922LSufgVGtH1gFq6l5zoqdja"
        "liOd9DwhZcoo9/PyiX4OmXxhyq35np6nl8/aacvPqH7UupIxU73mWcuLyrXKWY5O27RBkUR2IQgDSOc2LRTQ2NHA0zeepj1YmWbg"
        "kPM+YRQa4Zbzf3ZkWmb3JoHOs2y0YrhGbsB6slklGJ3WTM7wLmtMUWTsCg8MzzL4WHRLnj2jp7Hb+byHwXGPCIFuBDDDXLENdtdP"
        "pd+lOOcn9a86EQRXbCMKTmc3UjJU6ndxmWZjsfeDrWQqjNzAdMkJmlcd2b2n+EuA9yfcvFqa2xCUbHxHBeQmjK+wpGzHeyf5VzC7"
        "s+uiy1qaIcUnlrEiVqGVRwHodju6Q1u5iVnqm6Auwwa9xll4wWheaOVz98HSqJinBn/+C7yWnumPFDVFbzD1+hBmPCrAxL5iljJb"
        "ahw6GtLBvsRrDLG+JxXNtRPwqYocmSY1trKLnzTgyzSaE0RdQPfzo5nE5ZMUF533Enfc7AX6xzCz6r1xjsrY/y0unabY7qEodsbK"
        "LqUnMZEvspLZZSxSGkZtVDUsfy1POdEYM6rFYTj41suHCYTaqvB1ruumyRw60YltlJ4mXeVcRH5mAba2HQDBQpKYhmPWWaaJ6YA8"
        "ntSK8nT4QY91ZPhMWz/+2spuozvpr77vpxEcam4Z6BbZLp+MWvy+RQ4MR5Skbqa7plr+Omzks+n/KMmHilBy861IjPC8LkZyvykY"
        "mQNI/LSCfbip7mQEBSOUXDc7CCXPiYuLzTxMKtOyjoU5sTHhR9Q6aydbpiZPVPAvV5Hzs5o6d7KtvxlT/6VijSw2bDjX5o/yTvjN"
        "Iy3D7cJjYfMg8ALXY6L/uNRaxqs+wS0z+kjDUhAqHiALMdgKyP25hsrUFJ4RVBVmK70oxQDXg8QLDjvDOPazop+gbF3tmcro4coK"
        "YqrkOxeEtq0dojGcp7zOrKWr5mFNPUlRmn4XL2RChkvApvOHmvR3aTE48EfrTRx5XE9VinkwzCUXuwUiqO6nKL0/Nx5syPUVsARY"
        "C8feTjv/UXEMgjIlPnIw1bMkPBHFzYwrd3MdwRSND5wzLe2tsf0VUKBUbhZ9wH5cT/EuJu/UE1zMB6OHqkanRH/KYEuUbpRVDpnh"
        "kBC8dGdyKLaaIVaj+8ke47tSPS2YcL1uLxFLsxO19KU6dAxsW5M5T5etdMeufN9tU9bXKL7vQtwqMjtpoSKy5jJABqPqQ7Yefkbm"
        "CMnOBuaKGPx6TOPfnv+34MShQr/X5++G9whGoNb84QcWbntF2dTtjeRXJDy0r7d6O/4Db3JzxaPCjQkSLe3dc4uTj//VrUK6A4Iy"
        "+yU1vpaHjlbUmdv1W5ewvmv+1YzDGZ9m5U34z18MZL6M0SxLYkSW+uiiKREZ8BMwnfriMyEEjshW1tl6MyxcDQVBA1SE6tgqNDs0"
        "4tF9mFNGb+yBWmPN1BUcMbtoqb4C+XlzetvPKylXLxTujuaIMpVEFCsQyReakQ2FS4rGjjSuaCSnQ9WBL5h+Zp9m4/Pmh2n5W7i9"
        "3IFEevNZdwSI0OK+kfAp1788RiJ/BJPFS77cvcwuSnz6Y5tQMOGe3tihnXDwR+TtH8pNH9FgSIz0lr9RptVZBvuJ+SQISMwhB7+K"
        "Q0Ein4EKQg+XC9CKSnbdKvVmscN08lEeAD1xHecKou2CxBMa5sRMCI0vWwfEdUQIRDy4f6rD2aOpesog7Cu8g9BT2vBiK6TR4ThG"
        "vdsh/8qTdHxMOBeC/MZRLwrnREdQh1Pwor/oJDZ4UfUe+NQIn5pe+Mjp/XVR8ACAioaXacpk5nAGEe2OWtv/Qy1hTUqtRj5rODhZ"
        "e2T6TeDlDL4F3ndvncKvYBcEBir2YNOimht1BUjpIP4N1ZPO9eGr7JbvoopFR4sboQczrAH4G6LZdQr4QZ+r7qdyuTqh25B/KAXp"
        "55Jilaui/bArlAFUI5FlGJyulDGnQDTXdx+3ccSgrHTGqCZ6PkUw8pUdJ8ChZUOyjgWOPEDU4evBOo9REO2DlwG2FeBwsbiDdl9B"
        "Og+NJGmRxcAhMhxNJsGZDBBaqFevTteD4Lbsax7A4/Ou0/A9OkDPPQck6dn2jh7ITT5nW1kJAQY+fLy8kY3zAcXSwA0Y5ZFjh4aF"
        "k5BXzX7teGCrjNSFlFBjL6N3npkA5Rny8mwLBnnwT0tfUmXZ8+5KsTMN/zpMCDqX6tuHvLM6knoVqI5VofZwv9WgsA4xYtuYiEoZ"
        "IKwmHKSQHneXr8RhlCAks/1cuz9LfaBsov/vNt8KKcUIEv0E+QpHjwvQISJzgME6jcWp3GAyMAo4ViX4bwn3U6Ny9um4hA61TBr1"
        "KNdZjbzbSBmMyVEaj0WXFMyUTaxZRG5DkWw1Op4gowd9EjP5B2aHi5QdUBky2vcmEVQrU6vI7ihVzExnQ5YdHKHWJi1h5CBclVyW"
        "eftYeA1im9fqtAEQe1fXiXYnX6d/qZjExIvtM9y8kMBPm4J8xzOGQtZIiJs2Wrf4kkRWReBsB0btVrb7MEYfMsSevhAdc8kGGxW/"
        "wIJ1O81aKnO+GVx0HgtKf4f3HqiUlUFdJ6iSK3lDAJQ/y36kKEkgIIRs0shgaWITbGIOAUZXcTyZrKw4UoILF/rC0XMbif0Ym67D"
        "fJrxz69Zvymr8qVb0cBMF/4z1TkVEkY2AnJ9qEvJtpHBiuf1+VvnLouwvgVPqfB1mFPRKGcKCvmLmB+HYSD8Oq58wHlfoO3U3BM+"
        "LoLrIwTt2CHYhPFubvlQGnL4EeH9LRmHl+yqU+UMbId17WIiA36bMScqXXEQbMG1HraKhzyUr4AMNb0pmkyuw0AlHModnfiv6Rty"
        "eBm9ZtIPQB6K9ZNniIdo+b5yMiOqH0BlwhWrdoeky9qisxO/VaY67Rc1erbERwldQOVIS/kuO9NW46ola1r1eBI6ndg4gpD7rRS3"
        "qvqlvidE/KjVZoV0O9H5qJeDAHc4OFD9WbyOdfeZpQ32hh7vK3cT8hHzSbpddPqClNBxOtnUfZrJcLtjcBy3BdvdnGtOzGVuSSj6"
        "3hf9lpMWrzGHbGCl0tFuBUwyHi9hsjqnoeCwiJW7pFRCKE5xjOkjHztefrmdeOEQxebwTBnoE+CCMx0l5EFgrQsMxEL9hjEZA5iJ"
        "yrPmai9gP9hbA/LCml7tAZxQOkJEIc0+GRsRuX6iJ5xSudhzjX72FO3et+Feo+C/BLb+AKL3O9EA+TOJUeG2OrJ6NMUV2GOXjov2"
        "NVF5PArMx8oQaOTzV3lzRAuI0C/1zN6o+MvUK8aYy49tkmNEEN0bPqzw4cc/90d2D0RfeBnWyDwzBpqIIMiQpS/0LFr8r82OC278"
        "AUvKGkjPB4XO++LwoE/xcB9oWJ5HLhEb2KcLJNH4xmqsTgHQ1lcE0mK1ALe051znm1vmscghSS+P+9ITIxX97sStkQeRIrSBd2Sf"
        "XVM1KUshLYBUE5b183aHEIRE4ax9Z3iOoZVMpK2CuOa6tzr/EF6crCscAqmckE28GHEz+kXOsSMBwskJK11C0FEeKH+GBIFB7Hex"
        "5K5y3iJj3sfyvkhayocdoSQqcN/2c7Fc98Dv6XOE2M5kgxbCj3Qy/dxxy7p3N3fizj8KDVnQzLwkV4Vg6q33T6IxLstdjKrLjwZK"
        "3NgW+XbY5GN2TCkPZN4Tfg9POjyRK8XAE65eORe+2xPp6+3SjpM6hyYZvrYRBilJgLrgE94S7qyEhg23iOaO0rL+HUoA75reY/i2"
        "pnx0ksMGLn5IpVKr+F9ueeJlolvoDo7Yb/wWqWcid+Y0dPaSPeq8l6OTDd70eYksWaSyn7YgjNt6x9Zli/RpaCsh2ID+PX0y27So"
        "E1JF4abpvGbNb0hZTSfNsoEDoiZRRjM+LrUjdh0dCK6r9mItlDRs2yzImSeRayt6r68SDRSfTGkhS7/CQ6pz12SZClAughfCMXQK"
        "E+Seedfqc+db+Vh5hlT8njZzGqbEbml3/4TSCLfAhpbs6cK62rXg1IhlpSWBe+IzubmagVXvagehEztHWW85Eur3sv7Ao0TnCGS5"
        "qzhFwU9653QAABNPM1sjP4mjBJMLiXvyA//RMn5cOL0hNhiAvWkwHqxsOulHo/dqAdMRMG8FKlhJB5vDh+Dvl6xRvlOC1G5JPcO2"
        "kxfQoDHpY7SIfLJHBnayYk6vIHQFpAgOm+MJPlKhg+F33CFxfETBf1zTRHSHTa23enP4zI9g0je9EJwzZpMpd4MpO80WvB0l4Z1h"
        "U8fRhlTCrpxKCA1/FEUuV6RFRAhbjy7kt/hzNw+1p8jBDhi08FBdXiY3Bz2p7aUw05dWFKsdJc4grxsVuX3yhg7p0ZN7EigmMDTx"
        "AVoz3b2r1d0cC1G9aAQ8f1uxTzM07XLnDCf+TT2a7pR3T3as/toR+u4l2Q35OPv8qJl5fKc/1bbnK4b3jTb1Gw/UxVrS1iDh0rjf"
        "mt4KFSpbvOL9z2DvYJ3NXLv3jItyGTbhgtVnOwEmrZEJOuoOWQF2aYlxo54OYuvv41Y8I5YkcMBNuk5gNUzvPHv/FA/CR2aqaQpB"
        "9VlhrXaR+dYK04aNu7MTaKLc/CeZ9lMA/gsuPiNwAjhZyUz1FvLJPzJ5gufUUhGVbts3TGKMWjE5gThsmebqz2cCsQ08pigUuvIJ"
        "THopcUtKgKFP1LmA5RvpMM9rnsjRpLLyU8UQAh6lBmnxo7oEq2HOYz+qHrzDw+2Ihb2IXCL0Y1J7i4Oo0uAgojWZLTAH51nGyoH2"
        "SpLA1uVLDKbVtUmgVADszfoZZwOeCwjmyAk5yo1hBkYMsqH4RANZB+QOYirrJrAbclnwzQ8+v+PI98S4mV/7ZEYJFKqpP54I6CMs"
        "irxqGFmtrJBESAR+nnvaO6WzEuT+LcwiUUzdIhUoC6oG2PGkgQELP8RcdyDFM6wCW0/QslCvKItptWsBSZRXWNNaBYsWtVaKhVT2"
        "M1FWAAeurWvXiFTgNsXLdXz5wijRReFiNdybZxW8tK9jVlhv7htDbBB8GOMusg4wzKXWibMlXwwpCvR1QrG2rFekgA2R6+pNPiWd"
        "y+p9zeO71IOmLWFxB9+otKve7lFAKBLw5mbohK0uc5BImr3z/V+nBh5/fvrcLdNEFtLWtDvNtTu3u6RfimSybxgAnD83hNreqEK0"
        "/sMy+5PQfXGcsuHwEq2iO6fX4OxEBs5VVwK4087qyg1aImkRZcLK/ozb5gDcNhRDodEGbR5VOrOZjBK41TEiGAgpD8C/9daEaa/Y"
        "kflD8OIxoIgFIeHoDDk98FEgRvqM3KkEmFBVC/CmJ+vvsDq6aUpUbP0XVU6NCG45KzofFk81Zbch3HEyJTsjcALBtscfDIe2PQ8N"
        "87C8q1qCf+aU6FAj/mNB8iy/ZBLC52dgs2Nx9zR9D9y5TTHFrhQRh6IXx6niHf8Y08T75oqNlQ79op+FgokrdDbLHXHkY3pOKdLU"
        "od/1celDTbj+U3JXh7nLM3XgY6udNnOte1bUaBrLYl25tqvtMPVfOAvx9GQdT6xAZZov42swEdxZG7lBPxEqvCEMXcifrytlfqVf"
        "r6gV5++B5Ry9OEQC/C4XlrgjfDqliJUezaGO/8FVOTqJxEK4gw6rxSfdEfmcaYvYnPTium7x5jEzboZpeDTMZG1Z7H2u7XA+HZVK"
        "Adt1erIvQjoIkbvLx1a4l7py4syGSaQS+qfIwidVdVlWQzfmHxsRxRoTUUnwxTAq5JVmN+8J4E1Yi9oq3OykUKvck6KT21N7h2J8"
        "wKEvoOB/g/Ki//K6Jo2yI6iX+q/j+ux8ZnEHufrUPnbQBSMtGfODw2Udvx3AY79JiLoSyGHCjMRfhe+pd3+VuHKyxnB96lS3426D"
        "QherReIQMa3NCqyvc4N8TDd33LOLJBPcDy963oURQIldTWyasHkVwpyE9V+EYrpwbrZ9BLcBU8s7zTqh/MprUGYwAvladEjZdpnR"
        "SR2FnIjOa9AhVRb+cZTaMmzlY8Q3qtWHUISceutLCGQnwzHMTBcQzuWPUdOnubFPZYN9iZNiuHpWlOdcUG3TOw652KXD/kPxStrg"
        "AA9HolM78yjbkY0MnNdP7n1SrZ+rDHp4AQj/6JDVpU01rQE0TY6HlnceAln9c43WjNfHq/Zq+NXdgIgXe8GX5yLZj9JLuvvnlaKX"
        "oevCQIbwvkKJgAiN1+JCVm51nR1pYlfTsl3iZgiINqyqzfk4kqNPsQmJIwH7M+UVFcQWrjDeGVv/y42lC7xTs+9Q/7T6dOpZUyKs"
        "6zM+mujuSvQ7mhD9pnuX0fJC9BhV789YtsIDqR5znKfxrKIhGk6VIKzAiPmBDt92JUqLbBmyCseq7a2lQYcurou3De40AG+L5SuA"
        "h7rq4XfdCo+3M5Yn3zPgxQTDlGcdMKbsBY0WHyE9K6Mefegk2DV3aQrVWmTjU6WgVScSKbDcaVOKkIJQM31h2i/mpqsnKD4q0gCJ"
        "y/qIROfy/JVUt9WUYEJKY0IpimTs1b9Wgp2QHLqAgo+sxpXmEhTItw61z78mb6xd3yEBJPLjM9kr4UEClYZ0Xvw7piBbyphm7aKQ"
        "ICeVHVCWHB8oKDRSUuqX/iqljNjJrElKpvwHcpUfQo/tvvF0s7aObFJ1+6TWu81OW6W9YxdBOvnOrMNLk6peihqiIpWpsqPiWhAx"
        "6YTSYT7LjUS1vqHdNdX43ZWbFDTtsBCfxiSJmPkjjmEtL6Dovb614SEQAAAAHCEQAAAAHAAAAakBnqdqR38qHjo78wW7gAAAAwAA"
        "AwAAAwBcXR2304JGS6oAAobmAv+/Q1PFQOB0qxFCAgDrNovjSXPqaTUTrxnOOulsjdX2RW2JN7S9xFHSAyMjYpnJnX9oASbH2RN5"
        "xxESSqOFjufrkU/t5GU0b0qgHcGHwfOR4ChY7TWfSCahA1ZdwORC7YAa4eknuLprp8rW2+j6j5PMGob3N2guouARnvshcne0/FJ4"
        "aWFAtmcCMOOgisnhj3hlpKW3FzF3J3G5ZT5DzIwOKXuguftp6W1hEsLpClsxbtFOAoKg4Wqdqt7moBLGG2/Sj+wVA+iV4Wb9JkWb"
        "KB+656epCiqjXN67eXP2ak+2sasDWIkghtUX8obr2UilDgzFchBGW/FF6QxT2Ym5FYjukgDq4TKMZ3sHajqAIxjinExn0atgGArU"
        "NLk8IMlp0BCzKMzwwTIOt8xyTF5GVa08/GT7V0V10GYcn9xMiEPqsl6sDTFhgbIDyXIPWDH26jr8p2lAMz/VSrRV5Z/TIBWQAIEm"
        "Wyt/vIp0cbu2RVnsdD9QwEtvo+5u8jChOZnlD6+70CEQAAAAHCEQAAAAHAAAB+9BmqpJ4Q6JlMFE31kjOgQ7X+Ns1g9nSllcjmKn"
        "/RLjGqgx9LFaURkroc0OQAAAAwAEkFbDrM/9y/TY3ytY6pSoOy1ozhUssKwt+sCoB8LTHhybUNM66Qh6C5HGdpD/bT0W0ulRbfqR"
        "FqRbA7fvcDDm9rD3l8xp+hmL3kPKncXph8HNMzLk5gh6xndXFIwh42bjLif4NHyxEi/4EHuuSU/1L0/S9B0M/iZC/tREICXqPK/n"
        "KM4hcQZ6bdxAGKbPfswuubjmroSjVB4heB/aboU3R/7Kpr8TbHB0O+uA/2te4Z5vh3DwgajVXlontuo+tw6kZ50EzyuNwIIvrbZK"
        "HoaJYw4rBCoacf3P8xpu4UKoOSPuD6tICgMKK0rmJgZdB38apTa7KJ/wxmwV+3T7FvzPxCBTqRv4dxYVLnOblOXiMjAGo0NABPh0"
        "fSFwIMYRI61QmUfNWV2RdjB6xbIyMPd78ZE9dgponQORBwa7i7TpkufBSdnAL55CRBJFtyB8YM8o2k3LqThHG9KpC15/oGTOQHVv"
        "UnHsmdNQ37tQ4hmlaMy1TB1USccgWyRQz/ElEVriuJK7MG+qGeOOaUrgBosJ92KuWZTSmC2Il2Obpk/n7AnqNobw/fymXIEEQ9+p"
        "DTQhuEVVAHHoY2MdYFYFAQnJLQkm7g07mqlxJSfBg9B9y8et6l1yDBI0Xp5DpbhWTwQKneC0oOhN/4P0ftemmvrxIQQWRt9Cot8d"
        "O0oVcRNV9zNh6yO80B41AqNBxgiHANJU/8UcHRzfciI+NMeqrh7BW8nk6TBc+EmbRuGAGrYb8wTx0aik9a8rlT90voAfuP1tGw2C"
        "xZJTkjdjB7St7u4o5bqmg7i8kCWUEVu5jDfqzaXJxFx6JyXsynpmVhc1DZsAxv79JGDkmVyvTZ1m5B9DejhdIvqLB3dSbmWwzZ0x"
        "0YBT6P5d4noHXaebtg+7M8/ieDFpwki470KX8g5ymsN05PLIl3yxyfoqSvhNbxKeM7Z8QKjmcDV50SLGZZQ1Cm+KnOUMheNSrUs5"
        "y1Wb2dzItQ/oB7jRiGZvfAldsK6uxWpcYF9Bp6iVJU3G4CoSpltVO2FMHyhmLygqhkHyPHfkKePPYwiBOc2jW0L00wo+Zv6Aa4eL"
        "C4QKEzP6SChH8tEx4COcDGlmfAHur83BxvCquhl+XD76q4JuEsNZHSWY6m0Ek5p3yXkVs0qpKyw+aGYroYV4UfHDQuh+T/VTXGXI"
        "Z7Aw4IH+OuWKR9oS7IEyzcdqvBm8FCfSVmVtxOQSrn77XzKAymyqZ7DqfBxw8SUHbMBvfJiVGTWK8KFKBfdLjFQXelpUDHHOTjub"
        "lQiVzbkzxC75eEwWQZE3cwTm+oALapscAffJ68g7ziceL1GBY6dPF59O4QRsWjMw4mGJRfZWxr7zXu5BBfzgiQ2jPWcrXdnRTz+G"
        "oSLopSMuQNolE6Fp7hUIY9txRbhWuOYhh0ZxgtVMEnTN5+XJJJJWs/QkdzCfmaH0JRusP8ZPGoYkD2tHAPtzKjv8fL+kLAxAY9yg"
        "eHQkN2H7SFBtyVgP1nJf7pjOMPup9YQxbzQvMcZaFJJU0V+3+9Ia0AyiP3/QuKb6LaEzuYLIi7le1Pim1U0gYOsHoZr5c1mh4hxT"
        "Pkp9JbZEraURds1JwNvyOaYyMRia+w1AwtFEQracWt7CnsDc8FogHs2kbbae8HRIDQLhjs9m3Qi2viRVCbl4LhHUYy72mY8tRHDw"
        "yq8pBLbKRDq7CckYXps1iBvMvcRp07jzVik9RB7YrYnkm2Jbn4W2Sco4sUULpHtgG8KtuvE7DlAGC0qrTDFjvVJN04eu79+d+dTl"
        "fH5YWY91Bvrz2jEv2avMym7rkXDlSvF/SSJR10FERTTxreC3jarWVqzhF836ks4cZPk+fmatbuWUYq0kqnIy/4QEJ1hBVfe7hO9e"
        "1CFSkvbgrb7nL/VSwUs74y+mfGJSwIw/I14NXyLXNoEFlWPRSVMfigLuD6Q6vhumMQLLHjbr0jglo5jqoKoLP9xXdg2DuxMsPO/n"
        "2PPxPVaXG4cyVXRFNZjV9Bl4crooWVPQ44ch8y7+Hi8bmlEHB9OBYO+UGN9ahs+K7ggWEBunGp2RqG8nforygIWpF8lbtOtFNGHV"
        "4IdNuZ9BeyRlZe365coO9bZOZZn9ZYrHPYa6HvDCZDSZCV7XP72yh5FdMVEvzdc+CTjoGH3km0MtBY1xEqkJMFT8E0sHQMB+vAD0"
        "HJ0IOMXOMlAhnBOLnrDxTnqUoG9A7oACPSwrJ0pLgcpHj8KcphNHom73tTfbp8bkvaD1IngpBhntJHy0PXGB0Eaal7raRQDxAaZe"
        "5oknwf3yrpVQvIQGWVGl63G5dV2/bJKVPrQy8E+6uRxuhV5J8guakRoc7S+mjaSC+mBb53JyP4qLLEvawbUqV9bCWCloGuiwg9Q9"
        "595rFNAfAVn0eoZiSNQDisopwu3OwBzRFOVaMQX01a32yKirFlN5YaNnklMH91pqMUelPfgK9/1Sco3TebYe0hd8+AInPWfAKllK"
        "f3KwZKFa+zN4vUfOhsNcLFIDY+bvobjH6nW7wstjBoHReGMYawSyeMMEvGC2jBmHqj2uv7QqDzxkHFrmc5sEbnVT25VudQcqAkJY"
        "blaizJzW/KYsrTe55AQTHhSpE+wv/V9AQck2qIj1xuxbqw1TuY3AAAADAAADAA9H7Rzq0TQhEAAAABwhEAAAABwAAAGuAZ7JakIf"
        "LlC7UaJp9gAAAwAAAwAAAwAG/cMHB7xLheMAAoMDczpa+pb4z3wpuQvZ87EoWTDVtGjU4SIXTln+iXUlRt7tAyXgcisFrlzmMVpo"
        "ojHFg3dqVDtkQpjz7OL4ADSnvakm2xExih3DfRLlU5jV/vqB6/JnmwWDcd1ZijWueFh3+dtyIZCglldGJIt6Ja/MFGQbVctTeQ8o"
        "r0N6y+yUyNk7SGTRfFO7XwnGGggciJD99Tp32CUlT+LQyhWDjWZZklTdUreqgfMFr80cVQFqe7cq+fKTTGPZ8WdW0s0bKzGmNf3h"
        "7SThrUnvTjoAG4DOTHu/BGq1LvpzGE4b0RfZ/vnd7i8dx6dW3TbiuROGrD4KmfKN2BozxoXhyccW93PLVe0FCTEwn+/q9O+MoSFJ"
        "Ua/6JG/ZzBegRmkcxDU8e75vw1YlmV47wyTOAAADAbh9z1RnCcDObhZMogSF1C1gmbv2ficoR5x9qplUO+Mrg8CqEoRRBXZFiCmp"
        "OqISpHrOSh4ae5S6L4FLmmpIBrbk1Cx3ZxOdNhl/q8rNwdlAKMiXagGxEURdk4KhJyEQAAAAHCEQAAAAHAAABsVBmsxJ4Q8mUwU/"
        "/0oDJnjvyUwQJyZEMCUTZl84haGAUuvz6A59EGfNSspGW7gud9IMgAAAwOFKldq1uSw0JbtYu20h+1qmZ3T0X2Yjzu/9jzYz8a+y"
        "ttwxmsJcerDPIsQ23QpNN7xKHYjzzczDFnlvOVFrdS85mTygttRIKzQ1SL1TJfowMxI5EJQ1RXFYdZvX+gsidAKOcwfIqRT/AOJ7"
        "OL115vji4P616cey8CG5CbJhkTUH+AxJk6cgPXVXgJPs9gaE0vditOdVATMAGzilYboDlKnTI3UvZF12S8YWXCKQo3K3j1uF9Seq"
        "RRbTT/jOSJoOAaNCrjJLV1Hc3RPcc2aVHOfSaR58tPTTELxylAI5Ap9tp5ZDk/Wyr6NnXWZTSXWzLHkcF5N/3Nbu+JPQhf7UOGNL"
        "RquvpYvKi0/wXI10UMWxaostt1zFskEJ3tr19wwRQTaXXx6PoMumqZiNLtusN1ZP+YyES5IIqLLzaT2ru7vNkmh42xXcq+QeM6l5"
        "qL4xR46HaTyTP/PrHmmhCk9CuuI55LZLWBEPPfxxIv5mBWmt6Ii4XA7vnp8stQfj/o5OLwrkUY1ANmA5z0bu207KYfHti6ico+hT"
        "TwvZU6EuRj/AjPnL2Cpn+5Gw3wMIBkVGPPcazkz26LKPDtunL8DnespU+RxA6rPh+ODgaQVky+VhTOR43D5LvcJ/y41bFCTLJqAq"
        "vLMrYN3yj1rsOzPbBrpg7GVKm9s51IUQojY7c3xosm71BQW2v6nAxpbbiHbRk3byn7NCWQ+kT0/XLmzj9QbKsPNHUFkpmH8RTMur"
        "zwKrmfzUhtascGuP+HBSJ8SJN9TXiKmasPgOpw6BCMkOoT9+7a4TPPa0l7/Dr2+Dt1FYF2j6P7UiBgctEnBeNKOeq965jaWctQGq"
        "1k/gYmPpDZMr+ACGq2TLdOmrcemygS+wMu1P6IccGRVUnG0IU+ETqagjlAUhWi+n3ewqj8QKYvyoi/XPtlC2a3OSfzYxIyg9zMaV"
        "5T1W64aTqrbLXKYS8xpBvFi66lwm9Q06/RsR0pI7/v/0mjYUs1tiojZtcPeswAVlCe30osdoTkceDR5YlF3XEMq9T9Ywh8Di2IBi"
        "C4oTmV56kNAg+UgdxvYC3zCnahjKOCsT9PJruReNGC4mlqqUFan7qcnXRz1pXJhHhZ2SfAM8CxWp8W+0RsPgxnKuG9xXJPUivea3"
        "8ICzJSWbtxQ/GP1nicmOhJjoRLF/StKqkqyKyZjYCWKEgZXpKj77NRY+jzBu8JufpuMv/Z5KGnp7syO4oRpmAIxxg93j7LlJlMyV"
        "jg7h+RboyXk5mNjQG8sOjl0UN2FNBtLL8MhXmK3O9OtWo8FCENQJspxlAJHaJyXfphHRh0Mix6hfSZw15gwazXLhhJP+glvdsU6d"
        "rsbIGOxxVSWpnVCFwoVz+lIyoW74Wrlg01T7ua1Pmao/W0VnKOgpatAoCWDjQ9n94200GKJJMmc1Q7rrcxd5hGEhy/eAn3kkf7DM"
        "DSnmleaiA2Y1jayZXMtX+FyUZzARpmp7xqNWUyY3nFhDwVXK8JHf4/DdYk0J2KnNn134CiYUSJgzdcRXq6nT3z58Lw1X9Qki2KN+"
        "yHtJ5fk3CSp4QJar4BkKAgB7Xq9aAlGc8zp2+ZpTpifgoqaZZYZEFJ1f7+RFbNSk0SAfqAwL05rsEEpEQYCJ8ByizbQ1EAABWiLj"
        "1zVzwhznJ7DZHw4pgv5gIfqY1aHR65GitzRvxvMDc9sG9TFPivkwoxYm7WBD0CL12Q2NlNq2OWA3hNPA5UzGs5YXQ9PS5/gqKRpT"
        "Up8IRDuCnhlYZU1KXdBXKOFZJQWa9ujr0WqEmW/utzoVf7iWnD2/CCK7gjz7UQU9ePVq5pZvMecg9MKaL5+kt9NMITO6F2hFOqsI"
        "UrkzOiO8bcTU94UegMT+NVXEftR5BqVYEDQwwnGzPF5CnvZgEjJXBJdxJEPxrN2iJc798B7qpUuq3p+xZ/JUcS5NVE0hsa+tGP0R"
        "STZa4sFvDl94EMOKzGeFREyGO2HO7vWhXlx4Mz1eYJrLux++twhPZDSOLcxzoFuVHnE2d+akkDA6D4TR1i5EfpNS72eU3KHl+7Rh"
        "upxKKJCDzP++kEBDGigbHGTJIejRDFD269gLKuxzJh9moyYhsvtCf519QAL3XeUScPhGAJBUuZAAlvZitGck4rVGqgzxqjjHD1JL"
        "eDuOWhczoydzRvTW5m8oE843EUUV6nBdqQmQlCPdSRLGuL1Ncqkx+XNVlRUP7qp312RkDAqsonyZVA/ApwGLHdzFiAU4O/7L8CEQ"
        "AAAAHAAAAXwBnutqQh8t7X5nAisIAAADAAADAAADAC+pe5wKK2FgDNvIWNOkvzhqVbFaYHHRbonad0f/bOId+ah1rQa7bFOqMWtv"
        "3uonZVUL+CUZ86CIk1sGpOJjvR1VfxmybOatT2Ml9TMMPbdBt6O0VMRKRJDzm9HDz1KbYYjiNnnij4iGID7zEtgTMoqUVmXfvH7C"
        "825jfiINIQ8XWfcl5/MRplITwHwHvSwYm/Dz38FWCAMRx2jYKIYR0VUL+Z3tEjQsrZRWEOvYAZNnLpT2U8fpQ5H9+eSkbQ1/rc0U"
        "wrE30PdUSHleDOVT427nJLhtVg0N2Eet7B7LGgGZyUd4z3cCK7w6RkxXlb4mBQkRmWLNp+0pIfVkAqEluspIni5azKMGgB2QCUeL"
        "klBCdBN3ACiNpjsAHvhgTPVwzsHxHUPqdT30hPQtsHSdeB//9GUEnSjyqm7yamYxoGUyuq0SAUjyjL3N0AJugYl+AazZ2ARHARQz"
        "Dgat1AORfgkClCGdriEQAAAAHCEQAAAAHAAADxBBmu5J4Q8mUwU//0oA9OzUVzRcfhiBWDVTiIPoy96rXUHPAqb+XvX9tnW/TGAA"
        "AAMAy53jphz/SZeswC7hfO4z2/v9Voq9qeUPPRmxrKv/saqGPhMGzCe5BGKkm0K7VD8SkVlMcI8s8LeO7WQBNa+x14mrkmTifmff"
        "rxi8pZC6enO8JziX7papUVuVfyPctDdCOPVfgL3T1NTWyi0v8uJ/gWT76mVnm292Bcxwqa14Gr1/ffRVyZgOW8RqaI7JriUdD23y"
        "F03b5j6+aKkTvz1x02sJigQX9BmTD0yy7lBI/9U9J2dk0pOZZS60kMeaXs+lvxDo9UaZ3SEJcEs2lP5cb93aCekF+x/R5Nm0Dj+F"
        "DksH+6RZuJST9SRBEfQmZMeNvJ7rW3wxG+7Ql5/tj27fV90oJpoGLCFGU8QMGY4+9WvgDi9hfq4wQ4EbOYuJlnSgAINtP9k9rGlK"
        "nAhhEOV6agW1JOrm3wyWbhmJvUKcjunVkHYcMar8TnLNqmgG5TFZBXPSWj5ZUu0zlJV0ICaTbmxM4Q8hIzyBcrvoWpeg1u0dvqta"
        "LsfJhfD8ntKIPMrnSEbKV4sR2TqifhY2d76HG6e0dMiNsfHIF3Wexh5Wdz0fESZqgCFlSHveb79fYpHJRgjPw7Pa7teASxU9bMg9"
        "TLiQWIrBr+c4C9Q4opfKagA/xtV57tuFKYY922VcvD2mN2KPsX1Zaxb0gKXnCdgcX54LBrSaexEmdAOYmUMZr3Mjc8GAjdwwQ3aq"
        "ldBYd3XmN9N6QBSaWBGhTE1XxVqHI0OpLmiIrgqLNp1F+oWVO+l/AlyUW82x5+uVzORaj+rTy+6dS5xLLS2MiyfKKp50UeqMXhjG"
        "7oktvzMHHMCL16v8g0CJDvnsOgAnX9KXeLphfLwVExxeOnn5066jJfbQ7LZGjB9Z5FcQZulX20fKhlcR4n5snFQKuh4H1NIvKipO"
        "mCtA+vNRjO1dfsT7ouulxOU6Zt/U62Qs/KmD8ZyW6XWAWSvZbWj32oOOgCT/bExDP+OjHzCQOpExoxRTbBEFNhLLhO/LjySLShvQ"
        "NoR4CFqzFmbQneX/+CYJx1l/rDAtGC8bZxj96QVaNPnDMMKxn0tHQ6kmqEMko7SuPDJhsCeduuOKVAgSou9bAR/O18eCy7BUKNlz"
        "YEFHb45LBIdGYUV775SIujCrtuxNkRRSxUMJ34N0Y4CmqDNxfrBIitSasrsAZuonjJNk5aCkSxdjK441m8leRWTk452R8D8yxojr"
        "bh1R03R7hmz/q3h4OqW/Tp7xvRFpeUA67vmK73Pw9Qf7H1r/lQuCW6w6/QOomESC60I+XXjmqoBA6O2P8azBhRIItEF5n1akKO8t"
        "mIMgrKJ3ueIzdNXXsCEotrDqIgsAhI00Oeg59aIA4q5NIjWPeu4fGXHLHwUgqhs+wjZyfdxywponMDua2bQBRYM/sIJXChd4XfYF"
        "E5olpdwwtwu+mgTjHeMHkw4w44Fkm37/mhYsP2hn7Rmmft3Q7lYT3koscQlxlAcVPR90GoyhA/dr7cLs2IL6Q+dxZ/cOcQ/IWyTV"
        "VYl7fL7h1+3AjzOWuiXu38LqDK4txOETLUw0iNmpHrmR7gmN4CvaWiHppdmAsVPZscUPN8oMhVRbD4Jyq0eTV8YzBTG57aZvhIq2"
        "AfrT5UwBZ3HPC/5jEISBIH3lUuoYOeC4wFNOfyerJ3nnigYp97pItoQsd/7Uj4xhuuDhWGRbfsab8G0Ux8R7uCneXHGVTluQB4S8"
        "4wy+GsyFebh2l/JCGJ8Yh+UxMkkTv8spPvlDiYVm7dVmbRNyQaJzZlfiuWGUC8TNOpCkJ7DE2zqkW35heK87WsJ048h03yJG0n4/"
        "PGEmykfiNOgjpt1lHo6vdh2izEwpZ22zk1C5MW7XnBjcM6aKFFqLMrOw0B099joaJGu/6xHUM72rM97U5qh5Gayg9P3irFT7GWX2"
        "3ypDOw/HDin24+Vck8BTapkEuqAY7PwPUvbNriq/rc020c0KUpheGaCBkivyD5fHmhOGzweZ+xH3s0l/vNmHFyDqigKOSHQ0tyMh"
        "uX7eWZJzpi/ljgN6YDSyrHtL3gBEQ/DUzqFRPs2TR1AbFHLM8OF8NpzmMoB3iP8Cs1Z5hLTNiI9hpLRtv6SIWH+z/q1EklNXArr5"
        "uXy8ERHFW9XdHUKqgwoejzYbLDpBcCcn5f9AKQSV3rKgNbBW9AoMjBF/KYOyOqs84GKjadKrmQMut8h+oN7nzihkPFhv1OPe3Mrq"
        "CPKTBfaDIX4U0ODmREmLn3kDqSGVIKRQta6Zu9rQmbWO2T4LXkB9xkhY5R0yjlLoVzPPbcjVRfsO8aI6GvsTo12bcucLeLvxEXIo"
        "IoYpj+R68Zm+AxN4kNz33qFQYDD+9LRpKxGgqwHlksFdtwhxy3rvd6ypfrbLgoFtDRU7hDteJFoD0dj7ukYPaLvQNTYPqgTGEK2f"
        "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"
        "cUu7rnWSjto/P/u1sIoIZEfCCkwfm+BtpGDipMOVKWE64SQgS2xT0j/xDLxyiZuAVF4WvP6lQlZLu4fmBogd2urOd1tHSd0wbO9K"
        "X1iNMwdPctwvOATY5vdewGnYWzg4HmY4Ec5lF0yxWWnhgO53y2xnl6p1mB7hOoG2gJbOD1G7MAprt2qzUDKYXNL+VYItTBRZBgPj"
        "6k222yMM/gn5d44zAJwhBwlWgG8q4ujr4FMKE/DbCsltThP/2O4/Dc8/d4PWJJibs63Ey1Yp+jVSyWQkegDmu2a4efHQ5OkOWXoo"
        "oHH6X/GE6V23RgfaQtmaD1tYnt74TrjgTRpDz2Siu7tJkKHq8g3E3ma2pxhOukgnkObcP6XzKjAO2G/PeHL/k7n6pflGiNg3/kuZ"
        "lubyA4jZpcqjBl0O79GKaiPiPdZa9BRjuAqhqR3By/u4sfYQq557pA9XlUkiQGKa+dq7m8uEq+zOu2cF7dbgwNZyvWdgx+10n7II"
        "HkFv+M8qH7vVNVoIbl2Rfr4ZiV3W7xh6x9UnK0+rbebSuzq+rrmUvoolDiwvWHwGW581PidpE661G1IlKIonMPyImBXW1YtWQ5eM"
        "txCsetUOg2huywlvfw0NZ3sxWiNrFRjnY7e7nkmp75r3sAE05JkTLBiNnNth0xHjISuTMWL4LIo4b9ZrclTptunMVlYWp5Y7cB8f"
        "cEKwy5p/abL5Om5thY6bjRaVgrfHN9Vhy251oGRDLPW6SqmIXdT0BLLLCVRZuY1WlRv/Sb9EAYRi1yEOqAxupISJTFF/HNOcH9QK"
        "aePm6NSXGli1Sxiysrs8wOXVortCYJD08dHH784jEXKFhmmOgnefAATS5Vz/xJIrGz96EPsZVod23fz2hJDElrnGI/Mx/nNdRA9g"
        "FPiA4OMd8sZ9BZvmBIYc533C3jBhtHN/14gT0xn3ZbOM7mgFaPxt0s2eunBLmS9ilvOg+//JbIjqkWFPrbSppXn1afgAQsbz0VcR"
        "j77QyrUb0GTlLeJiTL8c8E8kqs4D1xsB/OhY0errI5YfSOwQhpEUqkWmlkzdSOhF2S29c6QSPvVjZJjnqEhBTl6HOfeOOZ2ikajz"
        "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"
    ),
    "english.mp4": (
        "AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAB2fbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAFYiAAK/awAAQAAAQAA"
        "AAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAwAA"
        "DlB0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAK/awAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAA"
        "AAAAAAAAAAAAAABAAAAAAtAAAALQAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEACv2sAAAEAAABAAAAAA3IbWRpYQAAACBtZGhk"
        "AAAAAAAAAAAAAAAAAAAwAAABiABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAANc21p"
        "bmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAADTNzdGJsAAAAr3N0c2QA"
        "AAAAAAAAAQAAAJ9hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAtAC0ABIAAAASAAAAAAAAAABFUxhdmM2My4yNC4xMDAgbGli"
        "eDI2NAAAAAAAAAAAAAAAGP//AAAANWF2Y0MBZAAo/+EAGGdkACis2UC0FuhAAAADAEAAAAwDxgxlgAEABmjr4XLIsP34+AAAAAAU"
        "YnRydAAAAAAAAjMwAAAAAAAAABhzdHRzAAAAAAAAAAEAAADEAAACAAAAABRzdHNzAAAAAAAAAAEAAAABAAAF6GN0dHMAAAAAAAAA"
        "uwAAAAQAAAQAAAAAAQAABgAAAAABAAACAAAAAAQAAAQAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAA"
        "AAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEA"
        "AAAAAAAAAQAAAgAAAAABAAAGAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQA"
        "AAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAA"
        "AQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAA"
        "CgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAIAAAAAAIAAAIAAAAAAQAABAAAAAABAAAGAAAAAAEAAAIAAAAAAQAACgAA"
        "AAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAAB"
        "AAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAAC"
        "AAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAACAAAEAAAA"
        "AAEAAAYAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEA"
        "AAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoA"
        "AAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAA"
        "AQAAAAAAAAABAAACAAAAAAEAAAYAAAAAAQAAAgAAAAABAAAEAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAA"
        "CgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAA"
        "AAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAAB"
        "AAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACAAAAAACAAACAAAAAAEAAAYAAAAAAQAAAgAAAAABAAAK"
        "AAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAA"
        "AAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEA"
        "AAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoA"
        "AAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAGAAAAAAEAAAIAAAAA"
        "KHN0c2MAAAAAAAAAAgAAAAEAAAACAAAAAQAAAAIAAAABAAAAAQAAAyRzdHN6AAAAAAAAAAAAAADEAAAv8gAAAuEAAAIuAAACtwAA"
        "IjYAAAF5AAAFQAAABP4AAAN9AAAEdAAABlYAAAFkAAAA9wAAAMMAAAStAAAA2QAAAHkAAACGAAAEtQAAAOsAAACoAAAAfAAALw0A"
        "AAD3AAAAqAAAASsAAAVjAAAA/wAABakAAAGcAAAA6QAAAOAAAAULAAABMQAAAJsAAAC4AAAEfgAAAQwAAACzAAAAkgAABLkAAAFD"
        "AAAAkgAAALMAAAStAAABHwAAALQAAAC0AAAEjAAAAPgAAADAAAAAkQAABKMAAAEjAAAAqQAAAKoAABmgAAABAAAAATUAAAQoAAAE"
        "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"
        "AAAAAAAAAAEAAAAAAAAAAAACABAAAAAArEQAAAAAADZlc2RzAAAAAAOAgIAlAAIABICAgBdAFQAAAAAA+gAAAAg0BYCAgAUSEFbl"
        "AAaAgIABAgAAABRidHJ0AAAAAAAA+gAAAAg0AAAAGHN0dHMAAAAAAAAAAQAAAWAAAAQAAAAD3HN0c2MAAAAAAAAAUQAAAAEAAAAB"
        "AAAAAQAAAAIAAAACAAAAAQAAAAYAAAABAAAAAQAAAAcAAAACAAAAAQAAAAsAAAABAAAAAQAAAAwAAAACAAAAAQAAABAAAAABAAAA"
        "AQAAABEAAAACAAAAAQAAABUAAAABAAAAAQAAABYAAAACAAAAAQAAABoAAAABAAAAAQAAABsAAAACAAAAAQAAAB8AAAABAAAAAQAA"
        "ACAAAAACAAAAAQAAACQAAAABAAAAAQAAACUAAAACAAAAAQAAACgAAAABAAAAAQAAACkAAAACAAAAAQAAAC0AAAABAAAAAQAAAC4A"
        "AAACAAAAAQAAADIAAAABAAAAAQAAADMAAAACAAAAAQAAADcAAAABAAAAAQAAADgAAAACAAAAAQAAADwAAAABAAAAAQAAAD0AAAAC"
        "AAAAAQAAAEEAAAABAAAAAQAAAEIAAAACAAAAAQAAAEYAAAABAAAAAQAAAEcAAAACAAAAAQAAAEoAAAABAAAAAQAAAEsAAAACAAAA"
        "AQAAAE8AAAABAAAAAQAAAFAAAAACAAAAAQAAAFQAAAABAAAAAQAAAFUAAAACAAAAAQAAAFkAAAABAAAAAQAAAFoAAAACAAAAAQAA"
        "AF4AAAABAAAAAQAAAF8AAAACAAAAAQAAAGMAAAABAAAAAQAAAGQAAAACAAAAAQAAAGgAAAABAAAAAQAAAGkAAAACAAAAAQAAAG0A"
        "AAABAAAAAQAAAG4AAAACAAAAAQAAAHEAAAABAAAAAQAAAHIAAAACAAAAAQAAAHYAAAABAAAAAQAAAHcAAAACAAAAAQAAAHsAAAAB"
        "AAAAAQAAAHwAAAACAAAAAQAAAIAAAAABAAAAAQAAAIEAAAACAAAAAQAAAIUAAAABAAAAAQAAAIYAAAACAAAAAQAAAIoAAAABAAAA"
        "AQAAAIsAAAACAAAAAQAAAI8AAAABAAAAAQAAAJAAAAACAAAAAQAAAJMAAAABAAAAAQAAAJQAAAACAAAAAQAAAJgAAAABAAAAAQAA"
        "AJkAAAACAAAAAQAAAJ0AAAABAAAAAQAAAJ4AAAACAAAAAQAAAKIAAAABAAAAAQAAAKMAAAACAAAAAQAAAKcAAAABAAAAAQAAAKgA"
        "AAACAAAAAQAAAKwAAAABAAAAAQAAAK0AAAACAAAAAQAAALEAAAABAAAAAQAAALIAAAACAAAAAQAAALUAAAABAAAAAQAAALYAAAAC"
        "AAAAAQAAALoAAAABAAAAAQAAALsAAAACAAAAAQAAAL8AAAABAAAAAQAAAMAAAAACAAAAAQAAAMMAAAAEAAAAAQAABZRzdHN6AAAA"
        "AAAAAAAAAAFgAAAAFwAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAABcAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAxxzdGNv"
        "AAAAAAAAAMMAAFCiAABS5wAAVaoAAHfsAAB5cQAAfr0AAIPBAACHSgAAi8oAAJIsAACTnAAAlJkAAJVoAACaIQAAmwYAAJuLAACc"
        "FwAAoNgAAKHPAACigwAAowsAANIeAADTIQAA09UAANUMAADaewAA24AAAOE1AADi3QAA49IAAOS+AADpzwAA6wwAAOuzAADsdwAA"
        "8QEAAPITAADy0gAA83AAAPg1AAD5fgAA+hwAAPrbAAD/lAABAL8AAQF5AAECOQABBtEAAQfVAAEIoQABCTgAAQ3nAAEPFgABD8sA"
        "ARCBAAEqJwABKzMAASx0AAEwqAABNVAAATYQAAE7KAABPG8AAT1PAAE+KwABQuMAAUPxAAFEpgABRTkAAUmyAAFK5AABS3MAAUwv"
        "AAFQXwABUWQAAVIQAAFSzgABVwsAAVgQAAFYrAABWTQAAV0vAAFeMwABXtEAAV9nAAF54gABewMAAXvXAAF8lQABgY4AAYTvAAGJ"
        "QgABiiAAAY9QAAGQgAABkUcAAZIAAAGWVgABl1QAAZfuAAGYfQABnOwAAZ31AAGebgABnw4AAaNGAAGkWQABpPMAAaWdAAGpvAAB"
        "qrgAAatYAAGr+gABsEEAAbFDAAGx0QABsnUAAbaJAAG3YwABt+4AAbiwAAHTNQAB1EcAAdgHAAHc0AAB3gUAAd6oAAHfgwAB5EsA"
        "AeVWAAHl9gAB5qMAAesOAAHsAAAB7IEAAe04AAHxlwAB8roAAfNLAAHz7QAB+BYAAflXAAH53QAB+p0AAf7GAAH/1wACAFcAAgDh"
        "AAIFJgACBmEAAgcfAAIH2wACICYAAiEJAAIiLgACKDkAAilbAAIudwACMCsAAjDzAAIx6AACNq8AAjfPAAI4dwACOSMAAj2RAAI+"
        "zgACP3QAAkAVAAJD+QACRPQAAkWkAAJGTAACSlwAAkuIAAJMRgACTPUAAlCYAAJRnQACUioAAlKrAAJWVAACV08AAlf7AAJYdwAC"
        "W5gAAlywAAJdXAACXggAAmCUAAJh1AACYn8AAmMrAAJkPAACZQUAAAAac2dwZAEAAAByb2xsAAAAAgAAAAH//wAAABxzYmdwAAAA"
        "AHJvbGwAAAABAAABYAAAAAEAAABidWR0YQAAAFptZXRhAAAAAAAAACFoZGxyAAAAAAAAAABtZGlyYXBwbAAAAAAAAAAAAAAAAC1p"
        "bHN0AAAAJal0b28AAAAdZGF0YQAAAAEAAAAATGF2ZjYzLjE2LjEwMAAAAAhmcmVlAAJHVm1kYXQAAAKuBgX//6rcRem95tlIt5Ys"
        "2CDZI+7veDI2NCAtIGNvcmUgMTY0IHIzMTA4IDMxZTE5ZjkgLSBILjI2NC9NUEVHLTQgQVZDIGNvZGVjIC0gQ29weWxlZnQgMjAw"
        "My0yMDIzIC0gaHR0cDovL3d3dy52aWRlb2xhbi5vcmcveDI2NC5odG1sIC0gb3B0aW9uczogY2FiYWM9MSByZWY9MyBkZWJsb2Nr"
        "PTE6MDowIGFuYWx5c2U9MHgzOjB4MTEzIG1lPWhleCBzdWJtZT03IHBzeT0xIHBzeV9yZD0xLjAwOjAuMDAgbWl4ZWRfcmVmPTEg"
        "bWVfcmFuZ2U9MTYgY2hyb21hX21lPTEgdHJlbGxpcz0xIDh4OGRjdD0xIGNxbT0wIGRlYWR6b25lPTIxLDExIGZhc3RfcHNraXA9"
        "MSBjaHJvbWFfcXBfb2Zmc2V0PS0yIHRocmVhZHM9NiBsb29rYWhlYWRfdGhyZWFkcz0xIHNsaWNlZF90aHJlYWRzPTAgbnI9MCBk"
        "ZWNpbWF0ZT0xIGludGVybGFjZWQ9MCBibHVyYXlfY29tcGF0PTAgY29uc3RyYWluZWRfaW50cmE9MCBiZnJhbWVzPTMgYl9weXJh"
        "bWlkPTIgYl9hZGFwdD0xIGJfYmlhcz0wIGRpcmVjdD0xIHdlaWdodGI9MSBvcGVuX2dvcD0wIHdlaWdodHA9MiBrZXlpbnQ9MjUw"
        "IGtleWludF9taW49MjQgc2NlbmVjdXQ9NDAgaW50cmFfcmVmcmVzaD0wIHJjX2xvb2thaGVhZD00MCByYz1jcmYgbWJ0cmVlPTEg"
        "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"
    ),
    "cricket.mp4": (
        "AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAABovbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAFYiAAJa7gAAQAAAQAA"
        "AAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAwAA"
        "DKh0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAJa7gAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAA"
        "AAAAAAAAAAAAAABAAAAAAtAAAALQAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEACWu4AAAEAAABAAAAAAwgbWRpYQAAACBtZGhk"
        "AAAAAAAAAAAAAAAAAAAwAAABUABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAALy21p"
        "bmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAC4tzdGJsAAAAr3N0c2QA"
        "AAAAAAAAAQAAAJ9hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAtAC0ABIAAAASAAAAAAAAAABFUxhdmM2My4yNC4xMDAgbGli"
        "eDI2NAAAAAAAAAAAAAAAGP//AAAANWF2Y0MBZAAo/+EAGGdkACis2UC0FuhAAAADAEAAAAwDxgxlgAEABmjr4XLIsP34+AAAAAAU"
        "YnRydAAAAAAAAnoCAAAAAAAAABhzdHRzAAAAAAAAAAEAAACoAAACAAAAABRzdHNzAAAAAAAAAAEAAAABAAAFIGN0dHMAAAAAAAAA"
        "ogAAAAIAAAQAAAAAAQAABgAAAAABAAACAAAAAAEAAAYAAAAAAQAAAgAAAAABAAAEAAAAAAEAAAYAAAAAAQAAAgAAAAABAAAKAAAA"
        "AAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAABAAAAAABAAAIAAAAAAIA"
        "AAIAAAAAAQAABgAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAA"
        "AAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAA"
        "AQAACAAAAAACAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAA"
        "AgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAgAAAAAAgAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAA"
        "AAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAAB"
        "AAAEAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAK"
        "AAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAA"
        "AAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAIAAAQAAAAAAQAACgAAAAABAAAEAAAAAAEA"
        "AAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIA"
        "AAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAA"
        "AQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAABgAAAAABAAACAAAAAAIAAAQAAAAAAQAABgAAAAABAAACAAAAAAEAAAoAAAAAAQAA"
        "BAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAA"
        "AAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAEAAAAAAEAAAAAAAAAAQAAAgAAAAAB"
        "AAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAAAAEAAAIAAAAAAQAACgAAAAABAAAE"
        "AAAAAAEAAAAAAAAAAQAAAgAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAAAEAAAoAAAAAAQAABAAAAAABAAAAAAAA"
        "AAEAAAIAAAAAAQAABgAAAAABAAACAAAAAChzdHNjAAAAAAAAAAIAAAABAAAAAgAAAAEAAAACAAAAAQAAAAEAAAK0c3RzegAAAAAA"
        "AAAAAAAAqAAAMkQAAAT6AAAEKAAAAYIAAB4OAAACVQAABasAAAa/AAABnQAABx0AAAHkAAAA/AAAANYAAAV5AAABaAAAAKkAAACI"
        "AAAUuAAABrEAAAGxAAABFAAABXoAAAFHAAAFjgAAAXsAAADHAAAAfwAABToAAAFPAAAAvAAAAJYAABkeAAABWAAAAHcAAACgAAAJ"
        "7gAAAvYAAAFEAAAB3wAABXgAAAJEAAABqQAAB10AAAIOAAABWwAAAZsAAAaGAAACrwAAAgUAAAE1AAAG/gAAAnwAAAEQAAABhgAA"
        "BtoAAAEeAAABSAAABTwAAAJSAAABKwAAAJQAAAWpAAABXgAAAJIAAAC6AAAXSQAAAT8AAACZAAAAoQAABTwAAAZTAAABywAAANYA"
        "AADtAAAH8QAAAV0AAADGAAAAmAAABLcAAAEhAAAAqgAAAJEAAARzAAABQwAAAI4AAACHAAAEPgAAAUIAAAC+AAAAhgAAGwMAAAFP"
        "AAAAqQAAAPgAAAPaAAADewAAB24AAAG0AAAA4gAAAOYAAASyAAABUwAAAKAAAACQAAAErwAAAUgAAACxAAAAkwAABEQAAAE7AAAA"
        "nwAAAIcAAAQNAAABRgAAAKoAAACWAAAETAAAAQ8AAACgAAAAdgAAFL4AAAERAAAEHQAAA3gAAAW5AAAA7wAABYQAAAEmAAAAoAAA"
        "AHsAAASUAAAA7wAAAHQAAABVAAAEpwAAANcAAACUAAAAcwAABMMAAAE5AAAApAAAAIsAAAR2AAABJQAAAJAAAACkAAAETgAAASIA"
        "AAB9AAAAiAAABGYAAAFNAAAArAAAAIgAAAQcAAABUAAAAJQAAACfAAADrgAAASkAAACjAAAAwwAAArIAAAFJAAAAjAAAAKAAAAFd"
        "AAAA6QAAAqxzdGNvAAAAAAAAAKcAABpfAABRtAAAVegAAFd2AAB1kAAAd/EAAH2iAACEbQAAhhYAAI0/AACPLwAAkDEAAJETAACW"
        "mAAAmAwAAJjBAACZTwAArhMAALTQAAC2jQAAt60AAL0tAAC+gAAAxBoAAMWhAADGdAAAxvkAAMw/AADNmgAAzmIAAM8EAADoKAAA"
        "6YwAAOoPAADquwAA9LUAAPexAAD5AQAA+uwAAQBwAAECugABBG8AAQvYAAEN8gABD1kAARD6AAEXjAABGkcAARxYAAEdmQABJJ0A"
        "ASclAAEoQQABKdMAATC5AAEx3QABMzEAATh5AAE61wABPA4AATyoAAFCXQABQ8cAAURlAAFFKwABXHoAAV3FAAFeagABXxcAAWRf"
        "AAFquAABbI8AAW1xAAFuagABdmEAAXfKAAF4nAABeUAAAX4DAAF/KgABf+AAAYB9AAGE/AABhksAAYbfAAGHcgABi7wAAY0KAAGN"
        "1AABjmAAAalvAAGqygABq38AAayDAAGwYwABs+oAAbtkAAG9JAABvhIAAb7+AAHDvAABxRsAAcXHAAHGYwAByxgAAcxsAAHNKQAB"
        "zcgAAdIYAAHTWQAB1AQAAdSXAAHYsAAB2fwAAdqyAAHbVAAB36wAAeDHAAHhbQAB4e8AAfa5AAH31gAB+/8AAf99AAIFQgACBj0A"
        "AgvNAAIM/wACDaUAAg4sAAISzAACE8cAAhRHAAIUogACGVUAAho4AAIa2AACG1cAAiAgAAIhZQACIhUAAiKsAAInLgACKFkAAikG"
        "AAIptgACLhAAAi84AAIvwQACMFUAAjTHAAI2IAACNtIAAjdmAAI7jgACPOoAAj2KAAI+LwACQekAAkMeAAJDzQACRJwAAkdUAAJI"
        "qQACSUEAAkntAAJLVgAADLF0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAACAAAAAAAJaAAAAAAAAAAAAAAAAAEBAAAAAAEAAAAA"
        "AAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEACWgAAAAEAAABAAAA"
        "AAwpbWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAACsRAAEuABVxAAAAAAALWhkbHIAAAAAAAAAAHNvdW4AAAAAAAAAAAAAAABTb3Vu"
        "ZEhhbmRsZXIAAAAL1G1pbmYAAAAQc21oZAAAAAAAAAAAAAAAJGRpbmYAAAAcZHJlZgAAAAAAAAABAAAADHVybCAAAAABAAALmHN0"
        "YmwAAAB+c3RzZAAAAAAAAAABAAAAbm1wNGEAAAAAAAAAAQAAAAAAAAAAAAIAEAAAAACsRAAAAAAANmVzZHMAAAAAA4CAgCUAAgAE"
        "gICAF0AVAAAAAAD6AAAACDkFgICABRIQVuUABoCAgAECAAAAFGJ0cnQAAAAAAAD6AAAACDkAAAAYc3R0cwAAAAAAAAABAAABLgAA"
        "BAAAAANMc3RzYwAAAAAAAABFAAAAAQAAAAEAAAABAAAAAgAAAAIAAAABAAAABgAAAAEAAAABAAAABwAAAAIAAAABAAAACwAAAAEA"
        "AAABAAAADAAAAAIAAAABAAAAEAAAAAEAAAABAAAAEQAAAAIAAAABAAAAFQAAAAEAAAABAAAAFgAAAAIAAAABAAAAGgAAAAEAAAAB"
        "AAAAGwAAAAIAAAABAAAAHwAAAAEAAAABAAAAIAAAAAIAAAABAAAAJAAAAAEAAAABAAAAJQAAAAIAAAABAAAAKAAAAAEAAAABAAAA"
        "KQAAAAIAAAABAAAALQAAAAEAAAABAAAALgAAAAIAAAABAAAAMgAAAAEAAAABAAAAMwAAAAIAAAABAAAANwAAAAEAAAABAAAAOAAA"
        "AAIAAAABAAAAPAAAAAEAAAABAAAAPQAAAAIAAAABAAAAQQAAAAEAAAABAAAAQgAAAAIAAAABAAAARgAAAAEAAAABAAAARwAAAAIA"
        "AAABAAAASgAAAAEAAAABAAAASwAAAAIAAAABAAAATwAAAAEAAAABAAAAUAAAAAIAAAABAAAAVAAAAAEAAAABAAAAVQAAAAIAAAAB"
        "AAAAWQAAAAEAAAABAAAAWgAAAAIAAAABAAAAXgAAAAEAAAABAAAAXwAAAAIAAAABAAAAYwAAAAEAAAABAAAAZAAAAAIAAAABAAAA"
        "aAAAAAEAAAABAAAAaQAAAAIAAAABAAAAbQAAAAEAAAABAAAAbgAAAAIAAAABAAAAcQAAAAEAAAABAAAAcgAAAAIAAAABAAAAdgAA"
        "AAEAAAABAAAAdwAAAAIAAAABAAAAewAAAAEAAAABAAAAfAAAAAIAAAABAAAAgAAAAAEAAAABAAAAgQAAAAIAAAABAAAAhQAAAAEA"
        "AAABAAAAhgAAAAIAAAABAAAAigAAAAEAAAABAAAAiwAAAAIAAAABAAAAjwAAAAEAAAABAAAAkAAAAAIAAAABAAAAkwAAAAEAAAAB"
        "AAAAlAAAAAIAAAABAAAAmAAAAAEAAAABAAAAmQAAAAIAAAABAAAAnQAAAAEAAAABAAAAngAAAAIAAAABAAAAogAAAAEAAAABAAAA"
        "owAAAAIAAAABAAAApwAAAAQAAAABAAAEzHN0c3oAAAAAAAAAAAAAAS4AAAAXAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAA"
        "AAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYA"
        "AAAGAAAABgAAAAYAAAAGAAAAFwAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAG"
        "AAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAA"
        "BgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAAYAAAAGAAAABgAAAqxzdGNvAAAAAAAAAKcAAFGdAABV3AAA"
        "V2oAAHWEAAB35QAAfZwAAIRhAACGCgAAjTMAAI8jAACQKwAAkQcAAJaMAACYAAAAmLUAAJlJAACuBwAAtMQAALaBAAC3oQAAvScA"
        "AL50AADEDgAAxZUAAMZoAADG8wAAzDMAAM2OAADOVgAAzvgAAOgiAADpgAAA6gMAAOqvAAD0qQAA96sAAPj1AAD64AABAGQAAQK0"
        "AAEEYwABC8wAAQ3mAAEPTQABEPQAAReAAAEaOwABHEwAAR2NAAEklwABJxkAASg1AAEpxwABMK0AATHXAAEzJQABOG0AATrLAAE8"
        "AgABPKIAAUJRAAFDuwABRFkAAUUfAAFcdAABXbkAAV5eAAFfCwABZFMAAWqyAAFsgwABbWUAAW5eAAF2WwABd74AAXiQAAF5NAAB"
        "ffcAAX8kAAF/1AABgHEAAYTwAAGGPwABhtkAAYdmAAGLsAABjP4AAY3IAAGOWgABqWMAAaq+AAGrcwABrHcAAbBdAAGz3gABu1gA"
        "Ab0YAAG+BgABvvgAAcOwAAHFDwABxbsAAcZXAAHLEgABzGAAAc0dAAHNvAAB0gwAAdNTAAHT+AAB1IsAAdikAAHZ9gAB2qYAAdtI"
        "AAHfoAAB4LsAAeFnAAHh4wAB9q0AAffKAAH78wAB/3cAAgU2AAIGMQACC8EAAgzzAAINnwACDiAAAhLAAAITuwACFDsAAhScAAIZ"
        "SQACGiwAAhrMAAIbSwACIBoAAiFZAAIiCQACIqAAAiciAAIoUwACKOkAAimqAAIuBAACLzIAAi+1AAIwSQACNLsAAjYUAAI2zAAC"
        "N1oAAjuCAAI83gACPX4AAj4pAAJB3QACQxIAAkPBAAJEkAACR04AAkidAAJJNQACSeEAAktKAAJMPwAAABpzZ3BkAQAAAHJvbGwA"
        "AAACAAAAAf//AAAAHHNiZ3AAAAAAcm9sbAAAAAEAAAEuAAAAAQAAAGJ1ZHRhAAAAWm1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1k"
        "aXJhcHBsAAAAAAAAAAAAAAAALWlsc3QAAAAlqXRvbwAAAB1kYXRhAAAAAQAAAABMYXZmNjMuMTYuMTAwAAAACGZyZWUAAjIAbWRh"
        "dAAAAq4GBf//qtxF6b3m2Ui3lizYINkj7u94MjY0IC0gY29yZSAxNjQgcjMxMDggMzFlMTlmOSAtIEguMjY0L01QRUctNCBBVkMg"
        "Y29kZWMgLSBDb3B5bGVmdCAyMDAzLTIwMjMgLSBodHRwOi8vd3d3LnZpZGVvbGFuLm9yZy94MjY0Lmh0bWwgLSBvcHRpb25zOiBj"
        "YWJhYz0xIHJlZj0zIGRlYmxvY2s9MTowOjAgYW5hbHlzZT0weDM6MHgxMTMgbWU9aGV4IHN1Ym1lPTcgcHN5PTEgcHN5X3JkPTEu"
        "MDA6MC4wMCBtaXhlZF9yZWY9MSBtZV9yYW5nZT0xNiBjaHJvbWFfbWU9MSB0cmVsbGlzPTEgOHg4ZGN0PTEgY3FtPTAgZGVhZHpv"
        "bmU9MjEsMTEgZmFzdF9wc2tpcD0xIGNocm9tYV9xcF9vZmZzZXQ9LTIgdGhyZWFkcz02IGxvb2thaGVhZF90aHJlYWRzPTEgc2xp"
        "Y2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRy"
        "YT0wIGJmcmFtZXM9MyBiX3B5cmFtaWQ9MiBiX2FkYXB0PTEgYl9iaWFzPTAgZGlyZWN0PTEgd2VpZ2h0Yj0xIG9wZW5fZ29wPTAg"
        "d2VpZ2h0cD0yIGtleWludD0yNTAga2V5aW50X21pbj0yNCBzY2VuZWN1dD00MCBpbnRyYV9yZWZyZXNoPTAgcmNfbG9va2FoZWFk"
        "PTQwIHJjPWNyZiBtYnRyZWU9MSBjcmY9MjEuMCBxY29tcD0wLjYwIHFwbWluPTAgcXBtYXg9NjkgcXBzdGVwPTQgaXBfcmF0aW89"
        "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"
        "AAAcIRAAAAAcIRAAAAAc"
    ),
}
def freeopp_video_20261229():
    """একবারই (জয়ের সিদ্ধান্ত 2026-12-29, একটা একটা করে চিন্তা করে):
    Welcome/Daily English/Cricket -> নিজের বানানো video, Hungary/AI
    course ছবিতেই থাকবে (পড়ার বিষয়)। পুরনো /10,/14,/15 delete,
    welcome আবার pin। Text/link হুবহু একই। Meta flag duplicate আটকায়;
    নতুন post fail হলে পুরনোটা delete নয়।"""
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_video_20261229'").fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    ok, info = _freeopp_admin()
    if not ok:
        return {"ok": False, "bot_admin": False, **info}
    old_ids = {"welcome": 10, "1.3": 14, "trends-2026-12-29": 15}
    posts = []
    for item in FREEOPP_LAUNCH:
        pid, text = item[0], item[1]
        if pid not in old_ids:
            continue
        media = item[2] if len(item) > 2 else None
        p = _freeopp_send(pid, text, media)
        p["old_message_id"] = old_ids[pid]
        posts.append(p)
        if pid == "welcome" and p["message_id"]:
            pin = tg_api("pinChatMessage",
                         {"chat_id": FREEOPP_CHAN,
                          "message_id": p["message_id"],
                          "disable_notification": True})
            p["pinned"] = bool(pin.get("ok"))
    deleted = []
    if all(p["message_id"] and p.get("media") == "video" for p in posts):
        for p in posts:
            r = tg_api("deleteMessage",
                       {"chat_id": FREEOPP_CHAN,
                        "message_id": p["old_message_id"]})
            deleted.append({"id": p["id"],
                            "old_message_id": p["old_message_id"],
                            "deleted": bool(r.get("ok")),
                            "error": None if r.get("ok")
                            else str(r.get("description"))[:200]})
    result = {"ok": len(posts) == 3
              and all(p["message_id"] and p.get("media") == "video"
                      for p in posts)
              and all(d["deleted"] for d in deleted),
              "posts": posts, "deleted": deleted}
    if result["ok"]:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES"
                      "('freeopp_video_20261229',?) "
                      "ON CONFLICT (key) DO NOTHING",
                      (json.dumps(result, ensure_ascii=False),))
    return result

def freeopp_launch_20261229():
    """একবারই: welcome+pin+৪ post। Bot admin না হলে কিছুই post নয়,
    flag-ও বসে না — admin করার পর আবার চালানো যাবে।"""
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_launch_20261229'").fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    ok, info = _freeopp_admin()
    if not ok:
        return {"ok": False, "bot_admin": False, **info,
                "need": "@joygrom_bot-কে channel admin করতে হবে, "
                        "Post Messages permission ON"}
    posts = []
    for _item in FREEOPP_LAUNCH:
        pid, text = _item[0], _item[1]
        p = _freeopp_send(pid, text,
                          _item[2] if len(_item) > 2 else None)
        posts.append(p)
        if pid == "welcome" and p["message_id"]:
            pin = tg_api("pinChatMessage",
                         {"chat_id": FREEOPP_CHAN,
                          "message_id": p["message_id"],
                          "disable_notification": True})
            p["pinned"] = bool(pin.get("ok"))
            if not pin.get("ok"):
                p["pin_error"] = str(pin.get("description"))[:200]
    result = {"ok": all(p["message_id"] for p in posts),
              "bot_admin": True, **info, "posts": posts}
    if result["ok"]:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES"
                      "('freeopp_launch_20261229',?) "
                      "ON CONFLICT (key) DO NOTHING",
                      (json.dumps(result, ensure_ascii=False),))
    return result


def freeopp_fix_links_20261229():
    """একবারই: আজকের post-গুলোতে আসল link edit করে বসানো
    (জয় ধরেছে /7-এ link নেই)। Meta flag-এ duplicate আটকানো।"""
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_fix_links_20261229'").fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    edits = [
        (6, {i[0]: i[1] for i in FREEOPP_LAUNCH}["1.1"]),
        (7, {i[0]: i[1] for i in FREEOPP_LAUNCH}["1.2"]),
        (9, {i[0]: i[1] for i in FREEOPP_LAUNCH}["trends-2026-12-29"]),
    ]
    out = []
    for mid, text in edits:
        r = tg_api("editMessageText",
                   {"chat_id": FREEOPP_CHAN, "message_id": mid,
                    "text": text, "disable_web_page_preview": True})
        out.append({"message_id": mid,
                    "link": f"https://t.me/freeopportunitiesdaily/{mid}",
                    "ok": bool(r.get("ok")),
                    "error": None if r.get("ok")
                    else str(r.get("description"))[:200]})
    result = {"ok": all(o["ok"] for o in out), "edits": out}
    if result["ok"]:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES"
                      "('freeopp_fix_links_20261229',?) "
                      "ON CONFLICT (key) DO NOTHING",
                      (json.dumps(result, ensure_ascii=False),))
    return result


def freeopp_promo_20261229():
    """একবারই (জয়ের নির্দেশ 2026-12-29): নতুন channel launch promo
    @freeapk24 + @joygramofficial-এ একটা করে + সব user-কে broadcast।
    Meta flag-এ result থাকে, duplicate হয় না।"""
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_promo_20261229'").fetchone()
        ids = [r["id"] for r in c.execute(
            "SELECT id FROM users WHERE banned=0 ORDER BY id LIMIT 500")]
        total = c.execute(
            "SELECT COUNT(*) AS n FROM users WHERE banned=0").fetchone()["n"]
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    text = ("🌍✨ NEW CHANNEL IS LIVE! ✨🌍\n\n"
            "🎉 Free Opportunities Daily 🎉\n"
            "Everything you need, every day — in one place!\n\n"
            "🎓 Full scholarships worldwide\n"
            "📚 Free courses with certificates\n"
            "💰 Money, jobs & online income\n"
            "🤖 AI tools | 🗣️ Daily English\n"
            "📰 World news | ⚽ Sports | 🧠 Daily quiz\n"
            "⚠️ Scam alerts — never pay anyone\n\n"
            "📅 4 posts every day\n"
            "✅ Verified only. No fake news.\n\n"
            "👉 Join now: https://t.me/freeopportunitiesdaily\n"
            "👇 Share it with a friend who needs a chance!")
    markup = {"inline_keyboard": [[
        {"text": "🌍 Join Free Opportunities Daily",
         "url": "https://t.me/freeopportunitiesdaily"}]]}
    posts = []
    for ch in ("freeapk24", "joygramofficial"):
        r = tg_api("sendMessage", {"chat_id": "@" + ch, "text": text,
                                   "reply_markup": markup,
                                   "disable_web_page_preview": True})
        mid = ((r.get("result") or {}).get("message_id")
               if r.get("ok") else None)
        posts.append({"channel": ch,
                      "link": (f"https://t.me/{ch}/{mid}" if mid else None),
                      "error": None if mid else str(r.get("description"))[:200]})
    btext = ("🌍 নতুন channel চালু! Free Opportunities Daily 🎉\n"
             "প্রতিদিন ৪টা post — scholarship, free course, job, AI, "
             "English, খবর, খেলা, quiz। সব যাচাই করা, ভুয়া নয় ✅\n\n"
             "🌍 Our new channel is live! 4 posts every day — "
             "scholarships, free courses, jobs, AI & more. "
             "Verified only ✅\n"
             "👉 https://t.me/freeopportunitiesdaily")
    sent = sum(1 for i in ids
               if tg_api("sendMessage", {"chat_id": i, "text": btext,
                                         "reply_markup": markup,
                                         "disable_web_page_preview": True}).get("ok"))
    result = {"ok": all(p["link"] for p in posts), "posts": posts,
              "broadcast_sent": sent, "broadcast_total": total,
              "truncated": total > len(ids)}
    if result["ok"]:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES"
                      "('freeopp_promo_20261229',?) "
                      "ON CONFLICT (key) DO NOTHING",
                      (json.dumps(result, ensure_ascii=False),))
    return result

def freeopp_analytics():
    """Read-only: member সংখ্যা (bot API) + প্রতিটা post-এর views/
    reactions (public t.me/s page)। জয়ের নির্দেশ 2026-12-29:
    member বাড়লো/কমলো, কোন post ভালো/খারাপ — সব check।
    Snapshot meta-তে দিন অনুযায়ী থাকে।"""
    init_db()
    cnt = tg_api("getChatMemberCount", {"chat_id": FREEOPP_CHAN},
                 timeout=10)
    members = cnt.get("result") if cnt.get("ok") else None
    posts = []
    views_error = None
    try:
        req = urllib.request.Request(
            "https://t.me/s/freeopportunitiesdaily",
            headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            html = r.read().decode("utf-8", "ignore")
        # প্রতিটা message block: data-post=".../ID" ... views
        for m in re.finditer(
                r'data-post="freeopportunitiesdaily/(\d+)"(.*?)(?=data-post="freeopportunitiesdaily/|\Z)',
                html, re.S):
            mid, block = int(m.group(1)), m.group(2)
            vm = re.search(
                r'tgme_widget_message_views"[^>]*>([^<]+)<', block)
            views = vm.group(1).strip() if vm else None
            reacts = re.findall(
                r'tgme_widget_message_reaction[^>]*>.*?'
                r'(\d[\d.,]*[KM]?)\s*</span>', block, re.S)
            tm = re.search(
                r'tgme_widget_message_text[^>]*>(.*?)</div>',
                block, re.S)
            title = ""
            if tm:
                title = re.sub(r"<[^>]+>", " ", tm.group(1))
                title = re.sub(r"\s+", " ", title).strip()[:80]
            posts.append({"message_id": mid,
                          "link": f"https://t.me/freeopportunitiesdaily/{mid}",
                          "views": views, "reactions": reacts,
                          "title": title})
    except Exception as e:  # noqa: BLE001
        views_error = str(e)[:200]
    result = {"ok": members is not None, "members": members,
              "checked_at": datetime.now(TZ).isoformat(),
              "posts": posts, "views_error": views_error}
    day = today_str()
    with db() as c:
        c.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                  "ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                  ("freeopp_analytics_" + day,
                   json.dumps(result, ensure_ascii=False)))
    return result

def freeopp_want_poll():
    """সপ্তাহে একবার: member-রা কী চায় জানার poll।
    ISO week অনুযায়ী meta guard, duplicate নয়।"""
    init_db()
    now = datetime.now(TZ)
    week = now.strftime("%G-W%V")
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE key=?",
                         ("freeopp_want_poll_" + week,)).fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    ok, info = _freeopp_admin()
    if not ok:
        return {"ok": False, "bot_admin": False, **info}
    r = tg_api("sendPoll", {
        "chat_id": FREEOPP_CHAN,
        "question": "🌍 What do you want MORE of here?",
        "options": ["🎓 Scholarships & study abroad",
                    "📚 Free courses & certificates",
                    "💰 Money, jobs & online income",
                    "🤖 AI tools & technology",
                    "🗣️ Daily English",
                    "📰 News, sports & trending topics"],
        "is_anonymous": True})
    mid = ((r.get("result") or {}).get("message_id")
           if r.get("ok") else None)
    result = {"ok": bool(mid), "week": week, "message_id": mid,
              "link": (f"https://t.me/freeopportunitiesdaily/{mid}"
                       if mid else None),
              "error": None if mid else str(r.get("description"))[:200]}
    if mid:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                      "ON CONFLICT (key) DO NOTHING",
                      ("freeopp_want_poll_" + week,
                       json.dumps(result, ensure_ascii=False)))
    return result

# প্রতিদিনের Google Trends post (Muse cron সকালে যাচাই করে এখানে বসায়)
FREEOPP_TRENDS = {}

def freeopp_trends_post():
    """আজকের trends post একবারই (13:00 slot)। Dict-এ আজকের লেখা
    না থাকলে কিছু post নয় — তখন 14:00-এর পর queue fallback যাবে।"""
    day = today_str()
    _entry = FREEOPP_TRENDS.get(day)
    if isinstance(_entry, dict):
        text, media = _entry.get("text"), _entry.get("media")
    elif isinstance(_entry, (list, tuple)):
        text = _entry[0] if _entry else None
        media = _entry[1] if len(_entry) > 1 else None
    else:
        text, media = _entry, None
    if not text:
        return {"ok": False, "trends": "no post prepared for " + day}
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE key=?",
                         ("freeopp_trends_" + day,)).fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    ok, info = _freeopp_admin()
    if not ok:
        return {"ok": False, "bot_admin": False, **info}
    p = _freeopp_send("trends-" + day, text, media)
    if p["message_id"]:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                      "ON CONFLICT (key) DO NOTHING",
                      ("freeopp_trends_" + day,
                       json.dumps(p, ensure_ascii=False)))
    return {"ok": bool(p["message_id"]), "post": p}

def freeopp_daily_job():
    """দিনে ৪ slot (09/13/17/21 Dhaka), queue থেকে একটা করে post।
    2026-12-30 থেকে শুরু; slot পেরিয়ে গেলে পরের periodic-এ catch-up,
    meta guard-এ duplicate নয়। Queue শেষ হলে থামে।"""
    now = datetime.now(TZ)
    if now.strftime("%Y-%m-%d") < "2026-12-30":
        return
    due = [h for h in (9, 17, 21) if now.hour >= h]
    if now.hour >= 14:  # 13:00 trends post না হলে queue fallback
        init_db()
        with db() as c:
            t = c.execute("SELECT 1 AS n FROM meta WHERE key=?",
                          ("freeopp_trends_" + today_str(),)).fetchone()
        if not t:
            due = sorted(due + [13])
    if not due:
        return
    init_db()
    with db() as c:
        row = c.execute("SELECT value FROM meta WHERE "
                        "key='freeopp_queue_idx'").fetchone()
        idx = int(row["value"]) if row else 0
        last = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_last_slot'").fetchone()
        last_slot = last["value"] if last else ""
    slot = f"{now.strftime('%Y-%m-%d')}-{due[-1]:02d}"
    # আজকের সব due slot-এর মধ্যে যতগুলো বাকি, এক run-এ একটা
    if last_slot >= slot or idx >= len(FREEOPP_QUEUE):
        return
    ok, _info = _freeopp_admin()
    if not ok:
        return
    _item = FREEOPP_QUEUE[idx]
    pid, text = _item[0], _item[1]
    p = _freeopp_send(pid, text,
                      _item[2] if len(_item) > 2 else None)
    if not p["message_id"]:
        return
    with db() as c:
        c.execute("INSERT INTO meta(key,value) VALUES('freeopp_queue_idx',?) "
                  "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                  (str(idx + 1),))
        c.execute("INSERT INTO meta(key,value) VALUES('freeopp_last_slot',?) "
                  "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                  (slot,))
        c.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                  "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                  (f"freeopp_posted_{pid}",
                   json.dumps({**p, "slot": slot}, ensure_ascii=False)))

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
    for job in (daily_code_job, daily_fee_job, leave_checker, weekly_payout, ad_watch_payout, daily_msg_job, flush_task_news, reminder_job, freeopp_daily_job):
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

    def send_bytes(self, body, content_type, code=200):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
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
            # Health হালকা: কোনো catch-up/Telegram call নয়, যাতে cold
            # start-এও সঙ্গে সঙ্গে উত্তর আসে। দৈনিক কাজ Vercel cron
            # (ঢাকা ৮টা/১২টা/সন্ধ্যা ৭টা) ও /api/me periodic দিয়ে হয়;
            # ?catchup=1 দিলে আগের মতো catch-up চালানো যায়।
            _qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if _qs.get("setup", [""])[0] == "menu20261229b":
                # একবারের menu-button URL update (meta flag দিয়ে আটকানো)
                try:
                    init_db()
                    with db() as c:
                        _done = c.execute("SELECT 1 AS n FROM meta WHERE key='menu_20261229b'").fetchone()
                    if not _done:
                        _res = setup_bot()
                        with db() as c:
                            c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('menu_20261229b','1')")
                        return self.send_json({"ok": True, "setup": _res})
                    return self.send_json({"ok": True, "setup": "already-done"})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False, "setup_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "daily_code_repost_20261229":
                # একবারই: আজকের code post জয় delete করেছিলেন — একই code
                # আবার channel-এ পোস্ট (meta flag দিয়ে duplicate আটকানো)
                try:
                    init_db()
                    with db() as c:
                        _done = c.execute("SELECT 1 AS n FROM meta WHERE key='daily_code_repost_20261229'").fetchone()
                        _row = c.execute("SELECT * FROM daily_codes WHERE day='2026-12-29'").fetchone()
                    if _done:
                        return self.send_json({"ok": True, "repost": "already-done",
                                               "code": _row["code"] if _row else "",
                                               "message_id": _row["message_id"] if _row else 0})
                    if not _row:
                        _info = ensure_daily_code(force=True)
                        return self.send_json({"ok": True, "repost": "created", "info": _info})
                    _st = get_settings()
                    _coins = int(_st.get("daily_code_coins", 100))
                    _noad = int(_coins * max(0, min(100, _st.get("promo_noad_pct", 50))) / 100)
                    _res = tg_api("sendMessage", {
                        "chat_id": "@" + gate_channel(_st),
                        "text": daily_code_post_text(_row["code"], _coins, _noad),
                        "parse_mode": "HTML",
                        "reply_markup": {"inline_keyboard": [[
                            {"text": "🤖 বট খোলো / Open Bot",
                             "url": "https://t.me/joygrom_bot"}]]}})
                    _mid = (_res.get("result") or {}).get("message_id") if _res.get("ok") else 0
                    if _mid:
                        with db() as c:
                            c.execute("UPDATE daily_codes SET message_id=? WHERE day='2026-12-29'", (_mid,))
                            c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('daily_code_repost_20261229','1')")
                    return self.send_json({"ok": bool(_mid), "repost": "posted",
                                           "code": _row["code"], "message_id": _mid,
                                           "error": "" if _mid else str(_res.get("description",""))})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False, "repost_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "freeopp_img":
                try:
                    _png = freeopp_poster_png(
                        _qs.get("cat", ["generic"])[0],
                        _qs.get("title", [""])[0],
                        _qs.get("sub", [""])[0])
                    return self.send_bytes(_png, "image/png")
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "freeopp_img_error": str(e)[:200]},
                        code=500)
            if _qs.get("setup", [""])[0] == "freeopp_repost_media_20261229":
                try:
                    return self.send_json(freeopp_repost_media_20261229())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "freeopp_video":
                _vid = FREEOPP_VIDEOS.get(_qs.get("name", [""])[0])
                if _vid:
                    return self.send_bytes(base64.b64decode(_vid),
                                           "video/mp4")
                return self.send_json({"ok": False,
                                       "error": "no such video"}, 404)
            if _qs.get("setup", [""])[0] == "freeopp_video_20261229":
                try:
                    return self.send_json(freeopp_video_20261229())
                except Exception as e:
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "freeopp_analytics":
                try:
                    return self.send_json(freeopp_analytics())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "freeopp_want_poll":
                try:
                    return self.send_json(freeopp_want_poll())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "freeopp_fix_links_20261229":
                try:
                    return self.send_json(freeopp_fix_links_20261229())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "freeopp_promo_20261229":
                try:
                    return self.send_json(freeopp_promo_20261229())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "freeopp_trends":
                try:
                    return self.send_json(freeopp_trends_post())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "freeopp_launch_20261229":
                try:
                    return self.send_json(freeopp_launch_20261229())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "broadcast_unlimited_20261228":
                try:
                    return self.send_json(broadcast_unlimited_20261228())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "broadcast_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "promo_post_20261228":
                try:
                    return self.send_json(promo_post_20261228())
                except Exception as e:
                    return self.send_json({"ok": False, "promo_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "unlimited20261228":
                try:
                    return self.send_json(unlimited_20261228())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "unlimited_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "settings_restore_20261228":
                # একবারের settings restore (ad 120, commission 40%),
                # বাকি raw মান অক্ষত; flag থাকলে আবার চলে না
                try:
                    return self.send_json(restore_settings_20261228())
                except Exception as e:  # noqa: BLE001
                    return self.send_json(
                        {"ok": False, "restore_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "ga500_20261227":
                # একবারের ৫০০ Stars giveaway ভোট পোস্ট (meta flag আটকানো)
                try:
                    _ok, _info = ga_500_seed_once()
                    return self.send_json({"ok": _ok, "giveaway": _info})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False,
                                           "giveaway_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "ga500_20261227b":
                # 🎁 ছাড়া ভোট পোস্ট আবার (meta flag ga_500_v2 আটকানো)
                try:
                    _ok, _info = ga_500_repost_once()
                    return self.send_json({"ok": _ok, "giveaway": _info})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False,
                                           "giveaway_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "ga500_freeapk24_check":
                # @joygrom_bot @freeapk24-এ admin কিনা যাচাই
                try:
                    return self.send_json(
                        {"ok": True, "freeapk24": ga_freeapk24_bot_status()})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False,
                                           "check_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "ga500_freeapk24_20261227":
                # ৫০০ Stars ভোট @freeapk24-এ (18:00 ঢাকার আগে নয়,
                # meta flag আটকানো, দ্বিতীয় পোস্ট নয়)
                try:
                    _ok, _info = ga_500_freeapk24_once()
                    return self.send_json({"ok": _ok, "giveaway": _info})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False,
                                           "giveaway_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "ga_invisible_20261227":
                # চলমান ভোট পোস্টের লেখা অদৃশ্য করো (edit, delete নয়)
                try:
                    _ok, _info = ga_edit_posts_invisible()
                    return self.send_json({"ok": _ok, "posts": _info})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False,
                                           "edit_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "ga_votes_freeapk24_20261227":
                # শুধু পড়া: @freeapk24 ভোটের বর্তমান হিসাব
                try:
                    init_db()
                    with db() as c:
                        _row = c.execute(
                            "SELECT id FROM giveaways WHERE channel='freeapk24'"
                            " AND message_id=1020 ORDER BY id DESC").fetchone()
                    if not _row:
                        return self.send_json({"ok": False,
                                               "error": "giveaway not found"})
                    _g, _cands = ga_load(_row["id"])
                    _out = [{"username": cd["username"],
                             "votes": cd["votes"]}
                            for cd in sorted(_cands,
                                             key=lambda x: (-x["votes"], x["id"]))]
                    return self.send_json({"ok": True, "status": _g["status"],
                                           "candidates": _out})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False,
                                           "votes_error": str(e)[:200]})
            if _qs.get("catchup", ["0"])[0] in ("1", "true"):
                try:
                    daily_code_job()
                    daily_msg_job()
                    flush_task_news()
                except Exception:  # noqa: BLE001
                    pass
            return self.send_json({"ok": True, "bot": "joygrom_bot",
                                   "db": "configured" if DATABASE_URL else "not configured"})
        if path == "/api/public-settings":
            # auth ছাড়াই আসল ad coin/commission/swap তারিখ: app খুললেই
            # sync-এর আগেও ঠিক মান দেখাবে, stale cache নয় (2026-12-28)
            try:
                init_db()
                _st = get_settings()
                _keep = ("ad_reward_coins", "ad_daily_limit", "commission_pct",
                         "ref_join_bonus", "ref_first_task_bonus", "swap_open_at",
                         "daily_bonus", "daily_streak_bonus", "spin_min", "spin_max",
                         "adsgram_reward_block_id", "adsgram_interstitial_block_id",
                         "sell_min_coins", "sell_enabled", "force_join_enabled",
                         "force_join_channel", "auto_inter_enabled",
                         "auto_inter_schedule_sec", "interstitial_cooldown_min")
                return self.send_json({"ok": True, "settings":
                                       {k: _st.get(k) for k in _keep}})
            except Exception:  # noqa: BLE001
                return self.send_json({"ok": False, "error": "unavailable"}, 503)
        if path == "/api/cron":
            return self.handle_cron()
        if path == "/api/balance" and DATABASE_URL:
            # ০.১s balance poll-এর হালকা পথ: শুধু যাচাই + একটা SELECT,
            # get_or_create/fee/settings-এর ভারী কাজ নয় (সেগুলো /api/me-তে)।
            _tg = validate_init_data(self.headers.get("X-Init-Data", ""))
            if _tg is None and ALLOW_DEV_AUTH and self.headers.get("X-Dev-User"):
                _tg = {"id": int(self.headers["X-Dev-User"])}
            if _tg is None:
                return self.send_json({"ok": False, "error": "unauthorized"}, 401)
            init_db()
            with db() as c:
                _row = c.execute(
                    "SELECT balance,earned,banned FROM users WHERE id=?",
                    (_tg["id"],)).fetchone()
            if not _row or (_row["banned"] and _tg["id"] not in ADMIN_IDS):
                return self.send_json({"ok": False, "error": "unauthorized"}, 401)
            return self.send_json({"ok": True, "balance": _row["balance"],
                                   "earned": _row["earned"]})
        if not DATABASE_URL:
            return self.send_json({"ok": False, "error": "database not configured"}, 503)
        init_db()
        user = self.auth_user()
        if not user:
            return self.send_json({"ok": False, "error": "unauthorized"}, 401)
        if path == "/api/gate":
            _qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            _fresh = (_qs.get("verify", ["0"])[0] in ("1", "true")
                      or _qs.get("fresh", ["0"])[0] in ("1", "true"))
            return self.send_json({"ok": True,
                                   "gate": gate_status(user["id"], fresh=_fresh)})
        with db() as c:
            if path == "/api/balance":
                return self.send_json({"ok": True, "balance": user["balance"],
                                       "earned": user["earned"]})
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
                sales = [dict(r) for r in c.execute(
                    """SELECT id,coins,usd_cents,rate,provider,network,address,
                              status,created,decided_at FROM coin_sales
                       WHERE user_id=? ORDER BY id DESC LIMIT 20""",
                    (user["id"],))]
                wallet = {"provider": user.get("wallet_provider") or "",
                          "network": user.get("wallet_network") or "",
                          "address": user.get("wallet_address") or "",
                          "saved": bool(user.get("wallet_address"))}
                _st = get_settings(); _today = today_str()
                _xs_used = extra_spins_used(user, _today)
                _xs_limit = int(_st.get("extra_spin_daily_limit", 3))
                _q_target = max(1, int(_st.get("daily_quest_ads", 5)))
                _q_progress = quest_progress(user["id"], _today)
                bonus_state = {
                    "spin_claimed": user.get("last_spin") == _today,
                    "extra_spins_used": _xs_used,
                    "extra_spins_left": max(0, _xs_limit - _xs_used),
                    "extra_spin_limit": _xs_limit,
                    "second_daily_enabled": bool(_st.get("second_daily_enabled", 1)),
                    "second_daily_claimed": (user.get("last_daily2") or "") == _today,
                    "streak_save_available": streak_at_risk(user, _today),
                    "streak": int(user.get("streak") or 0),
                    "quest": {
                        "enabled": bool(_st.get("daily_quest_enabled", 1)),
                        "target": _q_target,
                        "coins": int(_st.get("daily_quest_coins", 100)),
                        "progress": _q_progress,
                        "claimed": (user.get("quest_claimed_day") or "") == _today,
                        "claimable": bool(_st.get("daily_quest_enabled", 1))
                            and _q_progress >= _q_target
                            and (user.get("quest_claimed_day") or "") != _today,
                    },
                }
                return self.send_json({"ok": True, "user": user, "history": hist,
                                       "bonus_state": bonus_state,
                                       "referrals": refs, "friends": friends,
                                       "ref_earned": int(ref_earned),
                                       "claimed_milestones": claimed,
                                       "ad": {"used_today": ad_used,
                                              "remaining": max(0, ad_limit - ad_used)},
                                       "wallet": wallet, "sales": sales,
                                       "wallet_providers": WALLET_PROVIDERS,
                                       "wallet_networks": WALLET_NETWORKS,
                                       "tasks_done": done_tasks,
                                       "campaigns_count": camps,
                                       "settings": public_settings(),
                                       "level": level_of(user["earned"]),
                                       "achievements": achievements,
                                       "mining": mine_public(user),
                                       "is_admin": user["id"] in ADMIN_IDS})
            if path == "/api/price":
                return self.send_json(price_payload())
            if path == "/api/tasks":
                _adm = sorted(ADMIN_IDS) or [-1]
                _mk = ",".join("?" * len(_adm))
                rows = [dict(r) for r in c.execute(
                    """SELECT t.*, EXISTS(SELECT 1 FROM completions x
                       WHERE x.user_id=? AND x.task_id=t.id) AS done
                       FROM tasks t LEFT JOIN campaigns cp ON cp.id=t.campaign_id
                       WHERE t.active=1 AND (t.campaign_id IS NULL OR cp.owner IN ("""
                    + _mk + """))
                       ORDER BY done ASC, t.reward DESC, t.id DESC""",
                    tuple([user["id"]] + _adm))]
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
                    "SELECT id,name,earned FROM users ORDER BY earned DESC LIMIT 10")]
                for r in rows:
                    r["me"] = (r.pop("id") == user["id"])
                st = get_settings()
                wk, sd, ed, ends_at = ad_week_bounds()
                prizes = (list(st.get("ad_watch_prizes") or [1000, 500, 300])
                          + [0, 0, 0])[:3]
                top = ad_watch_standings(sd, ed, 3)
                min_ads = (list(st.get("ad_watch_min_ads") or [100, 50, 30])
                           + [0, 0, 0])[:3]
                for i, r in enumerate(top):
                    r["prize"] = int(prizes[i]); r["rank"] = i + 1
                    r["min_ads"] = int(min_ads[i])
                    r["eligible"] = int(r["ads"]) >= int(min_ads[i])
                    r["me"] = (r["id"] == user["id"])
                miners = [dict(r) for r in c.execute(
                    "SELECT id,name,mine_total FROM users WHERE mine_total>0 ORDER BY mine_total DESC LIMIT 10")]
                for r in miners:
                    r["me"] = (r.pop("id") == user["id"])
                referrers = [dict(r) for r in c.execute(
                    "SELECT u.id AS id,u.name AS name,COUNT(r.id) AS refs "
                    "FROM users u JOIN users r ON r.referrer=u.id "
                    "GROUP BY u.id,u.name ORDER BY refs DESC LIMIT 10")]
                for r in referrers:
                    r["me"] = (r.pop("id") == user["id"])
                my_refs = c.execute(
                    "SELECT COUNT(*) AS n FROM users WHERE referrer=?",
                    (user["id"],)).fetchone()["n"]
                my_ranks = {
                    "earner": c.execute(
                        "SELECT COUNT(*) AS n FROM users WHERE earned>?",
                        (user.get("earned") or 0,)).fetchone()["n"] + 1,
                    "referral": c.execute(
                        "SELECT COUNT(*) AS n FROM (SELECT COUNT(*) AS k "
                        "FROM users WHERE referrer IS NOT NULL "
                        "GROUP BY referrer) WHERE k>?",
                        (my_refs,)).fetchone()["n"] + 1,
                    "my_refs": my_refs}
                total_users = c.execute(
                    "SELECT COUNT(*) AS n FROM users").fetchone()["n"]
                top_prizes = (list(st.get("top_prizes") or
                    [500000, 300000, 200000, 150000, 100000,
                     80000, 60000, 40000, 30000, 20000]) + [0] * 10)[:10]
                for i, r in enumerate(rows):
                    r["prize"] = int(top_prizes[i])
                for i, r in enumerate(referrers):
                    r["prize"] = int(top_prizes[i])
                ad_top = ad_watch_standings("2000-01-01", "2999-12-31", 10)
                for i, r in enumerate(ad_top):
                    r["prize"] = int(top_prizes[i]); r["rank"] = i + 1
                    r["me"] = (r.get("id") == user["id"])
                    r.pop("id", None)
                my_ad = ad_watch_my(user["id"], "2000-01-01", "2999-12-31")
                my_ranks["ad"] = my_ad["rank"]
                my_ranks["my_ads"] = my_ad["week_ads"]
                return self.send_json({"ok": True, "leaders": rows, "miners": miners,
                    "referrers": referrers, "ad_top": ad_top,
                    "top_prizes": [int(x) for x in top_prizes],
                    "my_ranks": my_ranks,
                    "total_users": total_users,
                    "ad_watch": {"enabled": bool(st.get("ad_watch_enabled", 1)),
                                 "prizes": [int(x) for x in prizes],
                                 "min_ads": [int(x) for x in min_ads],
                                 "top": top, "ends_at": ends_at,
                                 "my": ad_watch_my(user["id"], sd, ed)}})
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
                    "sales_pending": c.execute(
                        "SELECT COUNT(*) AS n FROM coin_sales WHERE status='pending'"
                    ).fetchone()["n"],
                    "sales_pending_usd_cents": c.execute(
                        """SELECT COALESCE(SUM(usd_cents),0) AS n FROM coin_sales
                           WHERE status='pending'""").fetchone()["n"],
                    "sales_paid_usd_cents": c.execute(
                        """SELECT COALESCE(SUM(usd_cents),0) AS n FROM coin_sales
                           WHERE status='paid'""").fetchone()["n"],
                }
                _excl = sorted(ADMIN_IDS | {user["id"]})
                _marks = ",".join("?" * len(_excl))
                stats["transfer_recipients"] = c.execute(
                    "SELECT COUNT(*) AS n FROM users WHERE banned=0"
                    f" AND id NOT IN ({_marks})", tuple(_excl)).fetchone()["n"]
                _bal = c.execute("SELECT balance FROM users WHERE id=?",
                                 (user["id"],)).fetchone()
                stats["admin_balance"] = int(_bal["balance"]) if _bal else 0
                stats["gate"] = gate_bot_status()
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
                sales = [dict(r) for r in c.execute(
                    """SELECT s.*, u.name AS user_name, u.username AS user_username
                       FROM coin_sales s LEFT JOIN users u ON u.id=s.user_id
                       ORDER BY s.id DESC LIMIT 100""")]
                _gas = []
                for _gr in c.execute("SELECT * FROM giveaways ORDER BY id DESC"):
                    _g, _cands = ga_load(_gr["id"])
                    _g["candidates"] = _cands
                    _g["link"] = ("https://t.me/%s/%d" % (_g["channel"],
                                   _g["message_id"])) if _g.get("message_id") else ""
                    _gas.append(_g)
                _ga_err = c.execute("SELECT value FROM meta"
                                    " WHERE key='ga_demo_err'").fetchone()
                stats["ga_demo_err"] = _ga_err["value"] if _ga_err else ""
                stats["daily_code"] = daily_code_info()
                stats["daily_msg"] = daily_msg_info()
                return self.send_json({"ok": True, "stats": stats,
                                       "giveaways": _gas,
                                       "campaigns": campaigns, "tasks": tasks,
                                       "users": users, "payments": payments,
                                       "promos": promos, "sales": sales,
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

        if path == "/api/ad/start":
            # Bonus ad-gate শুরু: যোগ্যতা আগে যাচাই, তারপর nonce।
            kind = str(data.get("kind", "")).strip()
            if kind not in AD_GATE_KINDS:
                return self.send_json({"ok": False, "error": "ভুল অনুরোধ"})
            code = str(data.get("code", "")).strip().upper() if kind == "promo" else (
                str(data.get("code", "")).strip() if kind == "task_double" else "")
            today = today_str()
            if kind == "daily" and user["last_daily"] == today:
                return self.send_json({"ok": False,
                    "error": "আজকের বোনাস নেওয়া হয়েছে"})
            if kind == "spin" and user.get("last_spin") == today:
                return self.send_json({"ok": False,
                    "error": "আজকের স্পিন শেষ, কাল আবার এসো"})
            if kind == "spin_extra":
                _limit = int(get_settings().get("extra_spin_daily_limit", 3))
                if user.get("last_spin") != today:
                    return self.send_json({"ok": False,
                        "error": "আগে আজকের free spin করো 🎡"})
                if _limit <= 0 or extra_spins_used(user, today) >= _limit:
                    return self.send_json({"ok": False,
                        "error": "আজকের extra spin শেষ, কাল আবার এসো 🎡"})
            if kind == "daily2":
                if not get_settings().get("second_daily_enabled", 1):
                    return self.send_json({"ok": False,
                        "error": "দ্বিতীয় bonus এখন বন্ধ আছে"})
                if user["last_daily"] != today:
                    return self.send_json({"ok": False,
                        "error": "আগে আজকের bonus নাও 🎁"})
                if (user.get("last_daily2") or "") == today:
                    return self.send_json({"ok": False,
                        "error": "আজকের দ্বিতীয় bonus নেওয়া হয়েছে"})
            if kind == "streak_save":
                if not streak_at_risk(user, today):
                    return self.send_json({"ok": False,
                        "error": "এখন streak বাঁচানোর দরকার নেই 🔥"})
            if kind == "task_double":
                if not code.isdigit():
                    return self.send_json({"ok": False, "error": "ভুল অনুরোধ"})
                _ok, _coins, _err = task_double_state(uid, int(code))
                if not _ok:
                    return self.send_json({"ok": False, "error": _err})
            if kind == "milestone":
                with db() as c:
                    refs_n = c.execute(
                        "SELECT COUNT(*) AS n FROM users WHERE referrer=?",
                        (uid,)).fetchone()["n"]
                    claimed_n = {r["milestone"] for r in c.execute(
                        "SELECT milestone FROM milestone_claims"
                        " WHERE user_id=?", (uid,))}
                ms = {int(a): int(b) for a, b in get_settings()["milestones"]}
                if not any(refs_n >= need and need not in claimed_n
                           for need in ms):
                    return self.send_json({"ok": False,
                        "error": "এখনো মাইলস্টোন বোনাস হয়নি"})
            if kind == "promo":
                if not code:
                    return self.send_json({"ok": False, "error": "আগে কোড লিখো"})
                with db() as c:
                    promo = c.execute(
                        "SELECT * FROM promos WHERE code=? AND active=1",
                        (code,)).fetchone()
                    if not promo:
                        return self.send_json({"ok": False,
                            "error": "কোডটা ঠিক নয়"})
                    if promo["expires_at"] and promo["expires_at"] < int(time.time()):
                        return self.send_json({"ok": False,
                            "error": "কোডের মেয়াদ শেষ"})
                    if promo["used"] >= promo["max_uses"]:
                        return self.send_json({"ok": False,
                            "error": "কোডের সীমা শেষ"})
                    if c.execute("SELECT 1 AS n FROM promo_redemptions"
                                 " WHERE user_id=? AND code=?",
                                 (uid, code)).fetchone():
                        return self.send_json({"ok": False,
                            "error": "এই কোড আগেই নিয়েছো"})
            st = get_settings()
            nonce = ad_gate_issue(uid, kind, code)
            return self.send_json({"ok": True, "nonce": nonce,
                "ad": bool(st["adsgram_reward_block_id"]),
                "block": st["adsgram_reward_block_id"],
                "expires_in": AD_GATE_TTL})

        if path == "/api/daily":
            today = today_str()
            if user["last_daily"] == today:
                return self.send_json({"ok": False, "error": "আজকের বোনাস নেওয়া হয়েছে"})
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "daily", data.get("nonce"),
                                      nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err,
                                       "need_ad": True})
            yesterday = (datetime.now(TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
            streak = user["streak"] + 1 if user["last_daily"] == yesterday else 1
            st = get_settings()
            watched = ad_watched(nofill)
            if watched:
                bonus = st["daily_streak_bonus"] if streak >= 7 else st["daily_bonus"]
                full_bonus = bonus
            else:
                bonus = (st.get("daily_streak_bonus_noad", 30) if streak >= 7
                         else st.get("daily_bonus_noad", 5))
                full_bonus = (st["daily_streak_bonus"] if streak >= 7
                              else st["daily_bonus"])
            with db() as c:
                c.execute("UPDATE users SET last_daily=?, streak=? WHERE id=?",
                          (today, streak, uid))
            credit(uid, bonus, f"দৈনিক বোনাস (দিন {streak})")
            return self.send_json({"ok": True, "bonus": bonus, "streak": streak,
                                   "ad_watched": watched,
                                   "full_bonus": full_bonus})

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
            _dbl_ok, _dbl_coins, _ = task_double_state(uid, task_id)
            return self.send_json({"ok": True, "reward": task["reward"],
                                   "note": note,
                                   "double_available": _dbl_ok,
                                   "double_coins": _dbl_coins})

        if path == "/api/mine/tap":
            st = get_settings()
            if not st.get("mining_enabled", 1):
                return self.send_json({"ok": False, "error": "Mining এখন বন্ধ আছে"})
            try:
                taps = max(1, min(100, int(data.get("taps", 1))))
            except (TypeError, ValueError):
                taps = 1
            ms = mine_state(user, st)
            cap_left = max(0, ms["daily_cap"] - ms["today"]) if ms["daily_cap"] > 0 else 10 ** 9
            accepted = min(taps, ms["energy"], cap_left // max(1, ms["power"]))
            coins = int(accepted) * ms["power"]
            today = today_str()
            with db() as c:
                c.execute(
                    "UPDATE users SET balance=balance+?, earned=earned+?,"
                    " mine_energy=?, mine_energy_at=?, mine_day=?,"
                    " mine_today=?, mine_total=mine_total+? WHERE id=?",
                    (coins, coins, ms["energy"] - accepted, ms["_energy_at"],
                     today, ms["today"] + coins, coins, uid))
                bal = c.execute("SELECT balance,earned FROM users WHERE id=?",
                                (uid,)).fetchone()
                fresh = dict(c.execute("SELECT * FROM users WHERE id=?",
                                       (uid,)).fetchone())
            return self.send_json({"ok": True, "accepted": int(accepted),
                                   "coins": coins, "balance": bal["balance"],
                                   "earned": bal["earned"],
                                   "mining": mine_public(fresh, st)})

        if path == "/api/mine/upgrade":
            kind = str(data.get("kind", "")).strip()
            if kind not in ("power", "energy", "refill"):
                return self.send_json({"ok": False, "error": "ভুল অনুরোধ"})
            st = get_settings()
            ms = mine_state(user, st)
            lvl_key = {"power": "power_lvl", "energy": "energy_lvl",
                       "refill": "refill_lvl"}[kind]
            if ms[lvl_key] >= 20:
                return self.send_json({"ok": False, "error": "সর্বোচ্চ level হয়ে গেছে"})
            cost = int(ms["costs"][kind])
            col = {"power": "mine_power_lvl", "energy": "mine_energy_lvl",
                   "refill": "mine_refill_lvl"}[kind]
            with db() as c:
                cur = c.execute(
                    f"UPDATE users SET balance=balance-?, spent=spent+?, {col}={col}+1"
                    " WHERE id=? AND balance>=?", (cost, cost, uid, cost))
                if cur.rowcount == 0:
                    _bal = c.execute("SELECT balance FROM users WHERE id=?",
                                     (uid,)).fetchone()
                    _bal = int(_bal["balance"]) if _bal else 0
                    return self.send_json({"ok": False, "balance": _bal,
                        "cost": cost,
                        "error": f"ব্যালান্স কম আছে — তোমার {_bal:,} coin, "
                                 f"লাগবে {cost:,} coin"})
                if kind == "energy":
                    c.execute("UPDATE users SET mine_energy=mine_energy+500 WHERE id=?",
                              (uid,))
                c.execute("INSERT INTO history(user_id,text,amount,at,type)"
                          " VALUES(?,?,?,?,?)",
                          (uid, f"Mining upgrade: {kind}", -cost,
                           int(time.time()), "mine_upgrade"))
                fresh = dict(c.execute("SELECT * FROM users WHERE id=?",
                                       (uid,)).fetchone())
            return self.send_json({"ok": True, "cost": cost,
                                   "balance": fresh["balance"],
                                   "mining": mine_public(fresh, st)})

        if path == "/api/mine/refill":
            st = get_settings()
            ms = mine_state(user, st)
            if ms["refills_today"] >= ms["refill_ad_limit"]:
                return self.send_json({"ok": False,
                    "error": "আজকের ad refill শেষ, কাল আবার এসো ⚡"})
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "mine_refill", data.get("nonce"),
                                      nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err, "need_ad": True})
            gain = ms["energy_max"] if ad_watched(nofill) else ms["energy_max"] // 2
            with db() as c:
                c.execute("UPDATE users SET mine_energy=?, mine_energy_at=?,"
                          " mine_refill_day=?, mine_refills=? WHERE id=?",
                          (min(ms["energy_max"], ms["energy"] + gain),
                           int(time.time()), today_str(),
                           ms["refills_today"] + 1, uid))
                fresh = dict(c.execute("SELECT * FROM users WHERE id=?",
                                       (uid,)).fetchone())
            return self.send_json({"ok": True, "mining": mine_public(fresh, st)})

        if path == "/api/mine/boost":
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "mine_boost", data.get("nonce"),
                                      nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err, "need_ad": True})
            secs = 60 if ad_watched(nofill) else 20
            until = max(int(time.time()), int(user.get("mine_boost_until") or 0)) + secs
            with db() as c:
                c.execute("UPDATE users SET mine_boost_until=? WHERE id=?",
                          (until, uid))
                fresh = dict(c.execute("SELECT * FROM users WHERE id=?",
                                       (uid,)).fetchone())
            return self.send_json({"ok": True, "boost_sec": secs,
                                   "mining": mine_public(fresh)})

        if path == "/api/campaigns":
            # 2026-12-28 জয়ের সিদ্ধান্ত: user task/campaign তৈরি করতে পারবে না,
            # শুধু admin task add করবে (admin panel থেকে)।
            if uid not in ADMIN_IDS:
                return self.send_json({"ok": False,
                    "error": "শুধু admin task add করতে পারবে"})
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
            try:
                notify_new_task(unit_reward, exclude_id=uid, title=titles.get(ctype, "নতুন task"), ttype=ctype)
            except Exception:  # noqa: BLE001 - notification fail হলেও campaign ঠিক থাকবে
                pass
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
            notified = 0
            try:
                notified = notify_new_task(reward, exclude_id=camp["owner"], title=titles.get(camp["type"], "নতুন task"), ttype=camp["type"])
            except Exception:  # noqa: BLE001
                pass
            return self.send_json({"ok": True, "notified": notified})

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
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "spin", data.get("nonce"),
                                      nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err,
                                       "need_ad": True})
            st = get_settings()
            watched = ad_watched(nofill)
            if watched:
                lo, hi = st["spin_min"], st["spin_max"]
            else:
                lo = st.get("spin_min_noad", 2)
                hi = max(lo, st.get("spin_max_noad", 8))
            prizes = sorted({lo, lo + (hi-lo)//5, lo + 2*(hi-lo)//5,
                             lo + 3*(hi-lo)//5, lo + 4*(hi-lo)//5, hi})
            weights = [35, 28, 18, 10, 6, 3][:len(prizes)]
            prize = random.choices(prizes, weights=weights)[0]
            with db() as c:
                c.execute("UPDATE users SET last_spin=? WHERE id=?", (today, uid))
            credit(uid, prize, "লাকি স্পিন")
            return self.send_json({"ok": True, "prize": prize,
                                   "ad_watched": watched,
                                   "full_max": st["spin_max"]})

        if path == "/api/spin/extra":
            # বিজ্ঞাপন দেখে extra spin: free spin-এর পর, দিনে সীমিত
            # (admin setting, default 3)। বিজ্ঞাপন দেখলে 10–40, no-fill-এ
            # 2–8। দিনের 20 rewarded limit-এ গণনা নয় (bonus-gate-এর
            # মতোই), কিন্তু Top Ad Watchers-এ গণনা হবে (ad_views)।
            today = today_str()
            st = get_settings()
            limit = int(st.get("extra_spin_daily_limit", 3))
            if user.get("last_spin") != today:
                return self.send_json({"ok": False,
                    "error": "আগে আজকের free spin করো 🎡"})
            if limit <= 0 or extra_spins_used(user, today) >= limit:
                return self.send_json({"ok": False,
                    "error": "আজকের extra spin শেষ, কাল আবার এসো 🎡"})
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "spin_extra", data.get("nonce"),
                                      nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err,
                                       "need_ad": True})
            with db() as c:
                # atomic: একসাথে দুই request এলেও limit ছাড়াবে না
                cur = c.execute(
                    "UPDATE users SET extra_spins=CASE WHEN extra_spin_day=?"
                    " THEN extra_spins+1 ELSE 1 END, extra_spin_day=?"
                    " WHERE id=? AND (extra_spin_day IS NULL"
                    " OR extra_spin_day<>? OR extra_spins<?)",
                    (today, today, uid, today, limit))
                if cur.rowcount == 0:
                    return self.send_json({"ok": False,
                        "error": "আজকের extra spin শেষ, কাল আবার এসো 🎡"})
                used = c.execute("SELECT extra_spins FROM users WHERE id=?",
                                 (uid,)).fetchone()["extra_spins"]
            watched = ad_watched(nofill)
            if watched:
                lo, hi = st["spin_min"], st["spin_max"]
            else:
                lo = st.get("spin_min_noad", 2)
                hi = max(lo, st.get("spin_max_noad", 8))
            prizes = sorted({lo, lo + (hi-lo)//5, lo + 2*(hi-lo)//5,
                             lo + 3*(hi-lo)//5, lo + 4*(hi-lo)//5, hi})
            weights = [35, 28, 18, 10, 6, 3][:len(prizes)]
            prize = random.choices(prizes, weights=weights)[0]
            credit(uid, prize, "লাকি স্পিন (extra, বিজ্ঞাপন)")
            return self.send_json({"ok": True, "prize": prize,
                                   "ad_watched": watched,
                                   "full_max": st["spin_max"],
                                   "extra_spins_used": int(used),
                                   "extra_spins_left": max(0, limit - int(used))})

        if path == "/api/daily/second":
            # দ্বিতীয় daily bonus: বিজ্ঞাপন দেখলে আবার 25 coin (streak-এর
            # 150 দ্বিতীয়বার নয়), no-fill-এ 5, দিনে একবারই। দিনের 20
            # rewarded limit-এ গণনা নয়, Top Ad Watchers-এ গণনা হবে।
            today = today_str()
            st = get_settings()
            if not st.get("second_daily_enabled", 1):
                return self.send_json({"ok": False,
                    "error": "দ্বিতীয় bonus এখন বন্ধ আছে"})
            if user["last_daily"] != today:
                return self.send_json({"ok": False,
                    "error": "আগে আজকের bonus নাও 🎁"})
            if (user.get("last_daily2") or "") == today:
                return self.send_json({"ok": False,
                    "error": "আজকের দ্বিতীয় bonus নেওয়া হয়েছে"})
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "daily2", data.get("nonce"),
                                      nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err,
                                       "need_ad": True})
            with db() as c:
                # atomic: একই দিনে দ্বিতীয়বার যেন না হয়
                cur = c.execute(
                    "UPDATE users SET last_daily2=? WHERE id=?"
                    " AND last_daily=? AND (last_daily2 IS NULL"
                    " OR last_daily2<>?)",
                    (today, uid, today, today))
                if cur.rowcount == 0:
                    return self.send_json({"ok": False,
                        "error": "আজকের দ্বিতীয় bonus নেওয়া হয়েছে"})
            watched = ad_watched(nofill)
            full_bonus = int(st.get("second_daily_bonus", 25))
            bonus = full_bonus if watched else int(
                st.get("second_daily_bonus_noad", 5))
            credit(uid, bonus, "দ্বিতীয় দৈনিক বোনাস (বিজ্ঞাপন)")
            return self.send_json({"ok": True, "bonus": bonus,
                                   "ad_watched": watched,
                                   "full_bonus": full_bonus})

        if path == "/api/streak/save":
            # 🔥 বিজ্ঞাপন দেখে streak বাঁচানো: সত্যিই বিজ্ঞাপন দেখলেই
            # last_daily গতকাল ধরা হয়, ফলে আজকের bonus নিলে streak
            # আগেরটা থেকে এগিয়ে যায়। No-fill হলে streak বাঁচে না,
            # কিন্তু আজকের bonus আগের নিয়মে নেওয়া যায়। দিনে একবার।
            today = today_str()
            if not streak_at_risk(user, today):
                return self.send_json({"ok": False,
                    "error": "এখন streak বাঁচানোর দরকার নেই 🔥"})
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "streak_save", data.get("nonce"),
                                      nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err,
                                       "need_ad": True})
            if not ad_watched(nofill):
                return self.send_json({"ok": True, "saved": False,
                    "streak": int(user.get("streak") or 0),
                    "error": "বিজ্ঞাপন নেই এখন, তাই streak বাঁচল না — "
                             "আজকের bonus নিলে streak নতুন করে শুরু হবে"})
            yesterday = (datetime.now(TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
            with db() as c:
                cur = c.execute(
                    "UPDATE users SET last_daily=?, streak_saved_day=?"
                    " WHERE id=? AND last_daily<?"
                    " AND (streak_saved_day IS NULL OR streak_saved_day<>?)",
                    (yesterday, today, uid, yesterday, today))
                if cur.rowcount == 0:
                    return self.send_json({"ok": False,
                        "error": "এখন streak বাঁচানোর দরকার নেই 🔥"})
            return self.send_json({"ok": True, "saved": True,
                                   "streak": int(user.get("streak") or 0)})

        if path == "/api/tasks/double":
            # ✖️2 বিজ্ঞাপন দেখে task-এর coin দ্বিগুণ: প্রতিটা
            # completion-এ একবারই (task_doubles PRIMARY KEY), cap
            # admin setting, nonce ছাড়া নয়, no-fill-এ দ্বিগুণ নয়।
            # দিনের 20 rewarded limit-এর বাইরে, Top Ad Watchers-এ গণনা।
            try:
                task_id = int(data.get("task_id", 0))
            except (TypeError, ValueError):
                task_id = 0
            _ok, _coins, _err = task_double_state(uid, task_id)
            if not _ok:
                return self.send_json({"ok": False, "error": _err})
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "task_double", data.get("nonce"),
                                      code=str(task_id), nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err,
                                       "need_ad": True})
            if not ad_watched(nofill):
                return self.send_json({"ok": True, "doubled": False,
                    "error": "বিজ্ঞাপন নেই এখন, তাই দ্বিগুণ হলো না — "
                             "পরে আবার চেষ্টা করো 📺"})
            # nonce consume-এর মধ্যে অবস্থা বদলালে আবার যাচাই
            _ok, _coins, _err = task_double_state(uid, task_id)
            if not _ok:
                return self.send_json({"ok": False, "error": _err})
            with db() as c:
                cur = c.execute(
                    "INSERT OR IGNORE INTO task_doubles"
                    "(user_id,task_id,coins,day,at) VALUES(?,?,?,?,?)",
                    (uid, task_id, _coins, today_str(), int(time.time())))
                if cur.rowcount == 0:
                    return self.send_json({"ok": False,
                        "error": "এই task-এর coin আগেই দ্বিগুণ করা হয়েছে"})
            credit(uid, _coins, "✖️2 টাস্কের coin দ্বিগুণ (বিজ্ঞাপন)")
            return self.send_json({"ok": True, "doubled": True,
                                   "coins": _coins})

        if path == "/api/quest/claim":
            # 🎯 Daily quest: আজ নির্দিষ্ট সংখ্যক বিজ্ঞাপন সত্যিই দেখলে
            # বোনাস, দিনে একবারই (quest_claimed_day atomic)। Quest
            # বোনাস নিজে বিজ্ঞাপন গণনায় আসে না।
            today = today_str()
            st = get_settings()
            if not st.get("daily_quest_enabled", 1):
                return self.send_json({"ok": False,
                    "error": "Daily quest এখন বন্ধ আছে"})
            target = max(1, int(st.get("daily_quest_ads", 5)))
            coins = int(st.get("daily_quest_coins", 100))
            progress = quest_progress(uid, today)
            if progress < target:
                return self.send_json({"ok": False, "progress": progress,
                    "target": target,
                    "error": f"আর {target - progress}টা বিজ্ঞাপন দেখলেই quest বোনাস 🎯"})
            with db() as c:
                cur = c.execute(
                    "UPDATE users SET quest_claimed_day=? WHERE id=?"
                    " AND (quest_claimed_day IS NULL OR quest_claimed_day<>?)",
                    (today, uid, today))
                if cur.rowcount == 0:
                    return self.send_json({"ok": False,
                        "error": "আজকের quest বোনাস নেওয়া হয়েছে 🎯"})
            if coins > 0:
                credit(uid, coins, "🎯 Daily quest বোনাস")
            return self.send_json({"ok": True, "coins": coins,
                                   "progress": progress, "target": target})

        if path == "/api/promo/redeem":
            code = str(data.get("code", "")).strip().upper()
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "promo", data.get("nonce"),
                                      code=code, nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err,
                                       "need_ad": True})
            with db() as c:
                promo = c.execute("SELECT * FROM promos WHERE code=? AND active=1",
                                  (code,)).fetchone()
                if not promo:
                    return self.send_json({"ok": False, "error": "কোডটা ঠিক নয়"})
                if promo["expires_at"] and promo["expires_at"] < int(time.time()):
                    return self.send_json({"ok": False, "error": "কোডের মেয়াদ শেষ"})
                if promo["used"] >= promo["max_uses"]:
                    return self.send_json({"ok": False, "error": "কোডের সীমা শেষ"})
                fresh = c.execute(
                    "INSERT OR IGNORE INTO promo_redemptions(user_id,code) VALUES(?,?)",
                    (uid, code)).rowcount
                if not fresh:
                    return self.send_json({"ok": False, "error": "এই কোড আগেই নিয়েছো"})
                c.execute("UPDATE promos SET used=used+1 WHERE code=?", (code,))
            st = get_settings()
            watched = ad_watched(nofill)
            full_coins = int(promo["coins"])
            coins = full_coins if watched else int(
                full_coins * max(0, min(100, st.get("promo_noad_pct", 50))) / 100)
            credit(uid, coins, f"প্রোমো কোড {code}")
            return self.send_json({"ok": True, "coins": coins,
                                   "ad_watched": watched,
                                   "full_coins": full_coins})

        if path == "/api/milestones/claim":
            # বিজ্ঞাপন দেখলে পুরো বোনাস, বিজ্ঞাপন না আসলে (no-fill)
            # promo-র মতোই promo_noad_pct % — daily/spin-এর একই nonce।
            nofill = bool(data.get("nofill"))
            ok, err = ad_gate_consume(uid, "milestone", data.get("nonce"),
                                      nofill=nofill)
            if not ok:
                return self.send_json({"ok": False, "error": err,
                                       "need_ad": True})
            with db() as c:
                refs = c.execute("SELECT COUNT(*) AS n FROM users WHERE referrer=?",
                                 (uid,)).fetchone()["n"]
                claimed = {r["milestone"] for r in c.execute(
                    "SELECT milestone FROM milestone_claims WHERE user_id=?", (uid,))}
                full_total = 0
                milestones = {int(a): int(b) for a, b in get_settings()["milestones"]}
                for need, bonus in sorted(milestones.items()):
                    if refs >= need and need not in claimed:
                        c.execute("INSERT INTO milestone_claims(user_id,milestone)"
                                  " VALUES(?,?)", (uid, need))
                        full_total += bonus
            st = get_settings()
            watched = ad_watched(nofill)
            total = full_total if watched else int(
                full_total * max(0, min(100, st.get("promo_noad_pct", 50))) / 100)
            if total:
                credit(uid, total, "ইনভাইট মাইলস্টোন বোনাস")
            return self.send_json({"ok": True, "refs": refs, "bonus": total,
                                   "full_bonus": full_total,
                                   "ad_watched": watched,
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

        if path == "/api/wallet/save":
            provider = str(data.get("provider", "")).strip()
            network = str(data.get("network", "")).strip()
            address = str(data.get("address", "")).strip()
            if provider not in WALLET_PROVIDERS:
                return self.send_json({"ok": False,
                    "error": "Please choose a wallet (Binance, Bybit, OKX, KuCoin, MEXC, Bitget, Trust Wallet or MetaMask)."})
            if network not in WALLET_NETWORKS:
                return self.send_json({"ok": False,
                    "error": "Please choose a network: USDT (BEP20), USDT (TRC20) or USDT (TON)."})
            if not valid_wallet_address(network, address):
                return self.send_json({"ok": False,
                    "error": f"This does not look like a valid {network} address. Please check and try again."})
            with db() as c:
                c.execute(
                    "UPDATE users SET wallet_provider=?, wallet_network=?,"
                    " wallet_address=?, wallet_saved_at=? WHERE id=?",
                    (provider, network, address, int(time.time()), uid))
            return self.send_json({"ok": True, "wallet": {
                "provider": provider, "network": network,
                "address": address, "saved": True}})

        if path == "/api/sell":
            st = get_settings()
            _swap_at = int(st.get("swap_open_at") or 0)
            if _swap_at and int(time.time()) < _swap_at:
                _days = (_swap_at - int(time.time()) + 86399) // 86400
                return self.send_json({"ok": False, "swap_open_at": _swap_at,
                    "error": f"Swap এখনো খোলেনি — আর {_days} দিন বাকি ⏳"})
            if not st.get("sell_enabled", 1):
                return self.send_json({"ok": False,
                    "error": "Swap is currently closed. Please try again later."})
            _price = estimated_price(st)["price_usd"]
            rate = max(1, int(round(1.0 / _price))) if _price else 7500
            min_coins = max(0, int(st.get("sell_min_coins", 0)))
            try:
                coins = int(data.get("coins", 0))
            except (TypeError, ValueError):
                coins = 0
            if coins <= 0 or coins < min_coins:
                return self.send_json({"ok": False,
                    "error": (f"Minimum swap is {min_coins:,} Joy Coin."
                              if min_coins > 0 else
                              "Enter how many Joy Coin to swap.")})
            usd_cents = int(round(coins * _price * 100))
            if usd_cents <= 0:
                return self.send_json({"ok": False,
                    "error": "Amount is too small."})
            now = int(time.time())
            with db() as c:
                row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
                row = dict(row) if row else None
                if not row or not row.get("wallet_address"):
                    return self.send_json({"ok": False,
                        "error": "Please save your payout wallet first."})
                provider = row.get("wallet_provider") or ""
                network = row.get("wallet_network") or ""
                address = row.get("wallet_address") or ""
                if not valid_wallet_address(network, address):
                    return self.send_json({"ok": False,
                        "error": "Your saved wallet address looks invalid. Please save it again."})
                # কয়েন hold: একই UPDATE-এ ব্যালান্স যাচাই + কাটা (race-safe)
                cur = c.execute(
                    "UPDATE users SET balance=balance-?, spent=spent+?"
                    " WHERE id=? AND balance>=?",
                    (coins, coins, uid, coins))
                if cur.rowcount == 0:
                    return self.send_json({"ok": False,
                        "error": "Not enough Joy Coin balance."})
                sale_id = c.execute(
                    "INSERT INTO coin_sales(user_id,coins,usd_cents,rate,"
                    "provider,network,address,status,created)"
                    " VALUES(?,?,?,?,?,?,?,'pending',?)",
                    (uid, coins, usd_cents, rate, provider, network,
                     address, now)).lastrowid
                c.execute(
                    "INSERT INTO history(user_id,text,amount,at,type)"
                    " VALUES(?,?,?,?,?)",
                    (uid, f"🔄 Swap request #{sale_id} (hold)",
                     -coins, now, "sell"))
                balance = c.execute("SELECT balance FROM users WHERE id=?",
                                    (uid,)).fetchone()["balance"]
            if admin_id() and admin_id() != uid:
                tg_api("sendMessage", {"chat_id": admin_id(), "text":
                    f"💸 নতুন উত্তোলনের আবেদন #{sale_id}\n"
                    f"ইউজার: {user.get('name') or ''} (ID {uid})\n"
                    f"কয়েন: 🪙 {coins:,} = ${usd_cents/100:.2f}\n"
                    f"ওয়ালেট: {provider} · {network}\n{address}\n"
                    f"অ্যাডমিন প্যানেল থেকে Paid / ফেরত দাও।"})
            return self.send_json({"ok": True, "sale_id": sale_id,
                                   "coins": coins, "usd": usd_cents / 100,
                                   "balance": balance, "status": "pending"})

        if uid in ADMIN_IDS and path.startswith("/api/admin/"):
            if path == "/api/admin/settings":
                try:
                    return self.send_json(
                        {"ok": True, "settings": save_settings(data)})
                except Exception:
                    return self.send_json(
                        {"ok": False,
                         "error": "সেটিংস সেভ হয়নি, আবার চেষ্টা করো — "
                                  "আগের সেটিংস মুছেনি"}, 503)
            if path == "/api/admin/campaign":
                return self.admin_campaign(data)
            if path == "/api/admin/task":
                return self.admin_task(data)
            if path == "/api/admin/giveaway":
                return self.admin_giveaway(data)
            if path == "/api/admin/sale":
                sale_id = int(data.get("sale_id", 0))
                action = str(data.get("action", ""))
                if action not in ("paid", "reject"):
                    return self.send_json({"ok": False, "error": "action দাও: paid / reject"})
                now = int(time.time())
                with db() as c:
                    sale = c.execute(
                        "SELECT * FROM coin_sales WHERE id=? AND status='pending'",
                        (sale_id,)).fetchone()
                    if not sale:
                        return self.send_json({"ok": False,
                            "error": "pending আবেদন নেই (আগেই সিদ্ধান্ত হয়েছে?)"}, 404)
                    sale = dict(sale)
                    new_status = "paid" if action == "paid" else "rejected"
                    cur = c.execute(
                        "UPDATE coin_sales SET status=?, decided_at=?"
                        " WHERE id=? AND status='pending'",
                        (new_status, now, sale_id))
                    if cur.rowcount == 0:
                        return self.send_json({"ok": False,
                            "error": "pending আবেদন নেই"}, 404)
                    if action == "reject":
                        # hold করা কয়েন পুরোটা ফেরত
                        c.execute(
                            "UPDATE users SET balance=balance+?, spent=spent-?"
                            " WHERE id=?",
                            (sale["coins"], sale["coins"], sale["user_id"]))
                        c.execute(
                            "INSERT INTO history(user_id,text,amount,at,type)"
                            " VALUES(?,?,?,?,?)",
                            (sale["user_id"],
                             f"↩️ Withdrawal request #{sale_id} refunded",
                             sale["coins"], now, "sell"))
                    else:
                        c.execute(
                            "INSERT INTO history(user_id,text,amount,at,type)"
                            " VALUES(?,?,?,?,?)",
                            (sale["user_id"],
                             f"✅ Withdrawal request #{sale_id} paid "
                             f"(${sale['usd_cents']/100:.2f})",
                             0, now, "sell"))
                if action == "paid":
                    tg_api("sendMessage", {"chat_id": sale["user_id"], "text":
                        f"✅ Your withdrawal request #{sale_id} is paid!\n"
                        f"🪙 {sale['coins']:,} Joy Coin = ${sale['usd_cents']/100:.2f}\n"
                        f"Sent to your {sale['provider']} · {sale['network']} wallet:\n"
                        f"{sale['address']}"})
                else:
                    tg_api("sendMessage", {"chat_id": sale["user_id"], "text":
                        f"↩️ Your withdrawal request #{sale_id} was not accepted.\n"
                        f"🪙 {sale['coins']:,} Joy Coin has been returned to your balance."})
                return self.send_json({"ok": True, "sale_id": sale_id,
                                       "status": new_status})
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
            if path == "/api/admin/transfer-all":
                # সব user-কে একসাথে: admin balance থেকেই যাবে (একজনের
                # transfer-এর একই নিয়ম), banned ও admin-রা বাদ।
                try:
                    amount = int(data.get("amount", 0))
                except (TypeError, ValueError):
                    amount = 0
                key = str(data.get("idempotency_key", "")).strip()
                if amount <= 0 or amount > 1000000:
                    return self.send_json({"ok": False,
                        "error": "প্রতি ইউজার কত কয়েন, ঠিক করে দাও"})
                if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", key):
                    return self.send_json({"ok": False,
                        "error": "আবার চেষ্টা করো"})
                exclude = sorted(ADMIN_IDS | {uid})
                marks = ",".join("?" * len(exclude))
                now = int(time.time())
                result, recipients = None, []
                try:
                    with db() as c:
                        prev = c.execute(
                            "SELECT * FROM admin_transfers"
                            " WHERE idempotency_key=?", (key,)).fetchone()
                        if prev:
                            result = {"ok": True, "duplicate": True,
                                      "recipients": prev["recipients"],
                                      "amount_each": int(prev["amount_each"]),
                                      "total": int(prev["total"])}
                        else:
                            recipients = [r["id"] for r in c.execute(
                                "SELECT id FROM users WHERE banned=0"
                                f" AND id NOT IN ({marks}) ORDER BY id",
                                tuple(exclude))]
                            if not recipients:
                                result = {"ok": False,
                                          "error": "পাঠানোর মতো ইউজার নেই"}
                            else:
                                total = amount * len(recipients)
                                cur = c.execute(
                                    "UPDATE users SET balance=balance-?,"
                                    " spent=spent+? WHERE id=?"
                                    " AND balance>=?",
                                    (total, total, uid, total))
                                if cur.rowcount == 0:
                                    bal = c.execute(
                                        "SELECT balance FROM users"
                                        " WHERE id=?", (uid,)).fetchone()
                                    have = int(bal["balance"]) if bal else 0
                                    result = {"ok": False,
                                        "error": "অ্যাডমিন ব্যালান্সে যথেষ্ট"
                                                 f" কয়েন নেই — লাগবে"
                                                 f" 🪙 {total:,}, আছে"
                                                 f" 🪙 {have:,}",
                                        "needed": total, "balance": have}
                                else:
                                    c.execute(
                                        "UPDATE users SET"
                                        " balance=balance+?, earned=earned+?"
                                        " WHERE banned=0"
                                        f" AND id NOT IN ({marks})",
                                        (amount, amount, *exclude))
                                    c.execute(
                                        "INSERT INTO history(user_id,text,"
                                        "amount,at,type) SELECT id,?,?,?,"
                                        "'admin_transfer_all' FROM users"
                                        " WHERE banned=0"
                                        f" AND id NOT IN ({marks})",
                                        ("অ্যাডমিন থেকে ট্রান্সফার (সবাইকে)",
                                         amount, now, *exclude))
                                    c.execute(
                                        "INSERT INTO history(user_id,text,"
                                        "amount,at,type) VALUES(?,?,?,?,?)",
                                        (uid, "সব ইউজারকে ট্রান্সফার"
                                              f" ({len(recipients)} জন"
                                              f" × {amount})",
                                         -total, now, "admin_transfer_all"))
                                    c.execute(
                                        "INSERT INTO admin_transfers"
                                        "(idempotency_key,admin_id,"
                                        "amount_each,recipients,total,at)"
                                        " VALUES(?,?,?,?,?,?)",
                                        (key, uid, amount, len(recipients),
                                         total, now))
                                    result = {"ok": True,
                                              "recipients": len(recipients),
                                              "amount_each": amount,
                                              "total": total}
                except Exception:
                    # একই key একসাথে দুইবার এলে একটা transaction rollback
                    # হবে; আগেরটা হয়ে থাকলে duplicate হিসেবে জানাও।
                    with db() as c:
                        prev = c.execute(
                            "SELECT * FROM admin_transfers"
                            " WHERE idempotency_key=?", (key,)).fetchone()
                    if not prev:
                        raise
                    return self.send_json({"ok": True, "duplicate": True,
                        "recipients": prev["recipients"],
                        "amount_each": int(prev["amount_each"]),
                        "total": int(prev["total"])})
                if not result.get("ok") or result.get("duplicate"):
                    return self.send_json(result)
                result["notified"] = sum(
                    1 for i in recipients
                    if tg_api("sendMessage", {"chat_id": i, "text":
                        f"🎁 অ্যাডমিন তোমাকে 🪙 {amount} কয়েন"
                        " পাঠিয়েছে!"}).get("ok"))
                return self.send_json(result)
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
            if path == "/api/admin/daily-code":
                # 🎟️ দৈনিক code: এখনই নতুন code বানিয়ে channel-এ পোস্ট
                action = data.get("action", "post_now")
                if action == "post_now":
                    info = ensure_daily_code(force=True, manual_new=True)
                    if not info:
                        return self.send_json({"ok": False,
                            "error": "দৈনিক code বন্ধ আছে"})
                    info = dict(info); info["ok"] = bool(info.get("posted"))
                    if not info["ok"]:
                        info["error"] = "পোস্ট হয়নি: " + str(info.get("error", ""))
                    return self.send_json(info)
                return self.send_json({"ok": False, "error": "অজানা action"})
            if path == "/api/admin/daily-msg":
                # 💌 দৈনিক মেসেজ: test শুধু admin-এর কাছেই যাবে
                action = data.get("action", "test")
                if action == "test":
                    st = get_settings()
                    slots = _daily_msg_slots(st)
                    slot = max(0, min(len(slots) - 1,
                                      int(data.get("slot", len(slots) - 1))))
                    me = dict(user)
                    ok = _send_daily_msg(me, slot, st)
                    return self.send_json({"ok": ok, "slot": slot,
                        "error": "" if ok else "test মেসেজ যায়নি"})
                return self.send_json({"ok": False, "error": "অজানা action"})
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
                task_id_new = cur.lastrowid
        if action == "create":
            try:
                notify_new_task(reward, title=title, ttype=ttype)
            except Exception:  # noqa: BLE001
                pass
            return self.send_json({"ok": True, "task_id": task_id_new})
        with db() as c:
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

    def admin_giveaway(self, data):
        """অ্যাডমিন: giveaway ভোট তৈরি/প্রার্থী/পোস্ট/ভোট adjust/ফলাফল।"""
        action = str(data.get("action", ""))
        gid = int(data.get("giveaway_id", 0) or 0)
        now = int(time.time())
        if action == "create":
            title = str(data.get("title", "")).strip()[:120] or "Giveaway"
            prize = str(data.get("prize", "")).strip()[:80] or "200 ⭐ Stars"
            ends = int(data.get("ends_at", 0) or 0)
            if ends and ends < now:
                return self.send_json({"ok": False, "error": "শেষের সময় অতীতে দেওয়া যাবে না"})
            with db() as c:
                cur = c.execute(
                    "INSERT INTO giveaways(title,prize,ends_at,status,channel,"
                    "is_demo,created) VALUES(?,?,?,'draft',?,0,?)",
                    (title, prize, ends, gate_channel(), now))
                return self.send_json({"ok": True, "giveaway_id": cur.lastrowid})
        g, cands = ga_load(gid) if gid else (None, [])
        if not g:
            return self.send_json({"ok": False, "error": "giveaway পাওয়া যায়নি"}, 404)
        if action == "add_candidates":
            names = []
            for part in re.split(r"[\s,]+", str(data.get("usernames", ""))):
                u = ga_clean_username(part)
                if len(u) >= 3 and u not in names:
                    names.append(u)
            if not names:
                return self.send_json({"ok": False, "error": "username দাও (যেমন @name)"})
            if len(cands) + len(names) > 40:
                return self.send_json({"ok": False, "error": "সর্বোচ্চ ৪০ জন প্রার্থী"})
            with db() as c:
                for u in names:
                    c.execute("INSERT INTO giveaway_candidates"
                              "(giveaway_id,username) VALUES(?,?)"
                              " ON CONFLICT (giveaway_id, username) DO NOTHING",
                              (gid, u))
            if g.get("message_id"):
                ga_refresh_post(gid, force=True)
            return self.send_json({"ok": True, "added": names})
        if action == "remove_candidate":
            cid = int(data.get("candidate_id", 0) or 0)
            with db() as c:
                c.execute("DELETE FROM giveaway_votes WHERE candidate_id=?", (cid,))
                c.execute("DELETE FROM giveaway_candidates WHERE id=? AND giveaway_id=?",
                          (cid, gid))
            if g.get("message_id"):
                ga_refresh_post(gid, force=True)
            return self.send_json({"ok": True})
        if action in ("open", "close"):
            with db() as c:
                c.execute("UPDATE giveaways SET status=? WHERE id=?",
                          ("open" if action == "open" else "closed", gid))
            return self.send_json({"ok": True, "status": action})
        if action == "edit":
            title = str(data.get("title", g["title"])).strip()[:120] or g["title"]
            prize = str(data.get("prize", g["prize"])).strip()[:80] or g["prize"]
            ends = int(data.get("ends_at", g["ends_at"]) or 0)
            with db() as c:
                c.execute("UPDATE giveaways SET title=?,prize=?,ends_at=? WHERE id=?",
                          (title, prize, ends, gid))
            if g.get("message_id"):
                ga_refresh_post(gid, force=True)
            return self.send_json({"ok": True})
        if action == "post":
            with db() as c:
                c.execute("UPDATE giveaways SET status='open' WHERE id=?", (gid,))
            ok, info = ga_publish(gid)
            return self.send_json({"ok": ok,
                                   "link": info if ok else "",
                                   "error": "" if ok else info})
        if action == "adjust":
            cid = int(data.get("candidate_id", 0) or 0)
            delta = int(data.get("delta", 0) or 0)
            reason = str(data.get("reason", "")).strip()[:200]
            if not cid or not delta or abs(delta) > 100000:
                return self.send_json({"ok": False, "error": "candidate আর delta দাও"})
            with db() as c:
                row = c.execute("SELECT id FROM giveaway_candidates"
                                " WHERE id=? AND giveaway_id=?",
                                (cid, gid)).fetchone()
                if not row:
                    return self.send_json({"ok": False, "error": "প্রার্থী পাওয়া যায়নি"})
                c.execute("UPDATE giveaway_candidates SET adjust=adjust+?"
                          " WHERE id=?", (delta, cid))
                c.execute("INSERT INTO giveaway_adjust_log(giveaway_id,"
                          "candidate_id,delta,reason,at) VALUES(?,?,?,?,?)",
                          (gid, cid, delta, reason, now))
            ga_refresh_post(gid, force=True)
            return self.send_json({"ok": True})
        if action == "result_post":
            with db() as c:
                c.execute("UPDATE giveaways SET status='closed' WHERE id=?", (gid,))
            g, cands = ga_load(gid)
            res = tg_api("sendMessage",
                         {"chat_id": "@" + (g["channel"] or "joygramofficial"),
                          "text": ga_result_text(g, cands), "parse_mode": "HTML"})
            if not res.get("ok"):
                return self.send_json({"ok": False,
                    "error": str(res.get("description") or "পোস্ট হয়নি")[:200]})
            mid = (res.get("result") or {}).get("message_id")
            return self.send_json({"ok": True,
                "link": "https://t.me/%s/%d" % (g["channel"], mid)})
        if action == "delete":
            if g.get("message_id"):
                tg_api("deleteMessage",
                       {"chat_id": "@" + (g["channel"] or "joygramofficial"),
                        "message_id": int(g["message_id"])})
            with db() as c:
                c.execute("DELETE FROM giveaway_votes WHERE giveaway_id=?", (gid,))
                c.execute("DELETE FROM giveaway_adjust_log WHERE giveaway_id=?", (gid,))
                c.execute("DELETE FROM giveaway_candidates WHERE giveaway_id=?", (gid,))
                c.execute("DELETE FROM giveaways WHERE id=?", (gid,))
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
        if update.get("callback_query"):
            ga_handle_vote(update["callback_query"])
            return self.send_json({"ok": True})
        # কেউ চ্যানেল/গ্রুপ ছাড়লে Telegram সঙ্গে সঙ্গে জানায় (বট অ্যাডমিন থাকলে)
        cm = update.get("chat_member") or {}
        if cm:
            new = cm.get("new_chat_member") or {}
            _chat = cm.get("chat") or {}
            _uid = (new.get("user") or {}).get("id")
            if _uid and _chat.get("username"):
                # join/leave সঙ্গে সঙ্গে DB-তে — gate check প্রায় তাৎক্ষণিক
                gate_member_save(_chat["username"], _uid, new.get("status"))
            if (new.get("status") in ("left", "kicked")
                    or (new.get("status") == "restricted"
                        and new.get("is_member") is False)):
                uid = (new.get("user") or {}).get("id")
                chat = cm.get("chat") or {}
                # channel ছাড়লে ওই channel-এর চলমান ভোট থেকে তার
                # ভোট মুছে যাবে (জয়ের নিয়ম 2026-12-27)
                if uid and chat.get("username"):
                    try:
                        ga_remove_votes_on_leave(chat["username"], uid)
                    except Exception:  # noqa: BLE001 - webhook আটকাবে না
                        pass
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
        msg = update.get("message") or update.get("edited_message") or {}
        # edit করা private message আবার process নয়; group comment-এর edit
        # নিচে moderation-এ যাবে
        if update.get("edited_message") and \
                (msg.get("chat") or {}).get("type") not in ("group", "supergroup"):
            return self.send_json({"ok": True})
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
        # comment/group moderation — vote/callback আলাদা, এতে হাত পড়ে না
        if (msg.get("chat") or {}).get("type") in ("group", "supergroup"):
            try:
                mod_handle_group_message(msg)
            except Exception:  # noqa: BLE001 - webhook আটকাবে না
                pass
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
                    "web_app": {"url": PUBLIC_URL.split("?")[0].rstrip("/") + "/?v=20261229b"}}})
            user, _ = get_or_create_user(frm)
            if text.startswith("/admin"):
                if user["id"] in ADMIN_IDS:
                    payload = {"chat_id": chat_id,
                               "text": "🛠 তুমি অ্যাডমিন — প্যানেল খোলো:"}
                    if PUBLIC_URL:
                        payload["reply_markup"] = {"inline_keyboard": [[
                            {"text": "🛠 অ্যাডমিন প্যানেল",
                             "web_app": {"url": PUBLIC_URL + "/?admin=1&v=20261228h"}}]]}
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
                _st = get_settings()
                _gate = gate_status(user["id"])
                if _gate["blocked"]:
                    _ch = _gate["channel"]
                    _lang = str(frm.get("language_code") or "")
                    if _lang.startswith("bn"):
                        _txt = ("📢 আগে আমাদের channel-এ join করো!\n\n"
                                f"JoyGram-এর সব খবর, অফার আর বোনাসের খবর পেতে "
                                f"@{_ch} channel-এ join থাকতে হবে।\n"
                                "Join না করলে app খুলবে না।\n\n"
                                "👇 নিচের বাটনে channel-এ join করে তারপর app খোলো।")
                        _join_lbl, _app_lbl = "📢 Channel-এ join করো", "🚀 অ্যাপ খোলো"
                    else:
                        _txt = ("📢 Please join our channel first!\n\n"
                                f"Join @{_ch} to get all JoyGram news, offers "
                                "and bonus updates.\n"
                                "The app won't open until you join.\n\n"
                                "👇 Join the channel below, then open the app.")
                        _join_lbl, _app_lbl = "📢 Join the channel", "🚀 Open App"
                    _kb = [[{"text": _join_lbl,
                             "url": f"https://t.me/{_ch}"}]]
                    if PUBLIC_URL:
                        _kb.append([{"text": _app_lbl,
                                     "web_app": {"url": PUBLIC_URL.split("?")[0].rstrip("/") + "/?v=20261229b"}}])
                    tg_api("sendMessage", {"chat_id": chat_id, "text": _txt,
                                           "reply_markup": {"inline_keyboard": _kb}})
                    return self.send_json({"ok": True})
                payload = {"chat_id": chat_id,
                           "text": "👋 JoyGram-এ স্বাগতম!\n\n"
                                   "🎁 Tap mining করে Joy Coin আয় করো\n"
                                   "📺 বিজ্ঞাপন দেখলেও কয়েন\n"
                                   f"👥 বন্ধুকে ডাকলে দুজনেই {_st['ref_join_bonus']} কয়েন বোনাস\n"
                                   "♾️ Unlimited mining — swap-এর দিন সব কয়েন swap, live Swap rate app-এ দেখা যাবে\n"
                                   "⛏️ Tap mining করে coin জমাও, ad দেখলে 2× boost\n\n"
                                   "নিচের বাটনে চাপ দিয়ে শুরু করো 👇"}
                if PUBLIC_URL:
                    payload["reply_markup"] = {"inline_keyboard": [[
                        {"text": "🚀 অ্যাপ খোলো",
                         "web_app": {"url": PUBLIC_URL.split("?")[0].rstrip("/") + "/?v=20261229b"}}]]}
                tg_api("sendMessage", payload)
        return self.send_json({"ok": True})


def setup_bot():
    if not BOT_TOKEN:
        print("BOT_TOKEN নেই — শুধু API ডেমো মোডে চলছে")
        return
    me = tg_api("getMe")
    print("Bot:", me.get("result", {}).get("username") or me)
    _st2 = get_settings()
    _rate = max(1, int(_st2.get("sell_coins_per_usd", 7500)))
    _min2 = max(1, int(_st2.get("sell_min_coins", 15000)))
    tg_api("setMyDescription", {"description": "⛏️ JoyGram — Tap mining করে Joy Coin আয় করো, ad দেখলে 2× boost, বন্ধুকে ডাকলে দুজনেই ২০০ বোনাস। Swap খুলবে ৬০ দিন পর, countdown app-এই দেখা যাবে!"})
    tg_api("setMyShortDescription", {"short_description": "⛏️ Tap mining · Joy Coin · Swap countdown"})
    tg_api("setMyCommands", {"commands": [
        {"command": "start", "description": "অ্যাপ শুরু করো"},
        {"command": "app", "description": "Mini App খোলো"},
        {"command": "balance", "description": "ব্যালান্স দেখো"},
        {"command": "help", "description": "সাহায্য"},
        {"command": "admin", "description": "অ্যাডমিন প্যানেল (শুধু মালিক)"},
    ]})
    _menu = None
    if PUBLIC_URL:
        _menu = tg_api("setChatMenuButton", {"menu_button": {
            "type": "web_app", "text": "Open App",
            "web_app": {"url": PUBLIC_URL.split("?")[0].rstrip("/") + "/?v=20261229b"}}})
        res = tg_api("setWebhook", {"url": f"{PUBLIC_URL}/webhook/{WEBHOOK_SECRET}",
                                    "allowed_updates": ["message", "edited_message", "chat_member",
                                                        "pre_checkout_query",
                                                        "callback_query"]})
        print("Webhook:", res.get("ok"), res.get("description", ""))
    _cur = tg_api("getChatMenuButton", {})
    return {"menu_set_ok": bool(_menu and _menu.get("ok")),
            "menu_button": (_cur or {}).get("result")}
