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
    "settings_version": 17,                # মাইগ্রেশন ভার্সন (নিচে get_settings)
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
    "daily_code_enabled": 0,              # জয়ের order 2026-12-30: দৈনিক code স্থায়ীভাবে বন্ধ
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
            if missing or _ver < 17:
                merged = dict(saved)
                for k in missing:
                    merged[k] = json.loads(json.dumps(DEFAULT_SETTINGS[k]))
                # জয়ের order 2026-12-29: ads বেশি, বিরক্ত লাগে —
                # পুরনো default schedule থাকলেই হালকা নতুনটা; admin
                # নিজে অন্য মান বসিয়ে থাকলে সেটা অক্ষত।
                if _ver < 16 and saved.get("auto_inter_schedule_sec") == [10, 50, 100, 200, 500, 700]:
                    merged["auto_inter_schedule_sec"] = [30, 120, 300, 600]
                    data["auto_inter_schedule_sec"] = [30, 120, 300, 600]
                # জয়ের order 2026-12-30: দৈনিক code post বন্ধ —
                # শুধু এই একটা key ০ হয়, বাকি admin setting অক্ষত।
                if _ver < 17:
                    merged["daily_code_enabled"] = 0
                    data["daily_code_enabled"] = 0
                merged["settings_version"] = 17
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
    # জয়ের order 2026-12-30 ("কোড যায় এটা বন্ধ করতে"): দৈনিক code
    # আর কখনো পোস্ট হবে না — cron/periodic/catch-up/admin বাটন,
    # কোনো পথেই নয়। আবার চালু করতে হলে এই guard তুলতে হবে।
    return None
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
FREEOPP_LAUNCH = [('welcome', '🌍 Welcome to Free Opportunities Daily! 🎉\n\nEverything you need, every day — in one place!\n\n🎓 Scholarships & study\n💰 Money & online income\n💻 Jobs & AI tools\n📚 Free courses with certificates\n🗣️ Daily English words\n📰 World news & amazing facts\n⚽ Sports | ❤️ Health tips\n⚠️ Scam alerts — never pay anyone\n🧠 Daily quiz\n\n✅ Verified only. No fake news.\n📌 Turn on notifications so you never miss anything!\n👇 Share this channel with a friend who needs a chance.', {'type': 'video', 'url': 'https://joygram-official.vercel.app/api/health?setup=freeopp_video&name=welcome.mp4'}), ('1.1', "🎓 FULL SCHOLARSHIP — HUNGARY 🇭🇺\n\nStipendium Hungaricum 2027/28 is OPEN!\n✅ Tuition FREE\n✅ Dormitory or housing money\n✅ Monthly stipend + medical cover\n✅ Bachelor's, Master's & PhD\n\n⏰ Deadline: 1 February 2027, 2 PM CET\n⚠️ You must also apply through your own country's partner — check its date, it can be earlier.\n💸 Applying is FREE. Never pay an agent.\n\n🔗 Apply: https://apply.stipendiumhungaricum.hu\n📷 Budapest Parliament — Wikimedia Commons (CC0)", {'type': 'photo', 'url': 'https://joygram-official.vercel.app/api/health?setup=freeopp_photo&name=budapest.jpg'}), ('1.2', '📚 FREE CERTIFICATE — AI COURSE 🤖\n\nCareer Essentials in Generative AI\nby Microsoft + LinkedIn\n✅ 100% FREE through 2027\n✅ About 4 hours, beginner friendly\n✅ Pass the final exam → get your certificate\n\nPerfect first certificate for your CV!\n🔗 Start FREE: https://opportunity.linkedin.com/skills-for-in-demand-jobs\n(find "Career Essentials in Generative AI" under AI — if it asks for payment, open it from this free page)\n📷 Photo: Keira Burton / Pexels', {'type': 'photo', 'url': 'https://joygram-official.vercel.app/api/health?setup=freeopp_photo&name=students.jpg'}), ('1.3', '🗣️ DAILY ENGLISH — 5 WORDS\n\n1. Opportunity = a good chance\n   "This scholarship is a big opportunity."\n2. Deadline = last date\n   "The deadline is 1 February."\n3. Apply = ask officially\n   "I will apply today."\n4. Free = no money needed\n   "The course is free."\n5. Future = time ahead\n   "I am building my future."\n\n💬 Write one sentence with "opportunity" in the comments!', {'type': 'video', 'url': 'https://joygram-official.vercel.app/api/health?setup=freeopp_video&name=english.mp4'}), ('trends-2026-12-29', '⚽ TRENDING TODAY — CRICKET 🏏\n\nSouth Africa vs England, 2nd Test (Centurion):\n🇿🇦 South Africa 405/9 — lead by 385 runs\n⭐ David Bedingham smashed 182 runs!\n🏴\U000d0067\U000d0062\U000d0065\U000d006e\U000d0067\U000d007f England must chase a record total to win.\n\nCan England do it? Tell us in the comments! 👇\n📰 Source: Reuters\n🔗 Read: https://www.straitstimes.com/sport/bedingham-ton-puts-south-africa-180-runs-ahead-of-england', {'type': 'video', 'url': 'https://joygram-official.vercel.app/api/health?setup=freeopp_video&name=cricket.mp4'})]
FREEOPP_QUEUE = [('trends-2026-12-29-football', "⚽ TRENDING TODAY — MANCHESTER UNITED 🔴\n\nWhy is everyone searching this? Man United vs Nottingham Forest was the No.1 Google search in Bangladesh today (50,000+ searches)!\n\n✅ Manchester United 2-0 Nottingham Forest\n⚽ Tielemans 47' + Rashford 51'\n⭐ Rashford's first United goal in over 2 years!\n📈 United climb out of the relegation zone to 17th.\n\nCan United stay up this season? Tell us below! 👇\n🔗 Read: https://www.aljazeera.com/sports/2026/12/27/manchester-united-beat-nottingham-forest-2-0-to-move-out-of-relegation-zone\n📷 Football in Manchester — Mylo Kaye / Pexels (free licence)", {'type': 'photo', 'url': 'https://images.pexels.com/photos/17779075/pexels-photo-17779075.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('2.1', "🎓 FULL SCHOLARSHIP — TÜRKİYE 🇹🇷\n\nTürkiye Bursları 2027 opens soon!\n✅ Tuition FREE + monthly stipend\n✅ Accommodation + health insurance\n✅ Flight ticket + 1 year Turkish language course\n✅ Bachelor's, Master's & PhD\n\n📅 Apply: 10 January – 20 February 2027\n💸 Application is FREE, online only.\n⚠️ No agent can guarantee a place. Apply yourself.\n🔗 Apply: https://www.turkiyeburslari.gov.tr\n📷 Istanbul, Türkiye — Pexels (free licence)", {'type': 'photo', 'url': 'https://images.pexels.com/photos/1549326/pexels-photo-1549326.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('trends-2026-12-30-bcs', '💼 BIG JOB NEWS — BANGLADESH 🇧🇩\n\nWhy is everyone searching this? "52nd BCS circular" is trending in Bangladesh after the official notice came out on 29 December.\n\n✅ 700 officer posts: 400 Administration + 300 Police\n📅 Apply online: 10 January – 31 January 2027\n🎓 Need a 4-year bachelor\'s or master\'s degree\n🎂 Age 21–32 on 1 December 2026\n💸 Fee: Tk 205 (general)\n📝 MCQ exam may be in March 2027\n\nApply only on the official BPSC website (www.bpsc.gov.bd). Never pay anyone for a government job. ⚠️\n🔗 Read: https://en.prothomalo.com/amp/story/youth/employment/fpdudpk2nj\n📷 Dhaka, Bangladesh — Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/40738151/pexels-photo-40738151.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('trends-2026-12-30-everton', '⚽ TRENDING TODAY — EVERTON vs MAN CITY 🔵\n\nWhy is everyone searching this? "everton vs man city" was the No.1 Google search in Bangladesh last night (10,000+ searches)!\n\n✅ Everton 0-0 Manchester City\n🧤 City keeper Gerónimo Rulli, on his Premier League debut, made a double save\n🥅 Dewsbury-Hall hit the crossbar for Everton\n🚫 Haaland\'s shot was cleared off the line\n📊 City stay 2nd, 3 points behind leaders Arsenal (played one game more). Everton move up to 13th.\n\nDid Everton deserve to win? Tell us below! 👇\n🔗 Read: https://www.skysports.com/football/everton-vs-manchester-city/report/559617\n📷 Football stadium — Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/26694125/pexels-photo-26694125.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('trends-2026-12-30-cricket', '🏏 TRENDING TODAY — SOUTH AFRICA vs INDIA 🇿🇦🇮🇳\n\nWhy is everyone searching this? "south africa vs india" got 10,000+ searches in Bangladesh — and the series decider is TONIGHT!\n\n✅ South Africa Women 179/6 beat India Women 150/9 by 29 runs\n⭐ Marizanne Kapp: 71 runs off 39 balls\n🎯 Chloe Tryon: 5 wickets for 16 runs\n📊 Series level 1-1 — final match tonight, 30 December, 9:30 PM IST in Potchefstroom\n\nWho wins the decider tonight? Tell us below! 👇\n🔗 Read: https://iwnnews.com/story/south-africa-women-beat-india-women-29-runs-second-t20i-potchefstroom-2026\n📷 Cricket — Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/4747326/pexels-photo-4747326.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('trends-2026-12-30-snow', '❄️ SNOW WARNING — SCOTLAND, UK 🇬🇧\n\nWhy is everyone searching this? "met office snow warnings scotland" is the No.1 Google search in the UK (20,000+ searches)!\n\n⚠️ Yellow warning for snow and ice: Wednesday 03:00–23:59\n🌨️ 2–5 cm of snow above 200 m, up to 20 cm on the highest peaks\n🧊 Icy roads and pavements — travel may be delayed\n🥶 Cold-health alert from Wednesday 20:00 until New Year\'s Day 08:00\n\nIn Scotland today? Travel slowly and stay warm. 🧣\n🔗 Official: https://www.metoffice.gov.uk/about-us/news-and-media/media-centre/weather-and-climate-news/2026/snow-ice-wind-and-rain-in-uk-weather-forecast-with-warning-issued\n📷 Snowy mountains — Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/1894273/pexels-photo-1894273.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('2.2', '📚 LEARN CODING — 100% FREE 💻\n\nfreeCodeCamp gives FREE certifications:\n✅ Web development, JavaScript, Python\n✅ Learn by building real projects\n✅ Certificate after finishing projects\n✅ No payment, ever\n\nStart today, even 30 minutes a day.\n🔗 Start: https://www.freecodecamp.org\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/546819/pexels-photo-546819.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('2.3', '🧠 QUIZ TIME!\n\nWhich country gives the Stipendium Hungaricum scholarship?\nA) Germany\nB) Hungary\nC) Canada\nD) Japan\n\n👇 Vote in the poll below! Answer tomorrow.'), ('3.1', "🎓 STUDY IN EUROPE — €1,400/MONTH 🇪🇺\n\nErasmus Mundus Joint Master's:\n✅ NO tuition fee\n✅ €1,400 every month\n✅ Study in at least 2 European countries\n✅ Students from almost every country can apply\n\n⏰ Each programme has its own deadline — most close in January!\nExamples: Euroculture 15 Jan, GLODEP 31 Jan 2027.\n🔗 Catalogue: https://www.eacea.ec.europa.eu/scholarships/erasmus-mundus-catalogue_en\n📷 Photo: Pexels (free licence)", {'type': 'photo', 'url': 'https://images.pexels.com/photos/1438072/pexels-photo-1438072.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('3.2', '📚 FREE GOOGLE CERTIFICATE 🎯\n\nGoogle Skillshop certifications are FREE:\n✅ Google Ads\n✅ Google Analytics\n✅ Digital marketing skills companies want\n\nPass the free exam → certificate for your CV.\n🔗 Start: https://skillshop.withgoogle.com\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/265087/pexels-photo-265087.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('3.3', '🗣️ DAILY ENGLISH — 5 WORDS\n\n1. Scholarship = free money for study\n2. Certificate = paper that proves your skill\n3. Skill = something you can do well\n4. Practice = do again and again to improve\n5. Success = reaching your goal\n\n💬 Which word is new for you? Tell us below!\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/256541/pexels-photo-256541.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('4.1', '⏰ DEADLINE ALERT — 6 JANUARY 2027 🎓\n\nGates Cambridge Scholarship (UK) 🇬🇧\n✅ Full cost of a postgraduate degree at Cambridge\n✅ For students from outside the UK\n⏰ Some courses close 6 January 2027 — only days left!\n\nCheck your course deadline NOW on the official Cambridge site.\n💸 Never pay anyone to "secure" this scholarship.\n🔗 Official: https://www.gatescambridge.org\n📷 King\'s College, Cambridge — NataliaSz / Wikimedia Commons (CC BY 3.0)', {'type': 'photo', 'url': 'https://thumb.wikimedia.org/wikipedia/commons/thumb/7/7a/King%27s_College%2C_Cambridge%2C_England.jpg/1280px-King%27s_College%2C_Cambridge%2C_England.jpg'}), ('4.2', '🤖 FREE AI TOOL FOR STUDENTS 📖\n\nNotebookLM (Google) — FREE with a Google account:\n✅ Upload your notes/books\n✅ Ask questions, get simple answers\n✅ Make study guides, flashcards & quizzes\n✅ Listen to an Audio Overview of your notes\n\nYour personal tutor, free.\n🔗 Try it: https://notebooklm.google.com\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/4145153/pexels-photo-4145153.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('4.3', '⚠️ SCAM ALERT — READ THIS! 🚨\n\nA real scholarship NEVER asks you to pay to receive it.\n\n🚩 "Pay a processing fee" = SCAM\n🚩 "Guaranteed scholarship/visa" = SCAM\n🚩 "You won!" (but you never applied) = SCAM\n🚩 Asking bank/card/OTP details = SCAM\n\n✅ Always check the offer on the official website yourself.\n✅ Real government scholarships are FREE to apply.\n\nShare this to protect a friend. 🙏\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/6801648/pexels-photo-6801648.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('5.1', "⏰ ERASMUS DEADLINES COMING! 🎓\n\n€1,400/month + free tuition (Master's in Europe):\n🌱 SUSTAGRI (Sustainable Agriculture) — 7 January 2027\n💻 EDISS (Software Systems) — 12 January 2027\n🌍 Euroculture — 15 January 2027\n\nDon't wait for the last day — servers get slow!\nApply on each programme's official website.\n🔗 Catalogue: https://www.eacea.ec.europa.eu/scholarships/erasmus-mundus-catalogue_en\n📷 Photo: Pexels (free licence)", {'type': 'photo', 'url': 'https://images.pexels.com/photos/1454360/pexels-photo-1454360.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('5.2', '📚 FREE MARKETING CERTIFICATE 📈\n\nHubSpot Academy — FREE certifications:\n✅ Digital marketing, content, SEO, email\n✅ Short video lessons, beginner friendly\n✅ Certificate for your CV / LinkedIn\n\nCompanies hire for these skills. Start free today.\n🔗 Start: https://academy.hubspot.com\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/3184292/pexels-photo-3184292.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('5.3', '🗣️ DAILY ENGLISH — 5 WORDS\n\n1. Job = work you do for money\n2. Remote = from home, online\n3. Experience = skill from doing work\n4. Interview = meeting to get a job\n5. Honest = truthful, never cheating\n\n💬 "I want a remote job." — write your dream job below!\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/3184465/pexels-photo-3184465.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('6.1', "🎓 FULL SCHOLARSHIP — SWEDEN 🇸🇪\n\nSwedish Institute Scholarships for Global Professionals:\n✅ Master's study in Sweden\n📅 Apply to a Swedish university by 15 January 2027\n📅 Then apply to SI: 9–25 February 2027\n\nTwo steps — don't miss step 1!\n🔗 Official: https://si.se/en/apply/scholarships/swedish-institute-scholarships-for-global-professionals/\n📷 Stockholm, Sweden — Baron Z / Pexels (free licence)", {'type': 'photo', 'url': 'https://images.pexels.com/photos/17151096/pexels-photo-17151096.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('6.2', '💻 REMOTE WORK — WHERE REAL JOBS ARE\n\nBeginner-friendly remote roles: customer support,\nvirtual assistant, data entry, content moderation.\n\n✅ Real boards: We Work Remotely, Remotive, Wellfound, Upwork\n🚨 A real job NEVER asks you to pay for training/equipment.\n🚨 Interview only on Telegram/WhatsApp = danger sign.\n\nStart with one skill + a simple CV. We post CV tips every week!\n🔗 Boards: https://weworkremotely.com | https://remotive.com | https://wellfound.com\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/4050315/pexels-photo-4050315.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('6.3', "🧠 QUIZ TIME!\n\nErasmus Mundus scholarship pays how much per month?\nA) €400\nB) €900\nC) €1,400\nD) €3,000\n\n👇 Vote below! (Answer: in yesterday's post 😉)"), ('7.1', "⏰ THIS MONTH'S DEADLINES — SAVE THIS 📌\n\n🇬🇧 Gates Cambridge — 6 Jan 2027\n🌱 Erasmus SUSTAGRI — 7 Jan\n🇹🇷 Türkiye Bursları opens — 10 Jan\n💻 Erasmus EDISS — 12 Jan\n🇸🇪 Sweden university apply — 15 Jan\n🇭🇺 Stipendium Hungaricum — 1 Feb\n🇹🇷 Türkiye Bursları closes — 20 Feb\n\nWhich one are you applying for? Tell us! 👇\n🔗 Links: https://www.gatescambridge.org | https://www.turkiyeburslari.gov.tr | https://si.se | https://apply.stipendiumhungaricum.hu\n📷 Photo: Pexels (free licence)", {'type': 'photo', 'url': 'https://images.pexels.com/photos/210660/pexels-photo-210660.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('7.2', '📚 FREE AI + DATA COURSES 🤖\n\n✅ Elements of AI (University of Helsinki) — free AI basics + certificate\n✅ Kaggle Learn — free Python, SQL & machine learning + certificates\n\nNo money needed. Just start.\n🔗 Start: https://www.elementsofai.com | https://www.kaggle.com/learn\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/1181354/pexels-photo-1181354.jpeg?auto=compress&cs=tinysrgb&w=1280'}), ('7.3', '🗣️ DAILY ENGLISH — 5 WORDS\n\n1. Dream = what you hope for\n2. Plan = steps to reach a goal\n3. Brave = not afraid to try\n4. Together = with each other\n5. Thank you = words of gratitude 🙏\n\n🌍 One week together! Share this channel with one friend\nwho dreams of studying or working abroad. Together we grow.\n📷 Photo: Pexels (free licence)', {'type': 'photo', 'url': 'https://images.pexels.com/photos/267885/pexels-photo-267885.jpeg?auto=compress&cs=tinysrgb&w=1280'})]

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
# জয়ের চূড়ান্ত নিয়ম (2026-12-29): শুধু বাস্তব জায়গার আসল ছবি/video
# (free licence যাচাই করে)। AI/নিজে বানানো poster/animated media নিষেধ।
# আসল video পেলে video (audio থাকতেই হবে), না পেলে আসল ছবি,
# কিছুই না পেলে শুধু লেখা। media spec শুধু
# {"type":"photo"/"video","url":https}; পুরনো poster spec এলে বাদ।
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
    # বানানো poster নিষেধ (জয় 2026-12-29): poster spec এলে শুধু লেখা
    return None, None

def _freeopp_caption(text):
    """Telegram caption সর্বোচ্চ 1024 অক্ষর; লম্বা হলে link লাইন রেখে ছোট।"""
    if len(text) <= 1024:
        return text
    links = [l for l in text.split("\n") if "http" in l]
    keep = "\n".join(links)
    body = text[:1024 - len(keep) - 4].rstrip()
    return body + "\n" + keep if keep else text[:1024]

def _freeopp_send(pid, text, media=None, silent=False):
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
                                    "is_anonymous": True,
                                    "disable_notification": silent})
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
                   "caption": _freeopp_caption(text),
                   "disable_notification": silent}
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
                               "disable_web_page_preview": True,
                               "disable_notification": silent})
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
        p = _freeopp_send(pid, text, media, silent=True)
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
# আসল media (free licence) chunk module-এ, sound-সহ video
_FREEOPP_MEDIA_PARTS = {'welcome.mp4': ['fm0', 'fm1', 'fm2', 'fm3', 'fm4', 'fm5'], 'english.mp4': ['fm6', 'fm7', 'fm8', 'fm9', 'fm10', 'fm11', 'fm12'], 'cricket.mp4': ['fm17', 'fm18', 'fm19', 'fm20', 'fm21', 'fm22', 'fm23'], 'budapest.jpg': ['fm13', 'fm14'], 'students.jpg': ['fm15', 'fm16']}
def _freeopp_media(name):
    import importlib, sys, os
    _d = os.path.dirname(os.path.abspath(__file__))
    if _d not in sys.path:
        sys.path.insert(0, _d)
    return "".join(importlib.import_module(m).P
                   for m in _FREEOPP_MEDIA_PARTS[name])
