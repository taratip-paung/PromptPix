#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
========================================================
  PromptPix — Midjourney Bot (Step 4) — Fixed
  ส่ง /imagine ผ่าน Discord Interaction API จริงๆ
========================================================
"""

import os, sys, time, random, json, re, subprocess
from pathlib import Path
from datetime import datetime

def install_if_missing(packages):
    import importlib
    for pkg in packages:
        try: importlib.import_module(pkg)
        except ImportError:
            print(f"📦 กำลังติดตั้ง {pkg} ...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", pkg, "-q"])

install_if_missing(["requests"])
import requests

SCRIPT_DIR = Path(__file__).parent

# ── Midjourney Bot constants (ดึงจาก DevTools) ───────────────────────────────
MJ_APPLICATION_ID  = "936929561302675456"
MJ_COMMAND_ID      = "938956540159881230"
MJ_COMMAND_VERSION = "1237876415471554623"


def load_env() -> dict:
    env = {}
    env_file = SCRIPT_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def get_config() -> dict:
    env = load_env()
    token = env.get("DISCORD_TOKEN", "").strip()
    if not token:
        print("\n🔑 ไม่พบ DISCORD_TOKEN")
        token = input("   วาง Discord Token: ").strip()
        with open(SCRIPT_DIR / ".env", "a") as f:
            f.write(f"\nDISCORD_TOKEN={token}\n")

    channel_id = env.get("DISCORD_CHANNEL_ID", "").strip()
    if not channel_id:
        print("\n📋 ไม่พบ DISCORD_CHANNEL_ID")
        channel_id = input("   วาง Channel ID: ").strip()
        with open(SCRIPT_DIR / ".env", "a") as f:
            f.write(f"DISCORD_CHANNEL_ID={channel_id}\n")

    guild_id = env.get("DISCORD_GUILD_ID", "").strip()
    if not guild_id:
        print("\n🏠 ไม่พบ DISCORD_GUILD_ID")
        guild_id = input("   วาง Guild ID (Server ID): ").strip()
        with open(SCRIPT_DIR / ".env", "a") as f:
            f.write(f"DISCORD_GUILD_ID={guild_id}\n")

    session_id = env.get("DISCORD_SESSION_ID", "").strip()
    if not session_id:
        print("\n🔐 ไม่พบ DISCORD_SESSION_ID")
        session_id = input("   วาง Session ID: ").strip()
        with open(SCRIPT_DIR / ".env", "a") as f:
            f.write(f"DISCORD_SESSION_ID={session_id}\n")

    return {
        "token":      token,
        "channel_id": channel_id,
        "guild_id":   guild_id,
        "session_id": session_id,
    }


def get_headers(token: str) -> dict:
    return {
        "Authorization": token,
        "Content-Type":  "application/json",
        "User-Agent":    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/124.0.0.0 Safari/537.36",
        "X-Discord-Locale": "en-US",
    }


def generate_nonce() -> str:
    """สร้าง nonce แบบ Discord จริงๆ"""
    import time as t
    return str(int(t.time() * 1000) << 22)


def send_typing(token: str, channel_id: str):
    url = f"https://discord.com/api/v9/channels/{channel_id}/typing"
    requests.post(url, headers=get_headers(token))
    time.sleep(random.uniform(2.0, 3.5))


def send_imagine(config: dict, prompt: str) -> bool:
    """ส่ง /imagine ผ่าน Discord Interaction API จริงๆ"""
    token      = config["token"]
    channel_id = config["channel_id"]
    guild_id   = config["guild_id"]
    session_id = config["session_id"]

    # จำลองการพิมพ์ก่อน
    send_typing(token, channel_id)

    url     = "https://discord.com/api/v9/interactions"
    nonce   = generate_nonce()
    payload = {
        "type": 2,
        "application_id": MJ_APPLICATION_ID,
        "guild_id":       guild_id,
        "channel_id":     channel_id,
        "session_id":     session_id,
        "nonce":          nonce,
        "analytics_location": "slash_ui",
        "data": {
            "version": MJ_COMMAND_VERSION,
            "id":      MJ_COMMAND_ID,
            "name":    "imagine",
            "type":    1,
            "options": [{"type": 3, "name": "prompt", "value": prompt}],
            "application_command": {
                "id":                        MJ_COMMAND_ID,
                "application_id":            MJ_APPLICATION_ID,
                "version":                   MJ_COMMAND_VERSION,
                "default_member_permissions": None,
                "type":                      1,
                "nsfw":                      False,
                "name":                      "imagine",
                "description":               "Create images with Midjourney",
                "dm_permission":             True,
                "contexts":                  [0, 1, 2],
                "options": [{
                    "type":        3,
                    "name":        "prompt",
                    "description": "The prompt to imagine",
                    "required":    True,
                }],
            },
            "attachments": [],
        },
    }

    resp = requests.post(url, headers=get_headers(token), json=payload)
    if resp.status_code == 204:
        print(f"   ✅ ส่ง /imagine สำเร็จ!")
        return True
    else:
        print(f"   ❌ ส่งไม่สำเร็จ: {resp.status_code}")
        print(f"   {resp.text[:300]}")
        return False


def get_latest_messages(token: str, channel_id: str, limit: int = 10) -> list:
    url  = f"https://discord.com/api/v9/channels/{channel_id}/messages?limit={limit}"
    resp = requests.get(url, headers=get_headers(token))
    if resp.status_code == 200:
        return resp.json()
    return []


def find_completed_image(messages: list, prompt_keyword: str) -> dict | None:
    """หารูปที่เสร็จแล้วจาก Midjourney Bot"""
    keyword = prompt_keyword.lower()[:20]

    for msg in messages:
        author   = msg.get("author", {})
        username = author.get("username", "").lower()

        # ตรวจว่าเป็นข้อความจาก Midjourney Bot
        if "midjourney" not in username:
            continue

        content     = msg.get("content", "").lower()
        attachments = msg.get("attachments", [])

        # รูปที่เสร็จแล้วจะมี ** รอบ prompt และมี attachment
        if "**" in content and attachments and keyword in content:
            # ตรวจว่าไม่ใช่ progress (progress จะไม่มี attachment รูปจริง)
            for att in attachments:
                if att.get("width", 0) > 100:   # รูปจริงจะกว้างกว่า 100px
                    return {
                        "message_id":  msg["id"],
                        "attachments": attachments,
                        "content":     content,
                    }
    return None


def download_image(url: str, save_path: Path) -> bool:
    try:
        resp = requests.get(url, stream=True, timeout=60)
        if resp.status_code == 200:
            save_path.write_bytes(resp.content)
            return True
    except Exception as e:
        print(f"   ⚠️  Download error: {e}")
    return False


def choose_settings() -> dict:
    print("\n" + "─" * 58)
    print("⚙️  ตั้งค่า Midjourney")
    print("─" * 58)

    print("\n📐 สัดส่วนภาพ:")
    print("   1 = 1:1  (สี่เหลี่ยมจัตุรัส)")
    print("   2 = 16:9 (แนวนอน)")
    print("   3 = 9:16 (แนวตั้ง)")
    print("   4 = 4:3  (มาตรฐาน)")
    while True:
        c = input("   เลือก (1/2/3/4): ").strip()
        ratios = {"1": "1:1", "2": "16:9", "3": "9:16", "4": "4:3"}
        if c in ratios: ratio = ratios[c]; break
        print("   ⚠️  พิมพ์ 1-4")

    print("\n🎨 Version:")
    print("   1 = v6.1  (สมจริงสุด)")
    print("   2 = v7    (ใหม่สุด)")
    print("   3 = niji 6 (อนิเมะ)")
    while True:
        c = input("   เลือก (1/2/3): ").strip()
        versions = {"1": "6.1", "2": "7", "3": "niji 6"}
        if c in versions: version = versions[c]; break
        print("   ⚠️  พิมพ์ 1-3")

    return {"ratio": ratio, "version": version}


def build_prompt(user_prompt: str, settings: dict) -> str:
    parts = [user_prompt, f"--ar {settings['ratio']}"]
    if settings["version"] == "niji 6":
        parts.append("--niji 6")
    else:
        parts.append(f"--v {settings['version']}")
    return " ".join(parts)


def get_output_folder() -> Path:
    today  = datetime.now().strftime("%Y-%m-%d")
    folder = SCRIPT_DIR / "downloads" / today
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def print_banner():
    print("=" * 58)
    print("  🤖  PromptPix — Midjourney Bot")
    print("=" * 58)
    print("  พิมพ์ prompt → ส่ง /imagine → รอรูป → ดาวน์โหลด")
    print("=" * 58)


def main():
    print_banner()

    config   = get_config()
    settings = choose_settings()
    output_folder = get_output_folder()

    print(f"\n✅ พร้อมใช้งาน")
    print(f"   สัดส่วน : {settings['ratio']}")
    print(f"   Version : v{settings['version']}")
    print(f"   บันทึกที่: downloads/{datetime.now().strftime('%Y-%m-%d')}/")
    print(f"\n{'─'*58}")
    print("📝 พิมพ์ prompt ภาษาอังกฤษ (พิมพ์ 'exit' เพื่อออก)")
    print(f"{'─'*58}")

    job_count = 0

    while True:
        print()
        user_input = input("🖊️  Prompt: ").strip()

        if user_input.lower() in ("exit", "quit", "q", "ออก"):
            print("\n👋 ออกจากโปรแกรม")
            break
        if not user_input:
            continue

        full_prompt = build_prompt(user_input, settings)
        print(f"\n📤 Prompt: {full_prompt}")

        # หน่วงเวลาสุ่ม Anti-ban
        if job_count > 0:
            delay = random.uniform(4.5, 7.0)
            print(f"   ⏳ รอ {delay:.1f}s (Anti-ban)...")
            time.sleep(delay)

        ok = send_imagine(config, full_prompt)
        if not ok:
            continue

        job_count += 1
        print(f"\n⏳ รอ Midjourney เจนรูป... (Relax ~3-10 นาที)")
        print(f"   กด Ctrl+C เพื่อหยุดรอ")

        waited   = 0
        max_wait = 600   # 10 นาที
        interval = 15
        found    = False

        try:
            while waited < max_wait:
                time.sleep(interval)
                waited += interval
                print(f"   🔍 ตรวจสอบ... ({waited}s)")

                messages = get_latest_messages(config["token"], config["channel_id"])
                result   = find_completed_image(messages, user_input[:20])

                if result:
                    print(f"\n   🎉 รูปเสร็จแล้ว! กำลังดาวน์โหลด...")
                    for j, att in enumerate(result["attachments"], 1):
                        filename  = att.get("filename", f"mj_{datetime.now().strftime('%H%M%S')}_{j}.png")
                        save_path = output_folder / filename
                        if download_image(att["url"], save_path):
                            size_mb = save_path.stat().st_size / 1024 / 1024
                            print(f"   ✅ {filename} ({size_mb:.1f} MB)")
                    found = True
                    break

        except KeyboardInterrupt:
            print("\n   ⏸️  หยุดรอ")
            continue

        if not found:
            print(f"\n   ⚠️  รอนานเกิน {max_wait//60} นาที")
            print(f"   ตรวจสอบ Discord ด้วยตัวเองนะครับ")

        print(f"\n{'─'*58}")
        print(f"📁 {output_folder}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n⛔ หยุดการทำงาน")
    except Exception as e:
        print(f"\n❌ {e}"); raise
