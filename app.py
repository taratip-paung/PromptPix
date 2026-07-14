#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PromptPix Web App — รันด้วย: python3 app.py
เปิด Browser: http://localhost:8080
"""

import os, sys, json, re, base64, random, time, threading, subprocess, traceback, csv
from pathlib import Path
from datetime import datetime, timedelta

from flask import Flask, render_template, request, jsonify, send_file
import requests as req
from PIL import Image
from io import BytesIO
import piexif
import httpx._models as _hm

from db import SessionLocal
from models import GalleryGroup, Job, LogEntry, MjCredits
from llm_client import get_llm_client, LLM_MODEL

_orig_norm_val = _hm._normalize_header_value
def _patched_norm_val(value, encoding=None):
    if isinstance(value, str) and encoding is None:
        try:
            value.encode('ascii')
        except UnicodeEncodeError:
            print(f"[httpx] NON-ASCII header value: {repr(value[:100])}", flush=True)
            value = value.encode('utf-8', errors='replace').decode('latin-1')
    return _orig_norm_val(value, encoding)
_hm._normalize_header_value = _patched_norm_val

app          = Flask(__name__)
SCRIPT_DIR    = Path(__file__).parent
LOG_FILE      = SCRIPT_DIR / "log.log"
PREVIEWS_DIR  = SCRIPT_DIR / "previews"
FINISH_DIR   = Path.home() / "Desktop" / "PromptPix_Output"
PREVIEW_EXPIRE_DAYS  = 60
UPSCALE_CACHE_TTL    = 72 * 3600   # seconds
MAX_GALLERY_THUMBS   = 10000

# ── Gallery persistence (Postgres via SQLAlchemy) ─────────────────────────────
# save_X() always does a full delete+reinsert of the in-memory list/dict —
# this mirrors the old JSON behavior (which rewrote the whole file on every
# save) so every other call site in this file that mutates gallery/jobs_history
# /bot_log/mj_credits in place and then calls save_X() keeps working unchanged.
def load_gallery():
    session = SessionLocal()
    try:
        rows = session.query(GalleryGroup).order_by(GalleryGroup.id.asc()).all()
        return [
            {
                "id": r.id, "prompt": r.prompt, "date": r.date,
                "attachment_url": r.attachment_url, "grid_message_id": r.grid_message_id,
                "discord_deleted": bool(r.discord_deleted), "preview_expired": bool(r.preview_expired),
                "thumbnails": r.thumbnails or [],
            }
            for r in rows
        ]
    finally:
        session.close()

def save_gallery():
    session = SessionLocal()
    try:
        session.query(GalleryGroup).delete()
        for g in gallery:
            session.add(GalleryGroup(
                id=g["id"], prompt=g.get("prompt", ""), date=g.get("date", ""),
                attachment_url=g.get("attachment_url", ""), grid_message_id=g.get("grid_message_id", ""),
                discord_deleted=bool(g.get("discord_deleted", False)),
                preview_expired=bool(g.get("preview_expired", False)),
                thumbnails=g.get("thumbnails", []),
            ))
        session.commit()
    finally:
        session.close()

def load_logs():
    session = SessionLocal()
    try:
        rows = session.query(LogEntry).order_by(LogEntry.id.asc()).all()
        return [{"msg": r.msg, "level": r.level, "time": r.time, "date": r.date} for r in rows]
    finally:
        session.close()

def save_logs():
    session = SessionLocal()
    try:
        session.query(LogEntry).delete()
        for entry in bot_log:
            session.add(LogEntry(
                msg=entry.get("msg", ""), level=entry.get("level", "info"),
                time=entry.get("time", ""), date=entry.get("date", ""),
            ))
        session.commit()
    finally:
        session.close()

# ── Jobs persistence ──────────────────────────────────────────────────────────
def load_jobs():
    session = SessionLocal()
    try:
        rows = session.query(Job).order_by(Job.id.desc()).all()
        return [
            {
                "id": r.id, "created_at": r.created_at, "status": r.status,
                "name": r.name or "", "description": r.description or "",
                "settings": r.settings or {}, "raw_text": r.raw_text or "",
                "all_prompts": r.all_prompts or [], "total": r.total or 0, "done": r.done or 0,
                "stopped_reason": r.stopped_reason or "",
            }
            for r in rows
        ]
    finally:
        session.close()

def save_jobs():
    session = SessionLocal()
    try:
        session.query(Job).delete()
        for j in jobs_history:
            session.add(Job(
                id=j["id"], created_at=j.get("created_at", ""), status=j.get("status", "queued"),
                name=j.get("name", ""), description=j.get("description", ""),
                settings=j.get("settings", {}), raw_text=j.get("raw_text", ""),
                all_prompts=j.get("all_prompts", []), total=j.get("total", 0), done=j.get("done", 0),
                stopped_reason=j.get("stopped_reason", ""),
            ))
        session.commit()
    finally:
        session.close()

# ── MJ Credits persistence ────────────────────────────────────────────────────
def load_mj_credits():
    defaults = {"fast_hours": None, "relax_hours": None, "plan": "", "mode": "fast", "last_updated": None, "jobs_since_set": 0}
    session = SessionLocal()
    try:
        row = session.get(MjCredits, 1)
        if row is None:
            return defaults
        return {
            "fast_hours": row.fast_hours, "relax_hours": row.relax_hours,
            "plan": row.plan or "", "mode": row.mode or "fast",
            "last_updated": row.last_updated, "jobs_since_set": row.jobs_since_set or 0,
        }
    finally:
        session.close()

def save_mj_credits():
    session = SessionLocal()
    try:
        row = session.get(MjCredits, 1)
        if row is None:
            row = MjCredits(id=1)
            session.add(row)
        row.fast_hours = mj_credits.get("fast_hours")
        row.relax_hours = mj_credits.get("relax_hours")
        row.plan = mj_credits.get("plan", "")
        row.mode = mj_credits.get("mode", "fast")
        row.last_updated = mj_credits.get("last_updated")
        row.jobs_since_set = mj_credits.get("jobs_since_set", 0)
        session.commit()
    finally:
        session.close()


# ── Global State ──────────────────────────────────────────────────────────────
gallery      = load_gallery()
jobs_history = load_jobs()
mj_credits   = load_mj_credits()
bot_status   = {"running": False, "paused": False, "current": "", "done": 0, "total": 0, "stopped_reason": "", "job_id": None}
_bot_worker_seq = 0  # incremented each time a new bot_worker thread starts; old threads self-terminate when seq mismatches
dl_progress  = {"active": False, "done": 0, "total": 0}
dl_lock      = threading.Lock()
dl_batch_queue = []

# Reset stale running jobs from previous session; keep queued jobs intact
_changed = False
for _j in jobs_history:
    if _j.get("status") == "running":
        _j["status"] = "stopped"
        if not _j.get("stopped_reason"):
            _j["stopped_reason"] = "แอปรีสตาร์ท"
        _changed = True
if _changed:
    save_jobs()
# Clear stale dl_status from previous session
for _g in gallery:
    for _t in _g.get("thumbnails", []):
        _t.pop("dl_status", None)
bot_log    = load_logs()
mj_status  = {"ok": True, "status_text": "ปกติ", "last_checked": None, "last_issue": None}

# ── Load .env ─────────────────────────────────────────────────────────────────
def load_env():
    env = {}
    f = SCRIPT_DIR / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k,v = line.split("=",1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env

ENV = load_env()

llm_client = get_llm_client()

# ── Text helpers ──────────────────────────────────────────────────────────────
def sanitize_text(text):
    cleaned = re.sub(r'[<>"\'\\/|*?!@#$%^&()\[\]{}~`\r\n\t]', '', str(text))
    return ' '.join(cleaned.split())

def is_thai(text):
    return any('฀' <= c <= '๿' for c in text)

def translate_to_english(text):
    if not is_thai(text): return text
    r = llm_client.chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role":"user","content":f"Translate to English for a Midjourney image prompt. Return ONLY the translation, no explanation:\n{text}"}],
        max_tokens=200, temperature=0.3)
    return r.choices[0].message.content.strip()

def translate_template(text):
    """Translate Thai in a template while keeping [placeholder] tokens unchanged."""
    if not is_thai(text): return text
    r = llm_client.chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role":"user","content":
            f"Translate the Thai parts of this Midjourney prompt template to English. "
            f"Keep every [placeholder] token exactly as-is, unchanged. "
            f"Return ONLY the translated template, no explanation:\n{text}"}],
        max_tokens=300, temperature=0.3)
    return r.choices[0].message.content.strip()

# ── Discord helpers ───────────────────────────────────────────────────────────
MJ_APP_ID  = "936929561302675456"
MJ_CMD_ID  = "938956540159881230"
MJ_CMD_VER = "1237876415471554623"

def discord_headers():
    return {
        "Authorization": ENV.get("DISCORD_TOKEN",""),
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    }

def send_imagine(prompt):
    ch  = ENV.get("DISCORD_CHANNEL_ID","")
    req.post(f"https://discord.com/api/v9/channels/{ch}/typing", headers=discord_headers())
    time.sleep(random.uniform(2,3.5))
    payload = {
        "type":2, "application_id":MJ_APP_ID,
        "guild_id":ENV.get("DISCORD_GUILD_ID",""),
        "channel_id":ch, "session_id":ENV.get("DISCORD_SESSION_ID",""),
        "nonce":str(int(time.time()*1000)<<22),
        "analytics_location":"slash_ui",
        "data":{
            "version":MJ_CMD_VER,"id":MJ_CMD_ID,"name":"imagine","type":1,
            "options":[{"type":3,"name":"prompt","value":prompt}],
            "application_command":{"id":MJ_CMD_ID,"application_id":MJ_APP_ID,
                "version":MJ_CMD_VER,"name":"imagine","description":"Create images","type":1,
                "options":[{"type":3,"name":"prompt","description":"The prompt","required":True}]},
            "attachments":[],
        },
    }
    r = req.post("https://discord.com/api/v9/interactions", headers=discord_headers(), json=payload)
    if r.status_code == 204: return True, ""
    if r.status_code == 429:
        retry = r.json().get("retry_after", 60)
        return False, f"Rate limited — ถูก Discord จำกัด ต้องรอ {retry:.0f}s"
    if r.status_code == 401: return False, "Discord Token ไม่ถูกต้องหรือหมดอายุ"
    return False, f"Discord error {r.status_code}"

def get_messages(limit=10):
    ch = ENV.get("DISCORD_CHANNEL_ID","")
    r  = req.get(f"https://discord.com/api/v9/channels/{ch}/messages?limit={limit}", headers=discord_headers())
    return r.json() if r.status_code==200 else []

# ── MJ /info auto-refresh ──────────────────────────────────────────────────────
_mj_info_lock = threading.Lock()
_mj_info_cmd_cache = {"id": None, "version": None}  # cache ไว้ไม่ต้อง fetch ซ้ำ

def _get_mj_info_cmd():
    """ดึง command ID+version ของ /info จาก Discord API (cached)"""
    if _mj_info_cmd_cache["id"]:
        return _mj_info_cmd_cache["id"], _mj_info_cmd_cache["version"]
    ch = ENV.get("DISCORD_CHANNEL_ID","")
    try:
        r = req.get(
            f"https://discord.com/api/v9/channels/{ch}/application-commands/search"
            f"?type=1&application_id={MJ_APP_ID}&query=info&limit=10",
            headers=discord_headers(), timeout=10
        )
        if r.status_code == 200:
            for cmd in r.json().get("application_commands", []):
                if cmd.get("name") == "info":
                    _mj_info_cmd_cache["id"]      = cmd["id"]
                    _mj_info_cmd_cache["version"] = cmd["version"]
                    return cmd["id"], cmd["version"]
    except Exception:
        pass
    return None, None

def send_mj_info_command():
    """ส่ง /info ไปยัง MJ bot — return (True, "") หรือ (False, error)"""
    ch  = ENV.get("DISCORD_CHANNEL_ID","")
    gid = ENV.get("DISCORD_GUILD_ID","")
    sid = ENV.get("DISCORD_SESSION_ID","")
    cmd_id, cmd_ver = _get_mj_info_cmd()
    if not cmd_id:
        return False, "หา /info command ID ไม่ได้"
    payload = {
        "type": 2, "application_id": MJ_APP_ID,
        "guild_id": gid, "channel_id": ch, "session_id": sid,
        "nonce": str(int(time.time()*1000) << 22),
        "analytics_location": "slash_ui",
        "data": {
            "version": cmd_ver, "id": cmd_id, "name": "info", "type": 1,
            "options": [],
            "application_command": {
                "id": cmd_id, "application_id": MJ_APP_ID,
                "version": cmd_ver, "name": "info", "type": 1,
                "description": "View information about your profile.",
                "dm_permission": True,
            },
            "attachments": [],
        },
    }
    try:
        r = req.post("https://discord.com/api/v9/interactions",
                     headers=discord_headers(), json=payload, timeout=10)
        if r.status_code == 204: return True, ""
        return False, f"Discord error {r.status_code}"
    except Exception as e:
        return False, str(e)

def _parse_fast_hours_from_text(text):
    """แยก fast hours จาก /info embed text"""
    t = text.lower()
    patterns = [
        r'fast time remaining[^0-9]*([0-9]+\.?[0-9]*)',
        r'([0-9]+\.?[0-9]*)\s*(?:hours?|hrs?)\s*/\s*[0-9]+\s*(?:hours?|hrs?)',
        r'\*\*([0-9]+\.?[0-9]*)\*\*\s*/\s*[0-9]',
    ]
    for pat in patterns:
        m = re.search(pat, t)
        if m:
            try: return float(m.group(1))
            except: pass
    return None

def fetch_mj_info_and_update():
    """ส่ง /info แล้วพยายาม parse response — thread-safe
    Return: (success: bool, message: str)
    หมายเหตุ: MJ ตอบแบบ ephemeral (private) ดังนั้น parse อาจไม่สำเร็จ
    แต่ /info ถูกส่งไปแล้ว — user เห็นใน Discord client"""
    with _mj_info_lock:
        ok, err = send_mj_info_command()
        if not ok:
            add_log(f"⚠️ /info ส่งไม่สำเร็จ: {err}", "warn")
            return False, err

        add_log("📊 ส่ง /info แล้ว รอ parse Fast Hours...", "info")
        after_sf = max((int(time.time()) - 3) * 1000 - 1420070400000, 0) << 22

        for _ in range(6):  # รอสูงสุด 30s
            time.sleep(5)
            try:
                for msg in get_messages(10):
                    if int(msg.get("id","0")) <= after_sf: continue
                    if "midjourney" not in msg.get("author",{}).get("username","").lower(): continue
                    for embed in msg.get("embeds", []):
                        embed_json = json.dumps(embed).lower()
                        if "fast" not in embed_json and "subscription" not in embed_json: continue
                        # ตรวจ fields
                        for field in embed.get("fields", []):
                            h = _parse_fast_hours_from_text(
                                f"{field.get('name','')} {field.get('value','')}")
                            if h is not None:
                                mj_credits.update({"fast_hours": h, "jobs_since_set": 0,
                                    "last_updated": datetime.now().strftime("%d/%m %H:%M")})
                                save_mj_credits()
                                add_log(f"✅ /info อัพเดท Fast Hours: {h:.2f} hrs", "success")
                                return True, f"{h:.2f} hrs"
                        # ตรวจ description
                        h = _parse_fast_hours_from_text(embed.get("description",""))
                        if h is not None:
                            mj_credits.update({"fast_hours": h, "jobs_since_set": 0,
                                "last_updated": datetime.now().strftime("%d/%m %H:%M")})
                            save_mj_credits()
                            add_log(f"✅ /info อัพเดท Fast Hours: {h:.2f} hrs", "success")
                            return True, f"{h:.2f} hrs"
            except Exception:
                pass

        # MJ ตอบแบบ ephemeral — parse ไม่ได้ แต่ /info ถูกส่งไปแล้ว
        add_log("ℹ️ /info ส่งแล้ว แต่ดึง Fast Hours อัตโนมัติไม่ได้ (MJ ตอบแบบ private) — ดูใน Discord", "warn")
        return False, "sent_only"

def send_upscale(message_id, index):
    ch = ENV.get("DISCORD_CHANNEL_ID","")
    r = req.get(f"https://discord.com/api/v9/channels/{ch}/messages/{message_id}", headers=discord_headers(), timeout=10)
    if r.status_code == 200:
        msg = r.json()
    else:
        msg = None
        r2 = req.get(f"https://discord.com/api/v9/channels/{ch}/messages?around={message_id}&limit=3", headers=discord_headers(), timeout=10)
        if r2.status_code == 200:
            msg = next((m for m in r2.json() if m.get("id") == str(message_id)), None)
        if not msg:
            msgs = get_messages(50)
            msg = next((m for m in msgs if m.get("id") == str(message_id)), None)
        if not msg:
            return False, f"ดึง message ไม่ได้: {r.status_code}"
    custom_id = None
    for row in msg.get("components", []):
        for btn in row.get("components", []):
            if btn.get("label","") == f"U{index}":
                custom_id = btn.get("custom_id")
    if not custom_id:
        return False, f"ไม่พบปุ่ม U{index} ใน message"
    payload = {
        "type": 3, "application_id": MJ_APP_ID,
        "guild_id": ENV.get("DISCORD_GUILD_ID",""),
        "channel_id": ch,
        "session_id": ENV.get("DISCORD_SESSION_ID",""),
        "message_id": message_id,
        "nonce": str(int(time.time()*1000) << 22),
        "data": {"component_type": 2, "custom_id": custom_id},
    }
    r2 = req.post("https://discord.com/api/v9/interactions", headers=discord_headers(), json=payload)
    if r2.status_code == 204: return True, ""
    return False, f"Discord error {r2.status_code}"

def find_upscaled_image(messages, prompt_prefix, after_snowflake):
    kw = prompt_prefix.lower()[:20]
    for msg in messages:
        if int(msg.get("id","0")) <= after_snowflake: continue
        if "midjourney" not in msg.get("author",{}).get("username","").lower(): continue
        atts = msg.get("attachments",[])
        content = msg.get("content","").lower()
        if len(atts) == 1 and kw in content and atts[0].get("width",0) > 100:
            has_u_buttons = any(
                btn.get("label","").startswith("U") and btn.get("label","")[1:].isdigit()
                for row in msg.get("components", [])
                for btn in row.get("components", [])
            )
            if not has_u_buttons:
                return {"message_id": msg["id"], "url": atts[0]["url"]}
    return None

def find_done_image(messages, keyword, after_snowflake=0):
    kw = keyword.lower()[:20]
    for msg in messages:
        if int(msg.get("id","0")) <= after_snowflake: continue
        if "midjourney" not in msg.get("author",{}).get("username","").lower(): continue
        content = msg.get("content","").lower()
        atts    = msg.get("attachments",[])
        comps   = msg.get("components",[])
        has_buttons = any(
            btn for row in comps for btn in row.get("components",[])
            if btn.get("type") == 2
        )
        if "**" in content and atts and kw in content and has_buttons:
            if atts[0].get("width",0) > 100:
                return {"message_id":msg["id"],"attachments":atts,"components":comps}
    return None

MJ_ERROR_KW = ["invalid prompt","banned","blocked","unable to","job failed","this prompt","rejected","not allowed"]
MJ_CREDITS_KW = ["credits exhausted","run out of hours","out of fast hours","out of hours","subscription","purchase more"]

def find_mj_error(messages, keyword, after_snowflake=0):
    kw = keyword.lower()[:20]
    for msg in messages:
        if int(msg.get("id","0")) <= after_snowflake: continue
        if "midjourney" not in msg.get("author",{}).get("username","").lower(): continue
        content = msg.get("content","").lower()
        # ตรวจ embeds ด้วย (MJ บางครั้งส่ง error เป็น embed)
        embed_text = " ".join(
            (e.get("title","") + " " + e.get("description","")).lower()
            for e in msg.get("embeds", [])
        )
        combined = content + " " + embed_text
        if kw in combined and not msg.get("attachments",[]):
            if any(k in combined for k in MJ_ERROR_KW):
                return msg.get("content","")[:120]
            # ตรวจ credits หมดเป็นพิเศษ
            if any(k in combined for k in MJ_CREDITS_KW):
                return "CREDITS_EXHAUSTED"
    return None

# ── MJ Moderation / Block Guard ───────────────────────────────────────────────
# ⚠️ กฎหัวใจ: ห้ามลบหรือ bypass ส่วนนี้ — ถ้าตรวจพบ MJ ส่ง moderation message
#    bot ต้อง HARD STOP ทันที ก่อนที่จะส่งคำสั่งเพิ่มและทำให้โดน ban ถาวร
MJ_MOD_KW = [
    "pending mod message", "temporarily blocked", "suspicious activity",
    "third-party tools", "permanently ban", "scripting is strictly forbidden",
    "community guidelines"
]

def find_mj_moderation(messages, after_snowflake=0):
    """ตรวจ moderation/block message จาก MJ — ไม่ต้องการ prompt keyword เพราะ MJ ไม่ใส่ prompt ใน mod message"""
    for msg in messages:
        if int(msg.get("id","0")) <= after_snowflake: continue
        if "midjourney" not in msg.get("author",{}).get("username","").lower(): continue
        content = msg.get("content","").lower()
        embed_text = " ".join(
            (e.get("title","") + " " + e.get("description","")).lower()
            for e in msg.get("embeds", [])
        )
        combined = content + " " + embed_text
        if any(k in combined for k in MJ_MOD_KW):
            for e in msg.get("embeds", []):
                title = e.get("title","")
                if title: return title[:80]
            return combined[:80]
    return None

def find_mj_ack(messages, keyword, after_snowflake=0):
    """ตรวจว่า MJ รับคำสั่งแล้ว (progress/queued/waiting) — ไม่ต้องมีรูปครบ"""
    kw = keyword.lower()[:20]
    ack_kw = ["waiting to start", "queued", "%)", "(0%", "(fast)", "(relax)", "(turbo)"]
    for msg in messages:
        if int(msg.get("id","0")) <= after_snowflake: continue
        if "midjourney" not in msg.get("author",{}).get("username","").lower(): continue
        content = msg.get("content","").lower()
        if kw in content and any(k in content for k in ack_kw):
            return True
        # รูปเสร็จแล้วก็นับเป็น ack
        if kw in content and msg.get("attachments",[]):
            return True
    return False

def delete_discord_message(message_id):
    ch = ENV.get("DISCORD_CHANNEL_ID","")
    try:
        r = req.delete(
            f"https://discord.com/api/v9/channels/{ch}/messages/{message_id}",
            headers=discord_headers(), timeout=10
        )
        return r.status_code == 204
    except Exception:
        return False

# ── Circuit Breaker ───────────────────────────────────────────────────────────
MJ_STATUS_CH   = "1037552655978799155"
MJ_PROBLEM_KW  = ["investigating","identified","monitoring","degraded","outage","incident","down","maintenance","slow","issue","backlog"]
MJ_RESOLVED_KW = ["resolved","recovered","normal"]

def check_mj():
    try:
        token = ENV.get("DISCORD_TOKEN","")
        if not token: return True, "ปกติ"
        r = req.get(f"https://discord.com/api/v9/channels/{MJ_STATUS_CH}/messages?limit=5",
                    headers=discord_headers(), timeout=10)
        if r.status_code != 200: return mj_status["ok"], mj_status["status_text"]
        msgs = r.json()
        if not msgs: return True, "ปกติ"
        content = msgs[0].get("content","").lower()
        if any(k in content for k in MJ_RESOLVED_KW): return True, "ปกติ"
        if any(k in content for k in MJ_PROBLEM_KW):
            short = msgs[0].get("content","").strip().split("\n")[0][:60]
            return False, short
        return True, "ปกติ"
    except: return True, "ตรวจสอบไม่ได้"

def circuit_breaker_loop():
    while True:
        ok, text = check_mj()
        prev_ok  = mj_status["ok"]
        mj_status.update({"ok":ok,"status_text":text,"last_checked":datetime.now().strftime("%H:%M:%S")})
        if not ok and prev_ok:
            mj_status["last_issue"] = text
            add_log(f"🔴 Midjourney มีปัญหา: {text}","error")
            add_log("⏸️ หยุดคิวชั่วคราว — จะกลับมาอัตโนมัติเมื่อ MJ ปกติ","warn")
        elif ok and not prev_ok:
            mj_status["last_issue"] = None
            add_log("🟢 Midjourney กลับมาปกติแล้ว!","success")
        time.sleep(300)

threading.Thread(target=circuit_breaker_loop, daemon=True).start()

# ── Gallery limit enforcement ─────────────────────────────────────────────────
def enforce_gallery_limit():
    total = sum(len(g.get("thumbnails", [])) for g in gallery)
    if total <= MAX_GALLERY_THUMBS:
        return
    while total > MAX_GALLERY_THUMBS and gallery:
        oldest = gallery[0]
        for t in oldest.get("thumbnails", []):
            p = PREVIEWS_DIR / oldest["date"] / t["filename"]
            try:
                if p.exists(): p.unlink()
            except Exception:
                pass
            up = t.get("upscaled_path")
            if up:
                try:
                    Path(up).unlink(missing_ok=True)
                except Exception:
                    pass
        total -= len(oldest.get("thumbnails", []))
        gallery.pop(0)
    save_gallery()

# ── Preview Cleanup (60 days + upscale cache 72h) ─────────────────────────────
def cleanup_old_previews():
    time.sleep(60)
    while True:
        try:
            now = time.time()
            cutoff_date = (datetime.now() - timedelta(days=PREVIEW_EXPIRE_DAYS)).strftime("%Y-%m-%d")
            changed = False

            for group in gallery:
                for t in group.get("thumbnails", []):
                    up_path = t.get("upscaled_path")
                    up_at   = t.get("upscaled_at", 0)
                    if up_path and up_at and (now - up_at) > UPSCALE_CACHE_TTL:
                        try:
                            Path(up_path).unlink(missing_ok=True)
                        except Exception:
                            pass
                        t["upscaled_path"] = None
                        t["upscaled_at"]   = None
                        changed = True

                if group.get("preview_expired"):
                    continue
                if group.get("date","") <= cutoff_date:
                    for thumb in group.get("thumbnails", []):
                        p = PREVIEWS_DIR / group["date"] / thumb["filename"]
                        try:
                            if p.exists(): p.unlink()
                        except Exception:
                            pass
                    group["preview_expired"] = True
                    changed = True

            if changed:
                save_gallery()
                add_log(f"🧹 ลบ preview เกิน {PREVIEW_EXPIRE_DAYS} วัน และ upscale cache หมดอายุแล้ว", "info")
        except Exception as e:
            print(f"[cleanup] Error: {e}", flush=True)
        time.sleep(86400)

threading.Thread(target=cleanup_old_previews, daemon=True).start()

# ── Bot Worker ────────────────────────────────────────────────────────────────
def add_log(msg, level="info"):
    now = datetime.now()
    bot_log.append({"msg":msg,"level":level,"time":now.strftime("%H:%M:%S"),"date":now.strftime("%Y-%m-%d")})
    if len(bot_log) > 1000: bot_log.pop(0)
    save_logs()
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{now.strftime('%Y-%m-%d %H:%M:%S')} [{level.upper():7}] {msg}\n")
    except Exception:
        pass

def _make_relax_retry(prompt_str):
    p = re.sub(r'\s*--fast\b', '', prompt_str).strip()
    if '--relax' not in p:
        p += ' --relax'
    return p

def bot_worker(jobs, delay_min, delay_max, pause_every=0, job_id=None, done_offset=0, auto_delete_discord=False, worker_seq=0):
    my_seq = worker_seq

    def stale():
        return _bot_worker_seq != my_seq

    def stopped():
        return not bot_status["running"] or stale()

    job_rec = next((j for j in jobs_history if j["id"] == job_id), None)
    if job_rec:
        job_rec["status"] = "running"
        save_jobs()
    bot_status.update({"running":True,"total":len(jobs)+done_offset,"done":done_offset,"stopped_reason":"","job_id":job_id})
    today = datetime.now().strftime("%Y-%m-%d")

    for i, job in enumerate(jobs):
        if stopped(): add_log("⏹ หยุดการทำงาน","warn"); break

        _skip_to_next = False

        if bot_status.get("paused"):
            add_log("⏸️ หยุดชั่วคราว — รอ Resume...","warn")
        while bot_status.get("paused") and not stopped():
            time.sleep(2)
        if stopped(): break

        while not mj_status["ok"]:
            if stopped(): break
            add_log(f"⏸️ รอ Midjourney กลับมา... ({mj_status['status_text']})","warn")
            time.sleep(60)
        if stopped(): break

        raw_prompt = job["prompt"]
        try:
            prompt = translate_to_english(raw_prompt)
            if prompt != raw_prompt:
                add_log(f"🌐 แปล: {prompt[:60]}","info")
        except Exception as e:
            prompt = raw_prompt
            add_log(f"⚠️ แปลไม่สำเร็จ ใช้ต้นฉบับ: {e}","warn")

        # inject --relax ถ้า global mode เป็น relax และ prompt ยังไม่มี speed flag
        if (mj_credits.get("mode") == "relax"
                and "--relax" not in prompt
                and "--fast"  not in prompt
                and "--turbo" not in prompt):
            prompt += " --relax"

        bot_status["current"] = prompt[:60]
        add_log(f"[{i+1}/{len(jobs)}] ส่ง: {prompt[:60]}...","info")

        after_snowflake = max((int(time.time()) - 5) * 1000 - 1420070400000, 0) << 22

        # ⚠️ ตรวจ moderation block ก่อนส่งทุกครั้ง — ห้ามลบ
        pre_mod = find_mj_moderation(get_messages(10))
        if pre_mod:
            add_log(f"🚨 ตรวจพบ MJ moderation block ก่อนส่ง — หยุดทันที!\n   {pre_mod}", "error")
            bot_status.update({"running": False, "stopped_reason": f"⚠️ MJ โดนแจ้งเตือน/บล็อก: {pre_mod[:60]}"})
            if job_rec: job_rec["status"] = "stopped"; job_rec["stopped_reason"] = "MJ moderation block"; save_jobs()
            return

        ok, err = send_imagine(prompt)
        if not ok:
            if "Token" in err or "Rate limited" in err:
                add_log(f"❌ หยุด Bot — {err}","error")
                bot_status.update({"running":False,"stopped_reason":err})
                break
            add_log(f"⚠️ ข้าม prompt (Discord error: {err})\n   Prompt: {prompt[:120]}","warn")
            bot_status["done"] += 1
            if job_rec: job_rec["done"] = bot_status["done"]; save_jobs()
            continue

        add_log("✅ ส่งสำเร็จ — รอ Midjourney เจนรูป...","success")

        # ── Early ACK check ──────────────────────────────────────────────────
        # Fast mode: รอ 90s  |  Relax mode: รอ 10 นาที (queue นานกว่า)
        _is_relax = "--relax" in prompt or mj_credits.get("mode") == "relax"
        ack_ticks = 60 if _is_relax else 9   # × 10s = 600s หรือ 90s
        ack_found = False
        err_early = None
        for _ack_tick in range(ack_ticks):
            time.sleep(10)
            if stopped(): break
            msgs_ack = get_messages(10)
            # ⚠️ ตรวจ moderation ก่อนเสมอ — ห้ามลบ
            mod_block = find_mj_moderation(msgs_ack, after_snowflake)
            if mod_block:
                add_log(f"🚨 MJ ส่ง moderation message — หยุดทันที!\n   {mod_block}", "error")
                bot_status.update({"running": False, "stopped_reason": f"⚠️ MJ โดนแจ้งเตือน/บล็อก: {mod_block[:60]}"})
                if job_rec: job_rec["status"] = "stopped"; job_rec["stopped_reason"] = "MJ moderation block"; save_jobs()
                return
            err_early = find_mj_error(msgs_ack, prompt[:20], after_snowflake)
            if err_early == "CREDITS_EXHAUSTED":
                add_log("⚡ Fast hours หมด — สลับ Relax mode อัตโนมัติ retry prompt นี้", "warn")
                mj_credits["mode"] = "relax"
                mj_credits["jobs_since_set"] = 0
                mj_credits["last_updated"] = datetime.now().strftime("%d/%m %H:%M")
                save_mj_credits()
                jobs.insert(i + 1, {"prompt": _make_relax_retry(job["prompt"])})
                bot_status["total"] = len(jobs) + done_offset
                _skip_to_next = True
                break
            if err_early:
                add_log(f"⚠️ MJ ปฏิเสธ prompt นี้ ข้ามไป\n   Prompt: {prompt[:120]}\n   เหตุผล: {err_early}","warn")
                break
            if find_mj_ack(msgs_ack, prompt[:20], after_snowflake):
                ack_found = True
                break
            grid_early = find_done_image(msgs_ack, prompt[:20], after_snowflake)
            if grid_early:
                ack_found = True
                break
        else:
            ack_secs = ack_ticks * 10
            if _is_relax:
                add_log(f"⚠️ MJ ยังไม่ตอบรับใน {ack_secs}s — รอ grid ต่อ (Relax queue อาจช้า)","warn")
            else:
                # fast mode timeout — check Discord อีกรอบก่อนตัดสิน
                final_msgs = get_messages(15)
                if find_mj_error(final_msgs, prompt[:20], after_snowflake) == "CREDITS_EXHAUSTED":
                    add_log("⚡ Fast hours หมด — สลับ Relax mode อัตโนมัติ retry prompt นี้", "warn")
                    mj_credits["mode"] = "relax"
                    mj_credits["jobs_since_set"] = 0
                    mj_credits["last_updated"] = datetime.now().strftime("%d/%m %H:%M")
                    save_mj_credits()
                    jobs.insert(i + 1, {"prompt": _make_relax_retry(job["prompt"])})
                    bot_status["total"] = len(jobs) + done_offset
                    _skip_to_next = True
                else:
                    add_log(f"🔴 ไม่ได้รับการตอบรับจาก MJ ใน {ack_secs}s — ตรวจสอบ Discord","error")
                    bot_status.update({"running": False, "stopped_reason": "MJ ไม่ตอบรับ — ตรวจสอบ Discord"})
                    if job_rec: job_rec["status"] = "stopped"; job_rec["stopped_reason"] = "MJ ไม่ตอบรับ"; save_jobs()
                    return

        if _skip_to_next: continue
        if err_early and err_early != "CREDITS_EXHAUSTED":
            bot_status["done"] += 1
            if job_rec: job_rec["done"] = bot_status["done"]; save_jobs()
            continue
        if stopped(): break

        # ── รอ grid หลัก ─────────────────────────────────────────────────────
        ack_elapsed = ack_ticks * 10
        waited = ack_elapsed
        max_grid_wait = 1800 if _is_relax else 600  # Relax: 30 นาที, Fast: 10 นาที
        grid_result = find_done_image(get_messages(20), prompt[:20], after_snowflake)

        while not grid_result and waited < max_grid_wait:
            time.sleep(15); waited += 15
            if stopped(): break
            if not mj_status["ok"]:
                add_log("⏸️ MJ มีปัญหา รอก่อน...","warn")
                while not mj_status["ok"] and not stopped(): time.sleep(30)
                if stopped(): break
                add_log("▶️ MJ กลับมา รอรูปต่อ","info")
            msgs = get_messages(20)
            # ⚠️ ตรวจ moderation ก่อนเสมอ — ห้ามลบ
            mod_block = find_mj_moderation(msgs, after_snowflake)
            if mod_block:
                add_log(f"🚨 MJ ส่ง moderation message — หยุดทันที!\n   {mod_block}", "error")
                bot_status.update({"running": False, "stopped_reason": f"⚠️ MJ โดนแจ้งเตือน/บล็อก: {mod_block[:60]}"})
                if job_rec: job_rec["status"] = "stopped"; job_rec["stopped_reason"] = "MJ moderation block"; save_jobs()
                return
            err_msg = find_mj_error(msgs, prompt[:20], after_snowflake)
            if err_msg == "CREDITS_EXHAUSTED":
                add_log("⚡ Fast hours หมด — สลับ Relax mode อัตโนมัติ retry prompt นี้", "warn")
                mj_credits["mode"] = "relax"
                mj_credits["jobs_since_set"] = 0
                mj_credits["last_updated"] = datetime.now().strftime("%d/%m %H:%M")
                save_mj_credits()
                jobs.insert(i + 1, {"prompt": _make_relax_retry(job["prompt"])})
                bot_status["total"] = len(jobs) + done_offset
                _skip_to_next = True
                break
            if err_msg:
                add_log(f"⚠️ MJ ปฏิเสธ prompt นี้ ข้ามไป\n   Prompt: {prompt[:120]}\n   เหตุผล: {err_msg}","warn")
                break
            grid_result = find_done_image(msgs, prompt[:20], after_snowflake)
            if grid_result: break
        if stopped(): break
        if _skip_to_next: continue

        if not grid_result:
            add_log(f"⚠️ รอนานเกิน {max_grid_wait//60} นาที ข้ามไป","warn")
        else:
            grid_id = grid_result["message_id"]
            atts    = grid_result["attachments"]

            if atts:
                add_log("📥 ดาวน์โหลด grid...","hidden")
                ir = req.get(atts[0]["url"], timeout=60)
                if ir.status_code == 200:
                    group_id = str(int(time.time() * 1000))
                    date_dir = PREVIEWS_DIR / today
                    date_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        grid_img = Image.open(BytesIO(ir.content))
                        w, h     = grid_img.size
                        if w < 400:
                            add_log(f"⚠️ Grid เล็กเกิน ({w}x{h}) — ข้ามการบันทึก preview","warn")
                            grid_result = None
                        else:
                            hw, hh   = w // 2, h // 2
                            thumbnails = []
                            for idx, (x, y) in enumerate([(0,0),(hw,0),(0,hh),(hw,hh)], 1):
                                crop = grid_img.crop((x, y, x+hw, y+hh))
                                if crop.mode in ('RGBA','P'): crop = crop.convert('RGB')
                                fname = f"{group_id}_{idx}.jpg"
                                crop.save(date_dir / fname, format='JPEG', quality=95)
                                thumbnails.append({"idx":idx,"filename":fname,"selected":False,"downloaded":False})
                            add_log("✅ บันทึก 4 รูป preview","hidden")
                            gallery.append({
                                "id":              group_id,
                                "prompt":          prompt,
                                "date":            today,
                                "attachment_url":  atts[0]["url"],
                                "grid_message_id": grid_id,
                                "discord_deleted": False,
                                "preview_expired": False,
                                "thumbnails":      thumbnails,
                            })
                            save_gallery()
                            enforce_gallery_limit()
                            if auto_delete_discord:
                                try:
                                    delete_discord_message(grid_id)
                                    grp = next((g for g in gallery if g["id"] == group_id), None)
                                    if grp: grp["discord_deleted"] = True
                                    save_gallery()
                                    add_log("🗑️ ลบคำสั่ง Discord แล้ว", "info")
                                except Exception as de:
                                    add_log(f"⚠️ ลบ Discord message ไม่สำเร็จ: {de}", "warn")
                    except Exception as e:
                        add_log(f"❌ Crop grid ไม่สำเร็จ: {e}","error")
                else:
                    add_log(f"❌ ดาวน์โหลด grid ไม่สำเร็จ: {ir.status_code}","error")
            else:
                add_log("⚠️ ไม่พบ attachment ใน grid","warn")

        bot_status["done"] += 1
        if job_rec: job_rec["done"] = bot_status["done"]; save_jobs()

        # deduct fast hour estimate (~1 GPU minute per job) — skip ถ้า relax mode
        is_relax = "--relax" in prompt or mj_credits.get("mode") == "relax"
        if mj_credits.get("fast_hours") is not None and not is_relax:
            mj_credits["jobs_since_set"] = mj_credits.get("jobs_since_set", 0) + 1
            save_mj_credits()

        # auto-ส่ง /info ทุก 10 คำสั่ง (background thread เพื่อไม่บล็อก bot)
        _info_count = bot_status["done"] - done_offset
        if _info_count > 0 and _info_count % 10 == 0:
            add_log(f"📊 auto-ส่ง /info (ครบ {_info_count} คำสั่ง)...", "info")
            threading.Thread(target=fetch_mj_info_and_update, daemon=True).start()

        if i < len(jobs)-1 and not stopped() and not is_relax:
            command_count = bot_status["done"] - done_offset
            if pause_every > 0 and command_count % pause_every == 0:
                if delay_min > 0 or delay_max > 0:
                    break_min = max(delay_min, delay_max) * 2
                    break_max = break_min * 1.5
                    break_dur = random.uniform(break_min*60, break_max*60)
                else:
                    break_dur = 300
                resume_at = datetime.now() + timedelta(seconds=break_dur)
                add_log(f"⏸ พักหลัง {command_count} คำสั่ง — รอ {break_dur/60:.1f} นาที (ถึง {resume_at.strftime('%H:%M')})","info")
                while not stopped() and datetime.now() < resume_at:
                    remaining = (resume_at - datetime.now()).total_seconds()
                    bot_status["current"] = f"⏸ พักอีก {remaining/60:.1f} นาที..."
                    time.sleep(min(10, max(0, remaining)))
                bot_status["current"] = ""
            elif delay_min > 0 or delay_max > 0:
                delay = random.uniform(delay_min*60, delay_max*60)
                add_log(f"⏳ รอ {delay/60:.1f} นาที...","info")
                time.sleep(delay)

    bot_status.update({"running":False,"current":"","job_id":None})
    if job_rec:
        if bot_status.get("stopped_reason"):
            job_rec["status"] = "stopped"
        elif bot_status["done"] < bot_status["total"]:
            job_rec["status"] = "partial"
        else:
            job_rec["status"] = "completed"
        job_rec["stopped_reason"] = bot_status.get("stopped_reason","")
        save_jobs()
    if bot_status.get("stopped_reason"):
        add_log(f"🛑 หยุด: {bot_status['stopped_reason']}","error")
    else:
        add_log("🏁 งานทั้งหมดเสร็จสิ้น!","success")
        next_job = next((j for j in reversed(jobs_history) if j.get("status") == "queued" and j["id"] != job_id), None)
        if next_job:
            nj_prompts  = next_job.get("all_prompts", [])
            nj_offset   = next_job.get("done", 0)
            nj_remaining = nj_prompts[nj_offset:]
            if nj_remaining:
                add_log(f"▶️ เริ่ม job ถัดไปจากคิว: {next_job.get('description','')[:40]}","info")
                saved = next_job.get("settings", {})
                global _bot_worker_seq; _bot_worker_seq += 1; _seq = _bot_worker_seq
                threading.Thread(target=bot_worker,
                    args=(nj_remaining, float(saved.get("delay_min",0)), float(saved.get("delay_max",0))),
                    kwargs={"job_id": next_job["id"], "done_offset": nj_offset, "pause_every": int(saved.get("pause_every",0)), "auto_delete_discord": bool(saved.get("auto_delete_discord", False)), "worker_seq": _seq},
                    daemon=True).start()

# ── IPTC Metadata Embedding ───────────────────────────────────────────────────
def embed_iptc(path: Path, keywords: list, title: str = "", description: str = ""):
    """Inject IPTC APP13 segment into JPEG — readable by macOS, Adobe Bridge, Adobe Stock."""
    def iptc_record(tag: int, value: str) -> bytes:
        data = value.encode("utf-8")
        return b'\x1c\x02' + bytes([tag]) + len(data).to_bytes(2, 'big') + data

    records = b''
    for kw in keywords:
        if kw:
            records += iptc_record(25, kw)           # 2:25 Keywords
    if title:
        records += iptc_record(5, title[:64])         # 2:05 Object Name
    if description:
        records += iptc_record(120, description[:2000])  # 2:120 Caption/Abstract

    if not records:
        return

    res_len = len(records).to_bytes(4, 'big')
    photoshop = b'Photoshop 3.0\x00' + b'8BIM' + b'\x04\x04' + b'\x00\x00' + res_len + records
    if len(records) % 2:
        photoshop += b'\x00'

    seg_size = (len(photoshop) + 2).to_bytes(2, 'big')
    app13 = b'\xff\xed' + seg_size + photoshop

    raw = path.read_bytes()
    if raw[:2] != b'\xff\xd8':
        return
    path.write_bytes(raw[:2] + app13 + raw[2:])

# ── Local Background Removal (rembg + birefnet-general) ──────────────────────
_rembg_session = None

def remove_bg_local(image_path):
    global _rembg_session
    try:
        from rembg import remove as rembg_remove, new_session as rembg_session
    except ImportError:
        import subprocess
        subprocess.check_call([sys.executable, "-m", "pip", "install", "rembg", "-q"])
        from rembg import remove as rembg_remove, new_session as rembg_session
    if _rembg_session is None:
        _rembg_session = rembg_session("birefnet-general")
    with open(image_path, "rb") as f:
        img_bytes = f.read()
    return rembg_remove(img_bytes, session=_rembg_session)

# ── Real-ESRGAN Upscale ───────────────────────────────────────────────────────
REALESRGAN_BIN    = SCRIPT_DIR / "realesrgan-ncnn-vulkan"
REALESRGAN_MODELS = SCRIPT_DIR / "realesrgan_models"

def realesrgan_upscale(image_path):
    if REALESRGAN_BIN.exists():
        try:
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                out_path = tmp.name
            result = subprocess.run(
                [str(REALESRGAN_BIN), "-i", str(image_path), "-o", out_path,
                 "-n", "realesrgan-x4plus", "-s", "4",
                 "-m", str(REALESRGAN_MODELS)],
                capture_output=True, text=True, timeout=300,
            )
            if result.returncode == 0:
                return Image.open(out_path)
            add_log(f"⚠️ Real-ESRGAN error: {result.stderr[:200]} — ใช้ Pillow แทน", "warning")
        except Exception as e:
            add_log(f"⚠️ Real-ESRGAN ไม่พร้อม ({e}) — ใช้ Pillow แทน", "warning")
    pimg = Image.open(image_path)
    if pimg.mode in ("RGBA","P"): pimg = pimg.convert("RGB")
    return pimg.resize((pimg.width * 4, pimg.height * 4), Image.LANCZOS)


# ── AI Metadata ───────────────────────────────────────────────────────────────
def ai_analyze(image_path, kw_count=40, prompt_text="", used_titles=None, title_len=70):
    avoid_titles = ""
    if used_titles:
        titles_list = "; ".join(f'"{t}"' for t in used_titles)
        avoid_titles = f'\n- title: MUST be different from these already-used titles: {titles_list}'

    schema_inst = (
        f'Respond ONLY with valid JSON in this exact format:\n'
        f'{{"title":"...","description":"...","keywords":["kw1","kw2",...]}}\n'
        f'STRICT RULES:\n'
        f'- title: max {title_len} plain ASCII characters{avoid_titles}\n'
        f'- description: evocative, editorial-quality English description for Adobe Stock — describe the subject, mood, lighting, and scene in flowing prose; no sentence limit; plain ASCII only\n'
        f'- keywords: exactly {kw_count} unique lowercase English words or short phrases suitable for Adobe Stock search — focus on subject matter, mood, style, colors, setting, actions, and concepts; NEVER include brand names, trademarks, proper nouns, people names, company names, or place names\n'
        f'- NEVER use double quotes, backslashes, apostrophes, or special characters inside any value\n'
        f'- Output ONLY the JSON object, nothing else'
    )

    img = Image.open(image_path)
    if img.mode in ("RGBA","P"): img = img.convert("RGB")
    if max(img.size)>1920: img.thumbnail((1920,1920),Image.LANCZOS)
    buf = BytesIO(); img.save(buf,format="JPEG",quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode()
    if prompt_text:
        sys_prompt = (f'Analyze this image and generate Adobe Stock metadata. '
                      f'The image was created from this Midjourney prompt for additional context: "{prompt_text}"\n{schema_inst}')
    else:
        sys_prompt = f'Analyze this image and generate Adobe Stock metadata.\n{schema_inst}'
    r = llm_client.chat.completions.create(model=LLM_MODEL,
        messages=[{"role":"user","content":[
            {"type":"image_url","image_url":{"url":f"data:image/jpeg;base64,{b64}","detail":"high"}},
            {"type":"text","text":sys_prompt}]}],
        max_tokens=900, temperature=0.7)

    raw = r.choices[0].message.content.strip()
    raw = re.sub(r"^```(?:json)?","",raw,flags=re.MULTILINE).strip()
    raw = re.sub(r"```$","",raw,flags=re.MULTILINE).strip()

    # Extract only the outermost JSON object (ignore preamble/postamble)
    m = re.search(r'\{.*\}', raw, re.DOTALL)
    if m:
        raw = m.group(0)

    # Remove backslashes not part of valid JSON escape sequences, and control chars
    raw = re.sub(r'\\(?!["\\/bfnrtu])', '', raw)
    raw = re.sub(r'[\x00-\x1f\x7f]', ' ', raw)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # Fallback: extract values directly with regex
        t = re.search(r'"title"\s*:\s*"([^"]*)"', raw)
        d = re.search(r'"description"\s*:\s*"([^"]*)"', raw)
        kws = re.findall(r'"([a-z][a-z0-9 -]{1,40})"', raw)
        data = {
            "title":       t.group(1) if t else "",
            "description": d.group(1) if d else "",
            "keywords":    kws,
        }

    _META_LABELS = {"title", "description", "keywords", "keyword"}
    kws = data.get("keywords", [])
    if isinstance(kws, str):
        kws = [k.strip() for k in kws.split(",") if k.strip()]
    elif not isinstance(kws, list):
        kws = []
    kws = [
        k for k in kws
        if isinstance(k, str)
        and len(k.strip()) >= 2
        and k.strip()[0].isalpha()
        and k.strip().lower() not in _META_LABELS
        and re.fullmatch(r'[a-z0-9][a-z0-9 \-]*', k.strip())
    ]
    data["keywords"]    = kws[:kw_count]
    data["title"]       = sanitize_text(data.get("title",""))
    data["description"] = sanitize_text(data.get("description",""))
    data["keywords"]    = [ck for k in data["keywords"] for ck in [sanitize_text(k)] if len(ck) >= 2]
    return data

# ── Routes ────────────────────────────────────────────────────────────────────
@app.route("/")
def index(): return render_template("index.html")

@app.route("/api/mj_status")
def api_mj_status(): return jsonify(mj_status)

@app.route("/api/mj_credits")
def api_mj_credits():
    c = dict(mj_credits)
    # คำนวณค่าที่ถูก deduct แล้ว (แต่ละ job ≈ 1/60 fast hour)
    if c.get("fast_hours") is not None:
        used = c.get("jobs_since_set", 0) * (1/60)
        c["fast_hours_estimated"] = max(0.0, round(c["fast_hours"] - used, 2))
    else:
        c["fast_hours_estimated"] = None
    return jsonify(c)

@app.route("/api/mj_credits/set", methods=["POST"])
def api_mj_credits_set():
    data = request.json or {}
    if "fast_hours" in data:
        mj_credits["fast_hours"] = float(data["fast_hours"])
        mj_credits["jobs_since_set"] = 0
    if "relax_hours" in data:
        mj_credits["relax_hours"] = float(data["relax_hours"]) if data["relax_hours"] not in (None, "") else None
    if "plan" in data:
        mj_credits["plan"] = str(data["plan"])
    if "mode" in data and data["mode"] in ("fast", "relax"):
        mj_credits["mode"] = data["mode"]
    mj_credits["last_updated"] = datetime.now().strftime("%d/%m %H:%M")
    save_mj_credits()
    return jsonify({"ok": True})

@app.route("/api/mj/fetch_info", methods=["POST"])
def api_fetch_mj_info():
    """ส่ง /info ไปยัง MJ และพยายาม parse Fast Hours — เรียกจาก UI"""
    def _run():
        fetch_mj_info_and_update()
    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "msg": "ส่ง /info แล้ว กำลัง parse..."})

@app.route("/api/mj_credits/toggle_mode", methods=["POST"])
def api_toggle_mode():
    mj_credits["mode"] = "relax" if mj_credits.get("mode") == "fast" else "fast"
    save_mj_credits()
    return jsonify({"ok": True, "mode": mj_credits["mode"]})

@app.route("/api/bot/status")
def api_bot_status(): return jsonify({**bot_status,"log":bot_log[-30:]})

@app.route("/api/logs")
def api_logs(): return jsonify([l for l in bot_log if l.get("level") != "hidden"])

@app.route("/api/bot/start", methods=["POST"])
def api_bot_start():
    global bot_log
    data = request.json
    if not data.get("jobs"):  return jsonify({"error":"ไม่มี prompt"}),400
    job_id  = str(int(time.time() * 1000))
    job_name = data.get("job_name","").strip()
    auto_delete = bool(data.get("auto_delete_discord", False))
    base_settings = data.get("settings", {})
    base_settings["auto_delete_discord"] = auto_delete
    job_rec = {
        "id":          job_id,
        "created_at":  datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status":      "queued",
        "name":        job_name,
        "description": job_name or (data["jobs"][0]["prompt"][:80] if data["jobs"] else ""),
        "settings":    base_settings,
        "raw_text":    data.get("raw_text",""),
        "all_prompts": data["jobs"],
        "total":       len(data["jobs"]),
        "done":        0,
        "stopped_reason": "",
    }
    jobs_history.insert(0, job_rec)
    save_jobs()
    if bot_status["running"]:
        add_log(f"📋 เพิ่ม job เข้าคิว: {job_rec['description'][:40]}","info")
        return jsonify({"ok":True,"queued":True,"total":len(data["jobs"]),"job_id":job_id})
    add_log("━━━ เริ่ม Session ใหม่ ━━━", "sep")
    global _bot_worker_seq; _bot_worker_seq += 1; _seq = _bot_worker_seq
    threading.Thread(target=bot_worker,
        args=(data["jobs"],float(data.get("delay_min",0)),float(data.get("delay_max",0))),
        kwargs={"job_id": job_id, "pause_every": int(data.get("pause_every",0)), "auto_delete_discord": auto_delete, "worker_seq": _seq},
        daemon=True).start()
    return jsonify({"ok":True,"queued":False,"total":len(data["jobs"]),"job_id":job_id})

@app.route("/api/bot/stop", methods=["POST"])
def api_bot_stop():
    bot_status["running"] = False
    bot_status["paused"]  = False
    return jsonify({"ok":True})

@app.route("/api/bot/pause", methods=["POST"])
def api_bot_pause():
    bot_status["paused"] = True
    return jsonify({"ok":True})

@app.route("/api/bot/resume", methods=["POST"])
def api_bot_resume():
    bot_status["paused"] = False
    return jsonify({"ok":True})

@app.route("/api/bot/restart", methods=["POST"])
def api_bot_restart():
    global bot_log, _bot_worker_seq
    # Invalidate any running worker by bumping the seq BEFORE setting running=False,
    # so that when the old thread next checks stopped() it exits cleanly.
    _bot_worker_seq += 1
    _seq = _bot_worker_seq
    bot_status["running"] = False
    bot_status["paused"]  = False
    # Find the most recently interrupted job (stopped) first, then fall back to queued
    job_rec = None
    for j in jobs_history:
        if j.get("status") in ("running", "stopped", "queued"):
            all_p = j.get("all_prompts", [])
            done  = j.get("done", 0)
            if done < len(all_p):
                job_rec = j
                break
    if not job_rec:
        return jsonify({"error": "ไม่พบ job ที่สามารถรีสตาร์ทได้"}), 400
    all_prompts  = job_rec["all_prompts"]
    done_offset  = job_rec["done"]
    remaining    = all_prompts[done_offset:]
    job_rec["status"]         = "running"
    job_rec["stopped_reason"] = ""
    save_jobs()
    add_log("━━━ Restart Session ━━━", "sep")
    saved = job_rec.get("settings", {})
    threading.Thread(target=bot_worker,
        args=(remaining, float(saved.get("delay_min", 0)), float(saved.get("delay_max", 0))),
        kwargs={"job_id": job_rec["id"], "done_offset": done_offset,
                "pause_every": int(saved.get("pause_every", 0)),
                "auto_delete_discord": bool(saved.get("auto_delete_discord", False)),
                "worker_seq": _seq},
        daemon=True).start()
    add_log(f"🔄 Restart bot: {job_rec.get('description','')[:40]}", "info")
    return jsonify({"ok": True, "job_id": job_rec["id"]})


# ── Gallery routes ────────────────────────────────────────────────────────────
@app.route("/api/gallery")
def api_gallery():
    return jsonify(gallery)

@app.route("/api/gallery/select", methods=["POST"])
def api_gallery_select():
    data     = request.json
    group_id = data.get("group_id")
    idx      = int(data.get("idx", 0))
    for group in gallery:
        if group["id"] == group_id:
            for thumb in group["thumbnails"]:
                if thumb["idx"] == idx:
                    thumb["selected"] = not thumb["selected"]
                    break
            break
    save_gallery()
    return jsonify({"ok":True})

@app.route("/api/gallery/select_date", methods=["POST"])
def api_gallery_select_date():
    data     = request.json
    date     = data.get("date","")
    selected = data.get("selected", True)
    for group in gallery:
        if group["date"] == date and not group.get("preview_expired"):
            for thumb in group["thumbnails"]:
                thumb["selected"] = selected
    save_gallery()
    return jsonify({"ok":True})

@app.route("/api/gallery/clear_selection", methods=["POST"])
def api_gallery_clear_selection():
    for group in gallery:
        for thumb in group.get("thumbnails", []):
            thumb["selected"] = False
    save_gallery()
    return jsonify({"ok": True})

@app.route("/api/gallery/select_failed", methods=["POST"])
def api_gallery_select_failed():
    count = 0
    for group in gallery:
        if group.get("preview_expired"): continue
        for thumb in group.get("thumbnails", []):
            if thumb.get("error"):
                thumb["selected"] = True
                count += 1
    save_gallery()
    return jsonify({"ok": True, "count": count})

@app.route("/api/gallery/deselect_failed", methods=["POST"])
def api_gallery_deselect_failed():
    count = 0
    for group in gallery:
        if group.get("preview_expired"): continue
        for thumb in group.get("thumbnails", []):
            if thumb.get("error") and thumb.get("selected"):
                thumb["selected"] = False
                count += 1
    save_gallery()
    return jsonify({"ok": True, "count": count})

@app.route("/api/gallery/thumb/<group_id>/<int:idx>")
def api_gallery_thumb(group_id, idx):
    for group in gallery:
        if group["id"] == group_id:
            for thumb in group["thumbnails"]:
                if thumb["idx"] == idx:
                    p = PREVIEWS_DIR / group["date"] / thumb["filename"]
                    if p.exists():
                        return send_file(str(p), mimetype="image/jpeg")
    return "Not found", 404

@app.route("/api/gallery/<group_id>", methods=["DELETE"])
def api_gallery_delete_group(group_id):
    global gallery
    for group in gallery:
        if group["id"] == group_id:
            for thumb in group["thumbnails"]:
                p = PREVIEWS_DIR / group["date"] / thumb["filename"]
                try:
                    if p.exists(): p.unlink()
                except Exception:
                    pass
            break
    gallery = [g for g in gallery if g["id"] != group_id]
    save_gallery()
    return jsonify({"ok":True})

@app.route("/api/gallery/<group_id>/<int:idx>", methods=["DELETE"])
def api_gallery_delete_thumb(group_id, idx):
    global gallery
    for group in gallery:
        if group["id"] == group_id:
            for thumb in group["thumbnails"]:
                if thumb["idx"] == idx:
                    p = PREVIEWS_DIR / group["date"] / thumb["filename"]
                    try:
                        if p.exists(): p.unlink()
                    except Exception:
                        pass
            group["thumbnails"] = [t for t in group["thumbnails"] if t["idx"] != idx]
            if not group["thumbnails"]:
                gallery = [g for g in gallery if g["id"] != group_id]
            break
    save_gallery()
    return jsonify({"ok":True})

@app.route("/api/gallery/<group_id>/delete_discord", methods=["POST"])
def api_gallery_delete_discord(group_id):
    for group in gallery:
        if group["id"] == group_id:
            msg_id = group.get("grid_message_id")
            if not msg_id:
                return jsonify({"ok": False, "error": "ไม่มี message_id"})
            deleted = delete_discord_message(msg_id)
            group["discord_deleted"] = True
            save_gallery()
            return jsonify({"ok": True, "deleted": deleted})
    return jsonify({"ok": False, "error": "ไม่พบ group"}), 404

@app.route("/api/gallery/reload", methods=["POST"])
def api_gallery_reload():
    global gallery
    gallery = load_gallery()
    total = sum(len(g.get("thumbnails",[])) for g in gallery)
    return jsonify({"ok":True,"count":total})

# ── Real-ESRGAN Upscale via Gallery ──────────────────────────────────────────
@app.route("/api/gallery/<group_id>/upscale/<int:idx>", methods=["POST"])
def api_gallery_upscale(group_id, idx):
    group = next((g for g in gallery if g["id"] == group_id), None)
    if not group: return jsonify({"error": "ไม่พบ group"}), 404

    thumb = next((t for t in group.get("thumbnails", []) if t["idx"] == idx), None)
    if not thumb: return jsonify({"error": f"ไม่พบรูป idx {idx}"}), 404

    thumb_path = PREVIEWS_DIR / group["date"] / thumb["filename"]
    if not thumb_path.exists():
        return jsonify({"error": "ไม่พบไฟล์ thumbnail"}), 404

    today = datetime.now().strftime("%Y-%m-%d")
    out_dir = SCRIPT_DIR / "processed" / today
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{group_id}_{idx}_upscaled.png"
    out_path = out_dir / fname

    try:
        pimg = realesrgan_upscale(thumb_path)
        pimg.save(str(out_path), format="PNG")
    except Exception as e:
        return jsonify({"error": f"upscale ล้มเหลว: {e}"}), 500

    thumb["upscaled"]      = True
    thumb["upscaled_path"] = str(out_path)
    thumb["upscaled_at"]   = time.time()
    save_gallery()

    return jsonify({"ok": True, "path": str(out_path), "filename": fname})

# ── HD Preview (fetch grid from Discord, crop in-memory, no save) ─────────────
@app.route("/api/gallery/preview_hd/<group_id>/<int:idx>")
def api_preview_hd(group_id, idx):
    group = next((g for g in gallery if g["id"] == group_id), None)
    if not group:
        return "Not found", 404

    # Try fetching the full Discord grid image
    url = group.get("attachment_url", "")
    if url:
        try:
            r = req.get(url, timeout=15)
            if r.status_code == 200:
                grid = Image.open(BytesIO(r.content))
                w, h = grid.size
                hw, hh = w // 2, h // 2
                coords = {1:(0,0,hw,hh), 2:(hw,0,w,hh), 3:(0,hh,hw,h), 4:(hw,hh,w,h)}
                box = coords.get(idx, (0,0,hw,hh))
                crop = grid.crop(box)
                buf = BytesIO()
                if crop.mode in ("RGBA","P"):
                    crop.save(buf, format="PNG")
                    buf.seek(0)
                    return send_file(buf, mimetype="image/png")
                else:
                    crop = crop.convert("RGB")
                    crop.save(buf, format="JPEG", quality=95)
                    buf.seek(0)
                    return send_file(buf, mimetype="image/jpeg")
        except Exception:
            pass

    # Fallback: serve local thumbnail
    for t in group.get("thumbnails", []):
        if t["idx"] == idx:
            p = PREVIEWS_DIR / group["date"] / t["filename"]
            if p.exists():
                return send_file(str(p), mimetype="image/jpeg")
    return "Not found", 404

# ── Download & Process ────────────────────────────────────────────────────────
def _dl_worker():
    global dl_progress
    while True:
        with dl_lock:
            if not dl_batch_queue:
                dl_progress["active"] = False
                break
            batch = dl_batch_queue.pop(0)

        upscale       = batch["upscale"]
        remove_bg     = batch["remove_bg"]
        dpi           = batch["dpi"]
        ai_meta       = batch["ai_meta"]
        output_format = batch["output_format"]
        kw_count      = batch["kw_count"]
        title_len     = batch["title_len"]
        png_dir       = batch["png_dir"]
        jpeg_dir      = batch["jpeg_dir"]
        day_dir       = batch["day_dir"]
        today         = batch["today"]
        csv_rows      = []
        used_titles   = set()

        for group, thumb in batch["items"]:
            thumb["dl_status"] = "downloading"
            save_gallery()
            try:
                message_id = group.get("grid_message_id")
                src = None

                _up_path = thumb.get("upscaled_path")
                _up_at   = thumb.get("upscaled_at", 0)
                _cache_valid = (
                    _up_path and
                    Path(_up_path).exists() and
                    (time.time() - _up_at) < UPSCALE_CACHE_TTL
                )
                if _cache_valid:
                    src = Path(_up_path)
                    add_log(f"✅ ใช้ upscale cache U{thumb['idx']} (< 72h)", "info")

                if src is None:
                    src = PREVIEWS_DIR / group["date"] / thumb["filename"]

                if not src.exists():
                    add_log(f"❌ ไม่พบไฟล์: {src.name}","error")
                    thumb.pop("dl_status", None)
                    thumb["error"] = "ไฟล์ไม่พบ"
                    with dl_lock: dl_progress["done"] += 1
                    save_gallery()
                    continue

                add_log(f"🔧 ประมวลผล: {src.name}","info")
                safe_stem = re.sub(r'[^\x00-\x7F]', '', src.stem) or f"image_{int(time.time())}"

                pimg = None
                if upscale:
                    pimg = realesrgan_upscale(src)
                    add_log("✅ Upscale 4x สำเร็จ","success")
                    if src.name.startswith("mj_") and src.exists():
                        try: src.unlink()
                        except Exception: pass

                if remove_bg:
                    if pimg is not None:
                        tmp_path = png_dir/(safe_stem+"_tmp_upscaled.png")
                        pimg.save(tmp_path, format="PNG")
                        src_for_bg = tmp_path
                    else:
                        src_for_bg = src
                    rb   = remove_bg_local(src_for_bg)
                    if pimg is not None and tmp_path.exists(): tmp_path.unlink()
                    out  = png_dir/(safe_stem+"_nobg.png")
                    pimg = Image.open(BytesIO(rb))
                    dv   = (300,300) if dpi else (72,72)
                    pimg.save(out, format="PNG", dpi=dv)
                    add_log("✅ Remove BG สำเร็จ","success")
                elif dpi:
                    use_ext = ".png" if output_format == "png" else ".jpg"
                    _idir = png_dir if use_ext == ".png" else jpeg_dir
                    out = _idir/(safe_stem+"_300dpi"+use_ext)
                    if pimg is None:
                        pimg = Image.open(src)
                    if pimg.mode in ("RGBA","P"): pimg = pimg.convert("RGB")
                    fmt = "PNG" if output_format == "png" else "JPEG"
                    pimg.save(out, format=fmt, dpi=(300,300), quality=95)
                    add_log("✅ ตั้ง 300dpi สำเร็จ","success")
                else:
                    import shutil
                    use_ext = ".png" if output_format == "png" else ".jpg"
                    fmt_pil = "PNG" if output_format == "png" else "JPEG"
                    _idir = png_dir if use_ext == ".png" else jpeg_dir
                    if pimg is not None:
                        if pimg.mode in ("RGBA","P"): pimg = pimg.convert("RGB")
                        safe_name = re.sub(r'[^\x00-\x7F]', '', src.stem) or f"image_{int(time.time())}"
                        out = _idir/(safe_name+use_ext)
                        pimg.save(out, format=fmt_pil)
                    else:
                        safe_name = re.sub(r'[^\x00-\x7F]', '', src.stem) or f"image_{int(time.time())}"
                        out = _idir/(safe_name+use_ext)
                        src_ext = src.suffix.lower()
                        if (src_ext == use_ext) or (src_ext in (".jpg",".jpeg") and use_ext == ".jpg"):
                            shutil.copy2(src, out)
                        else:
                            pimg = Image.open(src)
                            if pimg.mode in ("RGBA","P"): pimg = pimg.convert("RGB")
                            pimg.save(out, format=fmt_pil)

                meta = None
                if ai_meta:
                    add_log("🤖 AI metadata...","hidden")
                    meta = ai_analyze(out, kw_count, prompt_text=group.get("prompt",""), used_titles=used_titles, title_len=title_len)
                    try:
                        pi = Image.open(out)
                        ed = {"0th":{},"Exif":{},"GPS":{},"1st":{}}
                        ed["0th"][piexif.ImageIFD.ImageDescription] = meta.get('description','').encode("utf-8")
                        ed["0th"][piexif.ImageIFD.XPKeywords] = ", ".join(meta["keywords"]).encode("utf-16-le")
                        ed["0th"][piexif.ImageIFD.XPTitle]    = meta["title"].encode("utf-16-le")
                        if pi.mode in ("RGBA","P"): pi = pi.convert("RGB")
                        pi.save(out, exif=piexif.dump(ed), quality=95, dpi=(300,300) if dpi else (72,72))
                    except: pass
                    try:
                        embed_iptc(out, meta.get("keywords", []), meta.get("title", ""), meta.get("description", ""))
                    except Exception:
                        pass
                    used_titles.add(meta.get("title",""))
                    add_log(f"✅ metadata สำเร็จ","success")
                    add_log(f"✅ Metadata: {meta['title'][:40]}","hidden")

                    raw_title  = meta["title"][:title_len]
                    safe_title = re.sub(r'[^\w\s-]', '', raw_title).strip()
                    safe_title = re.sub(r'\s+', ' ', safe_title)
                    safe_title = re.sub(r'-+', '-', safe_title)
                    if safe_title:
                        new_name = out.parent/(safe_title+out.suffix)
                        counter = 1
                        while new_name.exists() and new_name != out:
                            new_name = out.parent/(f"{safe_title}_{counter}"+out.suffix)
                            counter += 1
                        out.rename(new_name); out = new_name
                        add_log(f"📝 Rename: {out.name}","hidden")

                    csv_rows.append([
                        out.name,
                        meta.get("title",""),
                        meta.get("description",""),
                        ", ".join(meta.get("keywords",[]))
                    ])

                png_copy = None
                if output_format == "both" and out.suffix.lower() != ".png":
                    png_copy = png_dir / out.with_suffix(".png").name
                    Image.open(out).save(png_copy, format="PNG", dpi=(300,300))
                    add_log(f"✅ บันทึก PNG: {png_copy.name}","success")

                add_log(f"✅ บันทึกแล้ว: {out.name}", "success")

                thumb["downloaded"] = True
                thumb["selected"]   = False
                thumb.pop("error", None)
                thumb.pop("dl_status", None)

                if (all(t.get("downloaded") for t in group.get("thumbnails", []))
                        and group.get("grid_message_id")
                        and not group.get("discord_deleted")):
                    delete_discord_message(group["grid_message_id"])
                    group["discord_deleted"] = True
                    add_log("🗑️ ลบ grid message จาก Discord แล้ว (ดาวน์โหลดครบทุก 4 รูป)", "info")

            except Exception as e:
                tb = traceback.format_exc()
                print(f"\n{'='*60}\nERROR: {thumb['filename']}\n{tb}{'='*60}\n", flush=True)
                add_log(f"❌ {thumb['filename']}: {e}","error")
                thumb["error"] = str(e)
                thumb.pop("dl_status", None)
            finally:
                with dl_lock:
                    dl_progress["done"] += 1
                save_gallery()

        if csv_rows:
            csv_path = day_dir / "adobe stock.csv"
            existing_rows = []
            if csv_path.exists():
                with open(csv_path, 'r', newline='', encoding='utf-8-sig') as f:
                    reader = csv.reader(f)
                    next(reader, None)
                    existing_rows = list(reader)
            all_rows = existing_rows + csv_rows
            with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
                writer = csv.writer(f)
                writer.writerow(['Filename','Title','Description','Keywords'])
                writer.writerows(all_rows)
            add_log(f"📄 adobe stock.csv บันทึกแล้ว ({len(all_rows)} รูป)","success")
            add_log(f"📄 บันทึก CSV แล้ว: {csv_path}", "success")


@app.route("/api/download", methods=["POST"])
def api_download():
    global dl_progress
    data = request.json

    selected = []
    for group in gallery:
        if group.get("preview_expired"):
            continue
        for thumb in group.get("thumbnails", []):
            if thumb.get("selected"):
                selected.append((group, thumb))

    if not selected: return jsonify({"error":"ไม่ได้เลือกรูป"}),400

    upscale       = data.get("upscale", True)
    remove_bg     = data.get("remove_bg", False)
    dpi           = data.get("dpi", True)
    ai_meta       = upscale
    output_format = data.get("output_format", "jpeg")
    kw_count      = int(data.get("kw_count", 40))
    title_len     = max(70, min(250, int(data.get("title_len", 70))))

    today    = datetime.now().strftime("%Y-%m-%d")
    day_dir  = FINISH_DIR / today
    png_dir  = day_dir / "png"
    jpeg_dir = day_dir / "jpeg"
    png_dir.mkdir(parents=True, exist_ok=True)
    jpeg_dir.mkdir(parents=True, exist_ok=True)

    for group, thumb in selected:
        thumb["dl_status"] = "queued"
        thumb["selected"]  = False
    save_gallery()

    batch = {
        "items": selected,
        "upscale": upscale, "remove_bg": remove_bg, "dpi": dpi, "ai_meta": ai_meta,
        "output_format": output_format, "kw_count": kw_count,
        "title_len": title_len,
        "png_dir": png_dir, "jpeg_dir": jpeg_dir, "day_dir": day_dir, "today": today,
    }

    with dl_lock:
        dl_batch_queue.append(batch)
        already_active = dl_progress["active"]
        if not already_active:
            dl_progress["done"]  = 0
            dl_progress["total"] = len(selected)
            dl_progress["active"] = True
        else:
            dl_progress["total"] += len(selected)

    if not already_active:
        threading.Thread(target=_dl_worker, daemon=True).start()

    return jsonify({"ok": True, "queued": len(selected), "total": dl_progress["total"]})


@app.route("/api/download/status")
def api_download_status():
    with dl_lock:
        return jsonify(dict(dl_progress))

@app.route("/api/translate", methods=["POST"])
def api_translate():
    text = (request.json or {}).get("text","")
    if not text: return jsonify({"text":""})
    try:
        return jsonify({"text": translate_to_english(text)})
    except Exception as e:
        return jsonify({"error":str(e)}),500

USE_CASE_CONTEXT = {
    # ── ขายภาพ Stock ──────────────────────────────────────────────────────────
    "ภาพทั่วไป/ไลฟ์สไตล์": (
        "lifestyle stock photography, authentic candid moments, natural light, "
        "diverse relatable subjects, commercial microstock quality"
    ),
    "ภาพธุรกิจ/คนทำงาน": (
        "business corporate stock photography, professional office setting, "
        "diverse professionals collaborating, clean modern workspace, editorial quality"
    ),
    "ภาพอาหารและเครื่องดื่ม": (
        "food and beverage stock photography, professional food styling, "
        "appetizing plating, natural or studio lighting, hero shot"
    ),
    "ภาพธรรมชาติ/ภูมิทัศน์": (
        "nature landscape stock photography, scenic panoramic vistas, "
        "golden hour lighting, dramatic sky, high-resolution editorial quality"
    ),
    "ภาพเทคโนโลยี/นวัตกรรม": (
        "technology innovation stock photography, modern devices and interfaces, "
        "digital lifestyle, clean futuristic aesthetic, commercial tech imagery"
    ),
    # ── Print-on-Demand (POD) ──────────────────────────────────────────────────
    "ลายเสื้อยืด/Apparel": (
        "t-shirt apparel graphic design, bold illustration with strong outlines, "
        "flat colors suitable for screen printing, no gradients, isolated on transparent "
        "background, print-on-demand DTG style"
    ),
    "Wall Art/ภาพแขวนผนัง": (
        "fine art wall print, gallery-quality artwork, frameable composition, "
        "rich colors for large format printing, room decor aesthetic, Redbubble poster style"
    ),
    "สติ๊กเกอร์/แพทช์ POD": (
        "sticker or embroidered patch design, bold clean outline, fun colorful graphic, "
        "die-cut sticker style, white border, no background, Redbubble sticker quality"
    ),
    "เคสโทรศัพท์": (
        "phone case wrap design, vibrant all-over pattern or centered graphic, "
        "high contrast colors, modern aesthetic, Redbubble phone case style"
    ),
    "ของที่ระลึก (แก้ว, กระเป๋า)": (
        "merchandise graphic design for mug or tote bag, bold centered or wraparound art, "
        "clean legible design, print-on-demand merchandise quality"
    ),
    # ── E-commerce สินค้า ──────────────────────────────────────────────────────
    "สินค้าบนพื้นหลังขาว": (
        "single product on pure white background, studio strobe lighting, "
        "clean commercial product photography, isolated object, e-commerce Amazon listing style"
    ),
    "Lifestyle shot สินค้า": (
        "product-in-use lifestyle photography, aspirational real-world context, "
        "natural warm setting, product as hero, authentic and relatable"
    ),
    "งานแฮนด์เมด/Etsy style": (
        "handmade artisan product photography, warm natural tones, rustic wood or linen surface, "
        "craft aesthetic, Etsy marketplace style, cozy and inviting"
    ),
    "Mockup/แพ็คเกจจิ้ง": (
        "product packaging mockup, clean brand identity presentation, "
        "professional unboxing aesthetic, high-end packaging photography"
    ),
    # ── โซเชียลมีเดีย ──────────────────────────────────────────────────────────
    "Instagram/Facebook Post": (
        "Instagram Facebook social media post, square 1:1 format, "
        "vibrant eye-catching composition, bold color palette, high engagement visual"
    ),
    "Stories/Reels Thumbnail": (
        "vertical 9:16 social media story or Reels thumbnail, "
        "mobile-first bold design, dramatic or curiosity-inducing visual, "
        "space for text overlay at top and bottom"
    ),
    "Pinterest": (
        "Pinterest pin image, tall 2:3 vertical format, "
        "inspirational aspirational aesthetic, save-worthy lifestyle visual, "
        "warm tones, soft natural lighting"
    ),
    "LinkedIn/Professional": (
        "LinkedIn professional banner or post visual, "
        "corporate clean aesthetic, authoritative and trustworthy, "
        "modern business design"
    ),
    # ── คอนเทนต์ดิจิทัล ───────────────────────────────────────────────────────
    "YouTube Thumbnail": (
        "YouTube video thumbnail, 16:9 wide format, high contrast bold colors, "
        "dramatic or expressive focal point, large text space, clickbait-worthy visual"
    ),
    "Blog/Article Featured Image": (
        "blog article header featured image, wide 16:9 editorial illustration, "
        "thematic and atmospheric, content marketing visual, readable at small size"
    ),
    "Podcast Cover": (
        "podcast cover art, square 1:1 format, bold atmospheric branding, "
        "moody or energetic mood, clear at thumbnail size, audio show identity"
    ),
    "สไลด์/Presentation": (
        "presentation keynote slide background or visual, "
        "clean minimal professional layout, data-friendly negative space, "
        "corporate or creative aesthetic"
    ),
    # ── สิ่งพิมพ์ ──────────────────────────────────────────────────────────────
    "ปกหนังสือ/E-book": (
        "book or ebook cover design, compelling narrative visual, "
        "generous typographic space at top and bottom, publishing industry quality, "
        "genre-appropriate mood and lighting"
    ),
    "โปสเตอร์/ป้าย": (
        "poster or signage design, large format print quality, "
        "bold graphic impact, high resolution, strong visual hierarchy, "
        "ample space for headline text"
    ),
    "การ์ดอวยพร": (
        "greeting card design, celebratory or heartfelt visual, "
        "warm joyful aesthetic, suitable for gifting, "
        "clean composition with text space"
    ),
    "ปฏิทิน/Planner": (
        "calendar or planner photography or illustration, "
        "monthly seasonal theme, beautiful scenic or inspirational subject, "
        "space for date grid below"
    ),
    "โบรชัวร์/Flyer": (
        "brochure or flyer design visual, promotional print material, "
        "informational layout with text areas, clean commercial print quality"
    ),
    # ── เว็บไซต์และแอป ─────────────────────────────────────────────────────────
    "Hero Image/Banner": (
        "website hero banner image, wide cinematic composition, "
        "atmospheric depth with negative space for headline overlay, "
        "modern web design aesthetic"
    ),
    "Background/Pattern เว็บ": (
        "seamless tileable web background or surface pattern, "
        "subtle or bold repeating motif, scalable design, "
        "suitable for website or app UI"
    ),
    "Icon/UI Element": (
        "UI icon or interface element, flat minimal vector style, "
        "simple universally understood symbol, clean pixel-perfect design, "
        "app or web interface quality"
    ),
    "Illustration ประกอบบทความ": (
        "editorial blog illustration, article accompanying artwork, "
        "conceptual metaphorical visual, clean modern digital illustration style"
    ),
    # ── งานศิลปะและดิจิทัลอาร์ต ───────────────────────────────────────────────
    "Fine Art/Abstract": (
        "fine art abstract painting, gallery exhibition quality, "
        "expressive non-representational composition, contemporary art aesthetic, "
        "bold or subtle color palette"
    ),
    "Character/Illustration": (
        "character concept art or editorial illustration, "
        "detailed expressive figure, storytelling visual, "
        "professional digital illustration quality"
    ),
    "Pattern Design": (
        "surface pattern design for textiles or wallpaper, "
        "seamless repeating motif, decorative botanical or geometric or abstract pattern, "
        "fabric print quality"
    ),
    "Logo Concept/Mascot": (
        "logo or mascot concept art, clean minimal symbol or friendly character, "
        "brand identity design, vector-friendly style, memorable and versatile mark"
    ),
    # ── ส่วนตัว ────────────────────────────────────────────────────────────────
    "Wallpaper Desktop/Mobile": (
        "stunning desktop or mobile wallpaper, ultra-high resolution, "
        "breathtaking scenery or abstract art, 4K quality, "
        "no text no clutter"
    ),
    "Profile Picture/Avatar": (
        "profile picture or avatar portrait, face as focal point, "
        "stylized or photorealistic, expressive and appealing, "
        "suitable for social media profile"
    ),
    "Zoom Background": (
        "Zoom virtual meeting background, professional or creative office-like setting, "
        "clean uncluttered backdrop, good depth of field blur, "
        "non-distracting during video calls"
    ),
    # ── LINE Creators ──────────────────────────────────────────────────────────
    "สติ๊กเกอร์ LINE": (
        "LINE sticker design, cute kawaii chibi character with expressive face, "
        "thick bold black outline, pure white background, simple flat colors, "
        "single character per frame, emoticon-style expression, "
        "clean at 370x320px, LINE Creators Market style"
    ),
    "อีโมจิ LINE": (
        "LINE emoji design, tiny expressive face icon, super simple bold outline, "
        "cute kawaii style, clear and readable at very small 180x180px size, "
        "flat colors, pure white background, single expression per icon"
    ),
}

@app.route("/api/generate_prompts", methods=["POST"])
def api_generate_prompts():
    data   = request.json
    mode   = data.get("mode","ai-full")
    count  = int(data.get("count",10))

    if mode == "describe":
        desc     = translate_to_english(data.get("description",""))
        use_case = data.get("use_case","")
        extra    = translate_to_english(data.get("extra","")) if data.get("extra","") else ""
        ctx      = USE_CASE_CONTEXT.get(use_case,"")
        ctx_line = f"Use case context: {ctx}\n" if ctx else ""
        ext_line = f"Additional details: {extra}\n" if extra else ""
        prompt   = (f'Generate {count} unique Midjourney image generation prompts.\n'
                    f'Image description: {desc}\n'
                    f'{ctx_line}{ext_line}'
                    f'Each prompt should be detailed and in English, suitable for Midjourney v7.\n'
                    f'Return ONLY a JSON array of {count} strings.')

    elif mode == "image-ref":
        b64      = data.get("image","")
        use_case = data.get("use_case","")
        extra    = translate_to_english(data.get("extra","")) if data.get("extra","") else ""
        ctx      = USE_CASE_CONTEXT.get(use_case,"")
        vision_q = ("Describe this image in detail for use as a Midjourney prompt reference. "
                    "Focus on subject, style, lighting, colors, and composition. "
                    "Return 2-3 sentences in English only.")
        rv = llm_client.chat.completions.create(model=LLM_MODEL,
            messages=[{"role":"user","content":[
                {"type":"image_url","image_url":{"url":f"data:image/jpeg;base64,{b64}"}},
                {"type":"text","text":vision_q}]}],
            max_tokens=300, temperature=0.5)
        img_desc = rv.choices[0].message.content.strip()
        ctx_line = f"Use case context: {ctx}\n" if ctx else ""
        ext_line = f"Additional details: {extra}\n" if extra else ""
        prompt   = (f'Generate {count} unique Midjourney prompts inspired by this image description:\n'
                    f'"{img_desc}"\n'
                    f'{ctx_line}{ext_line}'
                    f'Return ONLY a JSON array of {count} strings.')

    elif mode == "ai-help":
        template = translate_template(data.get("template",""))
        use_case = data.get("use_case","")
        extra    = translate_to_english(data.get("extra","")) if data.get("extra","") else ""
        ctx      = USE_CASE_CONTEXT.get(use_case,"")
        ctx_line = f"Use case context: {ctx}\n" if ctx else ""
        ext_line = f"Additional details: {extra}\n" if extra else ""
        prompt   = (f'Generate {count} unique Midjourney prompts based on template: "{template}"\n'
                    f'{ctx_line}{ext_line}'
                    f'Fill [ ] with creative values.\nReturn ONLY a JSON array of {count} strings.')

    else:
        cat   = data.get("category","Objects & Products")
        style = data.get("style","")
        prompt = (f'Generate {count} unique professional Midjourney prompts for Adobe Stock.\n'
                  f'Category: {cat}\n'
                  f'{f"Style: {style}" if style else ""}\n'
                  f'Return ONLY a JSON array of {count} strings.')

    r = llm_client.chat.completions.create(model=LLM_MODEL,
        messages=[{"role":"user","content":prompt}],max_tokens=2000,temperature=0.9)
    raw = r.choices[0].message.content.strip()
    raw = re.sub(r"^```(?:json)?","",raw,flags=re.MULTILINE).strip()
    raw = re.sub(r"```$","",raw,flags=re.MULTILINE).strip()
    return jsonify({"prompts":json.loads(raw)[:count]})

# ── Jobs management ───────────────────────────────────────────────────────────
def build_prompt(text, settings):
    pfx     = settings.get("prefix", "")
    _ratios = settings.get("ratios") or [settings.get("ratio", "1:1")]
    ratio   = random.choice(_ratios) if isinstance(_ratios, list) and _ratios else "1:1"
    ver     = str(settings.get("mj_ver", "7"))
    spd     = settings.get("mj_spd", "none")
    neg     = settings.get("negative", "")
    stylize = int(settings.get("stylize", 100))
    weird   = int(settings.get("weird", 0))
    chaos   = int(settings.get("chaos", 0))
    extra   = settings.get("mj_params", "")
    p = f"{pfx} {text}" if pfx else text
    p += f" --ar {ratio}"
    if ver == "niji 6": p += " --niji 6"
    elif ver: p += f" --v {ver}"
    if spd == "relax":   p += " --relax"
    elif spd == "fast":  p += " --fast"
    if neg:              p += f" --no {neg}"
    if stylize != 100:   p += f" --stylize {stylize}"
    if weird   > 0:      p += f" --weird {weird}"
    if chaos   > 0:      p += f" --chaos {chaos}"
    if extra:            p += f" {extra}"
    return p

@app.route("/api/jobs")
def api_jobs_list():
    return jsonify(jobs_history)

@app.route("/api/jobs/<job_id>", methods=["DELETE"])
def api_job_delete(job_id):
    global jobs_history
    jobs_history = [j for j in jobs_history if j["id"] != job_id]
    save_jobs()
    return jsonify({"ok": True})

@app.route("/api/jobs/<job_id>", methods=["PUT"])
def api_job_edit(job_id):
    data = request.json or {}
    for j in jobs_history:
        if j["id"] == job_id:
            if "name"        in data: j["name"]        = data["name"]
            if "raw_text"    in data: j["raw_text"]    = data["raw_text"]
            if "description" in data: j["description"] = data["description"]
            if "settings"    in data:
                j["settings"] = {**j.get("settings", {}), **data["settings"]}
            if "raw_text" in data or "settings" in data:
                s      = j.get("settings", {})
                repeat = max(1, int(s.get("repeat", 1)))
                lines  = [l.strip() for l in j["raw_text"].split("\n") if l.strip()]
                j["all_prompts"] = [{"prompt": build_prompt(line, s)}
                                    for line in lines for _ in range(repeat)]
                j["total"] = len(j["all_prompts"])
            save_jobs()
            return jsonify({"ok": True})
    return jsonify({"error": "Not found"}), 404

@app.route("/api/jobs/<job_id>/copy", methods=["POST"])
def api_job_copy(job_id):
    src = next((j for j in jobs_history if j["id"] == job_id), None)
    if not src: return jsonify({"error": "Not found"}), 404
    import copy as _copy
    new_job = _copy.deepcopy(src)
    new_job["id"]         = str(int(time.time() * 1000))
    new_job["created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_job["status"]     = "stopped"
    new_job["done"]       = 0
    new_job["stopped_reason"] = ""
    jobs_history.insert(0, new_job)
    save_jobs()
    return jsonify({"ok": True, "id": new_job["id"]})

@app.route("/api/jobs/<job_id>/continue", methods=["POST"])
def api_job_continue(job_id):
    global bot_log
    data    = request.json or {}
    job_rec = next((j for j in jobs_history if j["id"] == job_id), None)
    if not job_rec: return jsonify({"error":"ไม่พบ job"}),404
    all_prompts = job_rec.get("all_prompts",[])
    if not all_prompts: return jsonify({"error":"ไม่มีข้อมูล prompt (job เก่าไม่รองรับ)"}),400
    done_offset = job_rec["done"] if job_rec["done"] < len(all_prompts) else 0
    remaining   = all_prompts[done_offset:]
    if not remaining: return jsonify({"error":"ไม่มี prompt ที่เหลือ"}),400
    job_rec["status"]         = "queued"
    job_rec["stopped_reason"] = ""
    job_rec["done"]           = done_offset
    save_jobs()
    if bot_status["running"]:
        add_log(f"📋 เพิ่ม job เข้าคิว: {job_rec.get('description','')[:40]}","info")
        return jsonify({"ok":True,"queued":True,"total":len(all_prompts),"job_id":job_id})
    add_log("━━━ Continue Job ━━━", "sep")
    saved = job_rec.get("settings", {})
    global _bot_worker_seq; _bot_worker_seq += 1; _seq = _bot_worker_seq
    threading.Thread(target=bot_worker,
        args=(remaining, float(data.get("delay_min", saved.get("delay_min",0))), float(data.get("delay_max", saved.get("delay_max",0)))),
        kwargs={"job_id": job_id, "done_offset": done_offset, "pause_every": int(data.get("pause_every", saved.get("pause_every",0))), "worker_seq": _seq},
        daemon=True).start()
    return jsonify({"ok":True,"queued":False,"total":len(all_prompts),"job_id":job_id})

# ── Finish files ─────────────────────────────────────────────────────────────
@app.route("/api/finish/files")
def api_finish_files():
    batches = []
    if FINISH_DIR.exists():
        for date_dir in sorted(FINISH_DIR.iterdir(), reverse=True):
            if not date_dir.is_dir(): continue
            for batch_dir in sorted(date_dir.iterdir(), reverse=True):
                if not batch_dir.is_dir(): continue
                files = []
                for f in sorted(batch_dir.iterdir()):
                    if f.is_file():
                        files.append({
                            "name":     f.name,
                            "size_kb":  round(f.stat().st_size / 1024),
                            "is_csv":   f.suffix.lower() == ".csv",
                            "path":     f"{date_dir.name}/{batch_dir.name}/{f.name}",
                        })
                if files:
                    batches.append({"date": date_dir.name, "batch": batch_dir.name, "files": files})
    return jsonify(batches)

@app.route("/api/finish/serve/<path:filepath>")
def api_finish_serve(filepath):
    from flask import abort
    safe = (FINISH_DIR / filepath).resolve()
    if not str(safe).startswith(str(FINISH_DIR.resolve())):
        abort(403)
    if not safe.exists():
        return "Not found", 404
    return send_file(str(safe), as_attachment=True)

# ── Create Metadata Only ──────────────────────────────────────────────────────
METADATA_ONLY_DIR = SCRIPT_DIR / "uploads" / "metadata_only"
metadata_only_sessions = {}

def metadata_only_pipeline(session_id, kw_count, title_len, remove_bg):
    session = metadata_only_sessions[session_id]
    session_dir = METADATA_ONLY_DIR / session_id
    files = sorted(
        f for f in session_dir.iterdir()
        if f.is_file() and f.suffix.lower() in ('.jpg', '.jpeg', '.png')
    )
    today = datetime.now().strftime("%Y-%m-%d")
    total = len(files)
    session["total"] = total
    session["done"] = 0

    def slog(msg, level="info"):
        add_log(msg, level)
        session.setdefault("log", []).append({
            "msg": msg, "level": level,
            "time": datetime.now().strftime("%H:%M:%S")
        })

    csv_rows = []
    processed_files = []

    for i, img_path in enumerate(files):
        slog(f"🤖 ({i+1}/{total}) วิเคราะห์ {img_path.name}", "info")
        try:
            meta = ai_analyze(img_path, kw_count, title_len=title_len)

            # Remove background (rembg local)
            if remove_bg:
                try:
                    slog(f"✂️ ตัดพื้นหลัง {img_path.name}", "info")
                    png_bytes = remove_bg_local(img_path)
                    new_path = img_path.with_suffix('.png')
                    new_path.write_bytes(png_bytes)
                    if img_path != new_path and img_path.exists():
                        img_path.unlink()
                    img_path = new_path
                    slog(f"✅ ตัดพื้นหลังสำเร็จ", "success")
                except Exception as ex:
                    slog(f"⚠️ Remove BG ล้มเหลว: {ex}", "warn")

            # Embed EXIF
            try:
                pi = Image.open(img_path)
                ed = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}
                ed["0th"][piexif.ImageIFD.ImageDescription] = meta.get('description', '').encode("utf-8")
                ed["0th"][piexif.ImageIFD.XPKeywords] = ", ".join(meta["keywords"]).encode("utf-16-le")
                ed["0th"][piexif.ImageIFD.XPTitle] = meta["title"].encode("utf-16-le")
                if pi.mode in ("RGBA", "P"): pi = pi.convert("RGB")
                pi.save(img_path, exif=piexif.dump(ed), quality=95)
            except Exception as ex:
                slog(f"⚠️ EXIF embed ล้มเหลว: {ex}", "warn")

            # Embed IPTC
            try:
                embed_iptc(img_path, meta.get("keywords", []), meta.get("title", ""), meta.get("description", ""))
            except Exception:
                pass

            # Rename based on AI title
            raw_title = meta["title"][:title_len]
            safe_title = re.sub(r'[^\w\s-]', '', raw_title).strip()
            safe_title = re.sub(r'\s+', ' ', safe_title)
            safe_title = re.sub(r'-+', '-', safe_title)
            if safe_title:
                new_path = session_dir / (safe_title + img_path.suffix)
                counter = 1
                while new_path.exists() and new_path != img_path:
                    new_path = session_dir / (f"{safe_title}_{counter}" + img_path.suffix)
                    counter += 1
                img_path.rename(new_path)
                img_path = new_path

            csv_rows.append([
                img_path.name,
                meta.get("title", ""),
                meta.get("description", ""),
                ", ".join(meta.get("keywords", []))
            ])
            processed_files.append(img_path)
            session["done"] = i + 1
            slog(f"✅ {img_path.name[:40]}: {meta['title'][:40]}", "success")

        except Exception as e:
            slog(f"❌ {img_path.name}: {e}", "error")
            session["done"] = i + 1

    # Write CSV — persistent day-level accumulator in Finish/YYYY-MM-DD/metadata/
    csv_dir = FINISH_DIR / today / "metadata"
    csv_dir.mkdir(parents=True, exist_ok=True)
    csv_path = csv_dir / f"{today} metadata.csv"
    if csv_rows:
        existing_rows = []
        if csv_path.exists():
            with open(csv_path, 'r', newline='', encoding='utf-8-sig') as f:
                reader = csv.reader(f)
                next(reader, None)  # skip header
                existing_rows = list(reader)
        all_rows = existing_rows + csv_rows
        with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow(['Filename', 'Title', 'Description', 'Keywords'])
            writer.writerows(all_rows)
        slog(f"📄 CSV อัพเดทแล้ว ({len(all_rows)} รูปรวม)", "success")

    import shutil
    for f in list(session_dir.iterdir()):
        shutil.move(str(f), str(csv_dir / f.name))
    try:
        session_dir.rmdir()
    except Exception:
        pass
    slog(f"📁 บันทึกไว้ที่ Finish/{today}/metadata/", "success")

    slog("🎉 Create Metadata เสร็จสมบูรณ์", "success")


@app.route("/api/metadata-only/process", methods=["POST"])
def api_metadata_only_process():
    files = request.files.getlist("files")
    if not files or not any(f.filename for f in files):
        return jsonify({"error": "ไม่มีไฟล์"}), 400
    kw_count   = int(request.form.get("kw_count", 40))
    title_len  = int(request.form.get("title_length", 70))
    remove_bg  = request.form.get("remove_bg", "false").lower() == "true"

    session_id = str(int(time.time() * 1000))
    session_dir = METADATA_ONLY_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    saved_count = 0
    for f in files:
        if not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in ('.jpg', '.jpeg', '.png'):
            continue
        safe_name = re.sub(r'[^\w\s.-]', '_', Path(f.filename).name)
        safe_name = re.sub(r'\s+', '_', safe_name)
        dest = session_dir / safe_name
        stem, sfx = Path(safe_name).stem, Path(safe_name).suffix
        counter = 1
        while dest.exists():
            dest = session_dir / f"{stem}_{counter}{sfx}"
            counter += 1
        f.save(str(dest))
        saved_count += 1

    if saved_count == 0:
        session_dir.rmdir()
        return jsonify({"error": "ไม่มีไฟล์ JPEG/PNG"}), 400

    metadata_only_sessions[session_id] = {
        "status": "running", "done": 0, "total": saved_count, "log": []
    }

    def run():
        try:
            metadata_only_pipeline(session_id, kw_count, title_len, remove_bg)
            metadata_only_sessions[session_id]["status"] = "done"
        except Exception as e:
            add_log(f"❌ Create Metadata ล้มเหลว: {e}", "error")
            metadata_only_sessions[session_id]["status"] = "error"

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"ok": True, "session_id": session_id})


@app.route("/api/metadata-only/status/<session_id>")
def api_metadata_only_status(session_id):
    if not re.match(r'^\d+$', session_id):
        from flask import abort; abort(403)
    s = metadata_only_sessions.get(session_id)
    if not s:
        return jsonify({"status": "not_found"}), 404
    return jsonify({
        "status":  s.get("status", "unknown"),
        "done":    s.get("done", 0),
        "total":   s.get("total", 0),
        "log":     s.get("log", [])[-20:]
    })


# ── Startup auto-resume ───────────────────────────────────────────────────────
def _startup_auto_resume():
    time.sleep(1.5)
    # Priority 1: job ที่ถูก interrupt โดยการ restart
    job_rec = next(
        (j for j in jobs_history
         if j.get("status") == "stopped"
         and j.get("stopped_reason") == "แอปรีสตาร์ท"
         and j.get("done", 0) < len(j.get("all_prompts", []))),
        None
    )
    # Priority 2: oldest queued job (FIFO)
    if not job_rec:
        job_rec = next(
            (j for j in reversed(jobs_history)
             if j.get("status") == "queued"
             and j.get("done", 0) < len(j.get("all_prompts", []))),
            None
        )
    if not job_rec:
        return
    done_offset = job_rec["done"]
    remaining   = job_rec["all_prompts"][done_offset:]
    job_rec["status"]         = "running"
    job_rec["stopped_reason"] = ""
    save_jobs()
    saved = job_rec.get("settings", {})
    add_log("━━━ Auto-Resume หลังรีสตาร์ท ━━━", "sep")
    add_log(f"🔄 รันต่ออัตโนมัติ: {job_rec.get('description','')[:40]}", "info")
    global _bot_worker_seq; _bot_worker_seq += 1; _seq = _bot_worker_seq
    threading.Thread(target=bot_worker,
        args=(remaining, float(saved.get("delay_min", 0)), float(saved.get("delay_max", 0))),
        kwargs={"job_id": job_rec["id"], "done_offset": done_offset,
                "pause_every": int(saved.get("pause_every", 0)),
                "auto_delete_discord": bool(saved.get("auto_delete_discord", False)),
                "worker_seq": _seq},
        daemon=True).start()

threading.Thread(target=_startup_auto_resume, daemon=True).start()

# ── Run ───────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("="*50)
    print("  🖼️  PromptPix Web App")
    print("="*50)
    print("  เปิด Browser: http://localhost:8080")
    print("  กด Ctrl+C เพื่อหยุด")
    print("="*50)
    app.run(debug=False, host="0.0.0.0", port=8080)