class _LazyMedia(dict):
    def get(self, name, default=None):
        if name in _FREEOPP_MEDIA_PARTS:
            return _freeopp_media(name)
        return default
FREEOPP_VIDEOS = _LazyMedia()
FREEOPP_PHOTOS = _LazyMedia()

def freeopp_realmedia_20261229():
    """একবারই (জয় 2026-12-29): sound-সহ আসল footage/photo দিয়ে
    আজকের ৫ post update — Welcome/English/Cricket video (voice+music),
    Hungary/AI course আসল ছবি। পুরনো delete, welcome pin।"""
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_realmedia_20261229'").fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    ok, info = _freeopp_admin()
    if not ok:
        return {"ok": False, "bot_admin": False, **info}
    old_ids = {"welcome": 16, "1.1": 12, "1.2": 13, "1.3": 18,
               "trends-2026-12-29": 19}
    posts = []
    for item in FREEOPP_LAUNCH:
        pid, text = item[0], item[1]
        if pid not in old_ids:
            continue
        media = item[2] if len(item) > 2 else None
        p = _freeopp_send(pid, text, media, silent=True)
        p["old_message_id"] = old_ids[pid]
        posts.append(p)
        if pid == "welcome" and p["message_id"]:
            pin = tg_api("pinChatMessage",
                         {"chat_id": FREEOPP_CHAN,
                          "message_id": p["message_id"],
                          "disable_notification": True})
            p["pinned"] = bool(pin.get("ok"))
    deleted = []
    if len(posts) == 5 and all(p["message_id"] and p.get("media")
                               in ("video", "photo") for p in posts):
        for p in posts:
            r = tg_api("deleteMessage",
                       {"chat_id": FREEOPP_CHAN,
                        "message_id": p["old_message_id"]})
            deleted.append({"id": p["id"],
                            "old_message_id": p["old_message_id"],
                            "deleted": bool(r.get("ok")),
                            "error": None if r.get("ok")
                            else str(r.get("description"))[:200]})
    result = {"ok": len(posts) == 5
              and all(p["message_id"] and p.get("media")
                      in ("video", "photo") for p in posts)
              and len(deleted) == 5
              and all(d["deleted"] for d in deleted),
              "posts": posts, "deleted": deleted}
    if result["ok"]:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES"
                      "('freeopp_realmedia_20261229',?) "
                      "ON CONFLICT (key) DO NOTHING",
                      (json.dumps(result, ensure_ascii=False),))
    return result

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
        p = _freeopp_send(pid, text, media, silent=True)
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

def freeopp_fixaudio_20261229():
    """একবারই: 96kHz mono audio ফোনে বাজছিল না -> 48kHz stereo AAC
    video দিয়ে আজকের ৩ video post editMessageMedia (delete নয়,
    views/notification অক্ষত)। Caption হুবহু একই।"""
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_fixaudio_20261229'").fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    targets = {"welcome": (20, "welcome.mp4", 14),
               "1.3": (24, "english.mp4", 14),
               "trends-2026-12-29": (25, "cricket.mp4", 12)}
    out = []
    for item in FREEOPP_LAUNCH:
        pid, text = item[0], item[1]
        if pid not in targets:
            continue
        mid, name, dur = targets[pid]
        url = ("https://joygram-official.vercel.app/api/health"
               f"?setup=freeopp_video&name={name}&v=2")
        r = tg_api("editMessageMedia",
                   {"chat_id": FREEOPP_CHAN, "message_id": mid,
                    "media": {"type": "video", "media": url,
                              "caption": _freeopp_caption(text),
                              "supports_streaming": True,
                              "width": 432, "height": 432,
                              "duration": dur}}, timeout=60)
        out.append({"id": pid, "message_id": mid,
                    "edited": bool(r.get("ok")),
                    "error": None if r.get("ok")
                    else str(r.get("description"))[:300]})
    result = {"ok": len(out) == 3 and all(o["edited"] for o in out),
              "posts": out}
    if result["ok"]:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES"
                      "('freeopp_fixaudio_20261229',?) "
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

def freeopp_promo_20261230():
    """একবারই (জয়ের নির্দেশ 2026-12-30): Free Opportunities Daily প্রচার
    @freeapk24 + @joygramofficial + @paidappsandgiveway-এ একটা করে।
    Broadcast নয়। Meta flag-এ result থাকে, duplicate হয় না।"""
    init_db()
    with db() as c:
        done = c.execute("SELECT value FROM meta WHERE "
                         "key='freeopp_promo_20261230'").fetchone()
    if done:
        return {"ok": True, "already_done": True,
                "result": json.loads(done["value"])}
    text = ("🌍✨ FREE OPPORTUNITIES DAILY ✨🌍\n\n"
            "What is the whole world searching today?\n"
            "We find it, verify it, and post it for you — every day!\n\n"
            "🎓 Full scholarships worldwide\n"
            "📚 Free courses with certificates\n"
            "💰 Money, jobs & online income\n"
            "🤖 AI tools | 🗣️ Daily English\n"
            "📰 World news | ⚽ Sports | 🧠 Daily quiz\n"
            "⚠️ Scam alerts — never pay anyone\n\n"
            "📅 5 posts every day, from Google Trends\n"
            "✅ Verified only. No fake news.\n\n"
            "👉 Join now: https://t.me/freeopportunitiesdaily\n"
            "👇 Share it with a friend who needs a chance!")
    markup = {"inline_keyboard": [[
        {"text": "🌍 Join Free Opportunities Daily",
         "url": "https://t.me/freeopportunitiesdaily"}]]}
    posts = []
    for ch in ("freeapk24", "joygramofficial", "paidappsandgiveway"):
        r = tg_api("sendMessage", {"chat_id": "@" + ch, "text": text,
                                   "reply_markup": markup,
                                   "disable_web_page_preview": True})
        mid = ((r.get("result") or {}).get("message_id")
               if r.get("ok") else None)
        posts.append({"channel": ch,
                      "link": (f"https://t.me/{ch}/{mid}" if mid else None),
                      "error": None if mid else str(r.get("description"))[:200]})
    result = {"ok": all(p["link"] for p in posts), "posts": posts}
    if result["ok"]:
        with db() as c:
            c.execute("INSERT INTO meta(key,value) VALUES"
                      "('freeopp_promo_20261230',?) "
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
FREEOPP_TRENDS = {'2026-12-30': {'text': '💰 MONEY UPDATE — INDIA PF 🇮🇳\n\nWhy is everyone searching this? "कर्मचारी भविष्य निधि" (Employees\' Provident Fund) is trending in India with 50,000+ searches!\n\n✅ NEW: Check your PF balance and download your passbook on WhatsApp — in 10 languages\n✅ Approved: minimum PF balance may fall from 25% to 10%, so eligible members could withdraw up to 90%\n⚠️ IMPORTANT: the 90% rule is NOT active yet. It needs an official government notification. The 25% rule still applies today.\n\nNever pay anyone to "release" your PF money. Use only official EPFO channels. 🙏\n🔗 Read: https://www.cnbctv18.com/personal-finance/epfo-new-rules-in-2026-pf-withdrawal-minimum-balance-auto-settlement-7-changes-you-should-know-20060776.htm\n📷 Savings — Pexels (free licence)', 'media': {'type': 'photo', 'url': 'https://images.pexels.com/photos/12357530/pexels-photo-12357530.jpeg?auto=compress&cs=tinysrgb&w=1280'}}}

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
    """দিনে ৫ slot (07/11/15/19/23 Dhaka — সব দেশ মিলিয়ে: Asia সকাল/
    দুপুর/বিকেল/রাত, Europe/Africa সকাল-বিকেল, America সন্ধ্যা-দুপুর),
    queue থেকে একটা করে post;
    ৫টাই Google Trends থেকে (ভোরের cron সেরা ৫টা queue-র সামনে বসায়,
    তৈরি topic শুধু backup)। 2026-12-29-এ launch দিনে ৪টা content
    post হয়ে গেছে, তাই আজ শুধু 17:00 slot-এ ৫ম post; কাল থেকে ৫টাই।
    Slot পেরিয়ে গেলে পরের periodic-এ catch-up, meta guard-এ duplicate
    নয়। Queue শেষ হলে থামে।"""
    now = datetime.now(TZ)
    if now.strftime("%Y-%m-%d") < "2026-12-29":
        return
    if now.strftime("%Y-%m-%d") == "2026-12-29":
        due = [17] if now.hour >= 17 else []
    else:
        due = [h for h in (7, 11, 19, 23) if now.hour >= h]
    if now.hour >= 16 and now.strftime("%Y-%m-%d") != "2026-12-29":
        # 15:00 trends post না হলে queue fallback (launch দিনে নয় —
        # সেদিন 16:00 fallback + 17:00 slot মিলে বাড়তি post গিয়েছিল)
        init_db()
        with db() as c:
            t = c.execute("SELECT 1 AS n FROM meta WHERE key=?",
                          ("freeopp_trends_" + today_str(),)).fetchone()
        if not t:
            due = sorted(due + [15])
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
    for job in (daily_fee_job, leave_checker, weekly_payout, ad_watch_payout, daily_msg_job, flush_task_news, reminder_job, freeopp_daily_job):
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
            if _qs.get("setup", [""])[0] == "daily_code_off_20261230":
                # একবারই (জয়ের order 2026-12-30): দৈনিক code বন্ধ
                # নিশ্চিত করা + আজকের code post channel থেকে delete।
                try:
                    init_db()
                    _st = get_settings()
                    _saved = _read_saved_settings() or {}
                    if _saved.get("daily_code_enabled") != 0:
                        _saved["daily_code_enabled"] = 0
                        _write_settings_raw(_saved)
                        _st = get_settings()
                    _today = datetime.now(TZ).strftime("%Y-%m-%d")
                    with db() as c:
                        _done = c.execute("SELECT 1 AS n FROM meta WHERE key='daily_code_off_20261230'").fetchone()
                        _row = c.execute("SELECT * FROM daily_codes WHERE day=?", (_today,)).fetchone()
                    _deleted = None
                    if not _done and _row and _row["message_id"]:
                        _res = tg_api("deleteMessage", {
                            "chat_id": "@" + gate_channel(_st),
                            "message_id": int(_row["message_id"])})
                        _deleted = bool(_res.get("ok"))
                        if not _deleted:
                            _deleted = str(_res.get("description", "delete failed"))[:200]
                    if not _done:
                        with db() as c:
                            if _row:
                                c.execute("UPDATE promos SET active=0 WHERE code=?", (_row["code"],))
                            if _deleted is True or not _row or not _row["message_id"]:
                                c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('daily_code_off_20261230','1')")
                    return self.send_json({
                        "ok": True, "already_done": bool(_done),
                        "daily_code_enabled": _st.get("daily_code_enabled"),
                        "today": _today,
                        "today_message_id": int(_row["message_id"]) if _row else 0,
                        "deleted": _deleted,
                        "ad_reward_coins": _st.get("ad_reward_coins"),
                        "commission_pct": _st.get("commission_pct"),
                        "force_join_enabled": _st.get("force_join_enabled"),
                        "sell_min_coins": _st.get("sell_min_coins"),
                        "auto_inter_schedule_sec": _st.get("auto_inter_schedule_sec")})
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"ok": False, "off_error": str(e)[:200]})
            if _qs.get("setup", [""])[0] == "daily_code_repost_20261229":
                # জয়ের order 2026-12-30: code repost-ও বন্ধ
                return self.send_json({"ok": False, "error": "daily code disabled"})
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
                # বানানো poster বন্ধ (জয় 2026-12-29): শুধু বাস্তব media
                return self.send_json(
                    {"ok": False, "error": "poster media disabled"}, 404)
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
            if _qs.get("setup", [""])[0] == "freeopp_photo":
                _ph = FREEOPP_PHOTOS.get(_qs.get("name", [""])[0])
                if _ph:
                    return self.send_bytes(base64.b64decode(_ph),
                                           "image/jpeg")
                return self.send_json({"ok": False,
                                       "error": "no such photo"}, 404)
            if _qs.get("setup", [""])[0] == "freeopp_realmedia_20261229":
                try:
                    return self.send_json(freeopp_realmedia_20261229())
                except Exception as e:
                    return self.send_json(
                        {"ok": False, "freeopp_error": str(e)[:200]})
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
            if _qs.get("setup", [""])[0] == "freeopp_fixaudio_20261229":
                try:
                    return self.send_json(freeopp_fixaudio_20261229())
                except Exception as e:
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
                    # FreeOpp slot catch-up (2026-12-30): Vercel Hobby
                    # cron ঘণ্টার মধ্যে যেকোনো সময় চলে, তাই slot পেরিয়ে
                    # গেলে এই hit-এই due post যাবে (meta guard: duplicate নয়)
                    freeopp_daily_job()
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
                         "sell_min_coins", "sell_enabled", "force_join_enabled", "daily_code_enabled",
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
