#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
========================================================
  PromptPix — Image Processor (Claid.ai API)
  Upscale 4x + Remove Background + 300dpi
  ผ่าน Claid.ai API ในคำสั่งเดียว
========================================================
  วางไฟล์นี้ในโฟลเดอร์ StockTool แล้วรัน:
  python3 image_processor.py
"""

import os, sys, subprocess, base64, json
from pathlib import Path
from datetime import datetime

# ── ติดตั้ง dependency ────────────────────────────────────────────────────────
def install_if_missing(packages):
    import importlib
    for pkg in packages:
        try: importlib.import_module(pkg)
        except ImportError:
            print(f"📦 กำลังติดตั้ง {pkg} ...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", pkg, "-q"])

install_if_missing(["requests", "pillow", "rembg"])
import requests
from PIL import Image
from io import BytesIO
from rembg import remove as rembg_remove, new_session as rembg_session

SCRIPT_DIR     = Path(__file__).parent
SUPPORTED_EXT  = {".jpg", ".jpeg", ".png", ".webp"}
CLAID_API_URL  = "https://api.claid.ai/v1/image/edit/upload"
REMBG_MODEL    = "birefnet-general"


# ══════════════════════════════════════════════════════════════════════════════
#  โหลด Config
# ══════════════════════════════════════════════════════════════════════════════

def load_env() -> dict:
    env = {}
    env_file = SCRIPT_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def get_api_key() -> str:
    env = load_env()
    key = env.get("CLAID_API_KEY", "").strip()
    if not key:
        print("\n🔑 ไม่พบ CLAID_API_KEY ใน .env")
        key = input("   วาง Claid.ai API Key: ").strip()
    return key


# ══════════════════════════════════════════════════════════════════════════════
#  เมนูตัวเลือก
# ══════════════════════════════════════════════════════════════════════════════

def choose_options() -> dict:
    print("\n" + "═" * 58)
    print("  ⚙️   เลือก Processing Options")
    print("═" * 58)

    def ask(prompt) -> bool:
        while True:
            c = input(f"  {prompt} (y/n): ").strip().lower()
            if c == "y": return True
            if c == "n": return False
            print("  ⚠️  พิมพ์ y หรือ n")

    print()
    upscale   = ask("อัปสเกล 4x?")
    remove_bg = ask("Remove Background (ผลลัพธ์เป็น PNG)?")
    dpi_300   = ask("แปลงเป็น 300dpi?")

    print(f"\n{'─'*58}")
    print("📋 สรุปสิ่งที่จะทำ:")
    print(f"   {'✅' if upscale   else '⬜'} อัปสเกล 4x")
    print(f"   {'✅' if remove_bg else '⬜'} Remove Background → PNG")
    print(f"   {'✅' if dpi_300   else '⬜'} 300dpi")
    print(f"{'─'*58}")

    confirm = input("\n▶️  เริ่มได้เลยไหม? (y/n): ").strip().lower()
    if confirm != "y":
        print("ยกเลิก"); sys.exit(0)

    return {"upscale": upscale, "remove_bg": remove_bg, "dpi_300": dpi_300}


# ══════════════════════════════════════════════════════════════════════════════
#  Claid.ai API — ประมวลผลรูป
# ══════════════════════════════════════════════════════════════════════════════

def process_with_claid(api_key: str, image_path: Path, opts: dict) -> bytes:
    """
    ส่งรูปไป Claid.ai พร้อม operations ที่เลือก
    ทำได้ในคำสั่งเดียวเลย ไม่ต้องหลายรอบ
    """
    # อ่านรูปเป็น binary
    with open(image_path, "rb") as f:
        img_bytes = f.read()

    ext = image_path.suffix.lower()
    mime_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
    mime = mime_map.get(ext, "image/jpeg")

    # สร้าง operations
    operations = {}

    if opts["upscale"]:
        operations["restorations"] = {
            "upscale": "smart_enhance"
        }

    # remove_bg ทำ local ด้วย rembg — ไม่ส่งไป Claid
    output_format = "jpeg"

    # กำหนด DPI ใน output metadata
    output = {
        "format": output_format,
    }
    if opts["dpi_300"]:
        output["metadata"] = {
            "dpi": 300,
            "color_space": "RGB"
        }

    # ใช้ upload+edit endpoint เดียวของ Claid v1
    # ใช้ชื่อไฟล์ safe เพื่อหลีกเลี่ยง ASCII encoding error
    safe_name = f"image{ext}"
    multipart = [
        ("file", (safe_name, img_bytes, mime)),
        ("data", (None, json.dumps({"operations": operations, "output": output}), "application/json")),
    ]

    headers = {
        "Authorization": f"Bearer {api_key}",
    }

    resp = requests.post(
        "https://api.claid.ai/v1/image/edit/upload",
        headers=headers,
        files=multipart,
        timeout=120,
    )

    if resp.status_code == 200:
        data = resp.json()
        output_url = (data.get("data", {}).get("output", {}).get("tmp_url", "") or
                      data.get("output", {}).get("tmp_url", ""))

        if output_url:
            img_resp = requests.get(output_url, timeout=60)
            return img_resp.content

        # หรือคืน base64 โดยตรง
        output_b64 = (data.get("data", {}).get("output", "") or
                      data.get("output", {}).get("base64", ""))
        if output_b64:
            # ลบ prefix ถ้ามี
            if "," in output_b64:
                output_b64 = output_b64.split(",", 1)[1]
            return base64.b64decode(output_b64)

        raise Exception(f"ไม่พบ output ใน response: {json.dumps(data)[:200]}")

    else:
        raise Exception(f"Claid API error {resp.status_code}: {resp.text[:300]}")


# ══════════════════════════════════════════════════════════════════════════════
#  rembg local — ลบพื้นหลังบนเครื่อง
# ══════════════════════════════════════════════════════════════════════════════

_rembg_session = None

def remove_bg_local(image_bytes: bytes) -> bytes:
    global _rembg_session
    if _rembg_session is None:
        print(f"   📥 โหลด model {REMBG_MODEL} (ครั้งแรกอาจช้าหน่อย)...")
        _rembg_session = rembg_session(REMBG_MODEL)
    result = rembg_remove(image_bytes, session=_rembg_session)
    return result


# ══════════════════════════════════════════════════════════════════════════════
#  บันทึกไฟล์ + ตั้ง DPI ด้วย Pillow
# ══════════════════════════════════════════════════════════════════════════════

def save_result(image_bytes: bytes, output_path: Path, dpi_300: bool, is_png: bool) -> Path:
    """บันทึกรูป พร้อมตั้ง DPI ด้วย Pillow เพื่อให้แน่ใจ"""
    img = Image.open(BytesIO(image_bytes))
    dpi = (300, 300) if dpi_300 else (72, 72)

    if is_png or img.mode == "RGBA":
        out = output_path.with_suffix(".png")
        img.save(out, format="PNG", dpi=dpi)
    else:
        if img.mode in ("RGBA", "P", "LA"):
            img = img.convert("RGB")
        out = output_path.with_suffix(".jpg")
        img.save(out, format="JPEG", dpi=dpi, quality=95, subsampling=0)

    return out


# ══════════════════════════════════════════════════════════════════════════════
#  โปรแกรมหลัก
# ══════════════════════════════════════════════════════════════════════════════

def print_banner():
    print("=" * 58)
    print("  🖼️   PromptPix — Image Processor (Claid.ai)")
    print("=" * 58)
    print("  Upscale 4x + Remove BG + 300dpi  ในคำสั่งเดียว")
    print("=" * 58)


def get_image_folder() -> Path:
    print("\n📁 ระบุโฟลเดอร์รูปภาพ")
    print("   (กด Enter = โฟลเดอร์ปัจจุบัน | ลากโฟลเดอร์มาวางได้)")
    s = input("   โฟลเดอร์: ").strip().strip('"').strip("'")
    folder = Path(s) if s else Path.cwd()
    if not folder.exists():
        print(f"❌ ไม่พบโฟลเดอร์: {folder}"); sys.exit(1)
    return folder


def main():
    print_banner()

    folder  = get_image_folder()

    images = [p for p in sorted(folder.iterdir())
              if p.is_file()
              and p.suffix.lower() in SUPPORTED_EXT
              and "processed" not in p.stem]

    if not images:
        print(f"\n❌ ไม่พบรูปภาพในโฟลเดอร์"); sys.exit(1)

    print(f"\n✅ พบรูปภาพ {len(images)} ไฟล์:")
    for i, img in enumerate(images, 1):
        print(f"   {i:>3}. {img.name}")

    opts    = choose_options()
    is_png  = opts["remove_bg"]
    api_key = get_api_key() if opts["upscale"] else None

    # สร้างโฟลเดอร์ output
    out_folder = folder / "processed"
    out_folder.mkdir(exist_ok=True)

    print(f"\n{'─'*58}")
    print(f"🚀 เริ่มประมวลผล {len(images)} ไฟล์")
    if opts["upscale"]: print(f"   Upscale → Claid.ai")
    if opts["remove_bg"]: print(f"   Remove BG → rembg ({REMBG_MODEL})")
    print(f"{'─'*58}")

    success = 0
    for i, img_path in enumerate(images, 1):
        print(f"\n[{i}/{len(images)}] 🖼️  {img_path.name}")

        try:
            result_bytes = None

            if opts["upscale"]:
                print(f"   ⏳ Upscale 4x ผ่าน Claid.ai...")
                result_bytes = process_with_claid(api_key, img_path, opts)
            else:
                result_bytes = img_path.read_bytes()

            if opts["remove_bg"]:
                print(f"   ⏳ Remove Background (rembg {REMBG_MODEL})...")
                result_bytes = remove_bg_local(result_bytes)

            # บันทึกไฟล์
            out_name = img_path.stem + "_processed"
            out_path = out_folder / out_name
            final    = save_result(result_bytes, out_path, opts["dpi_300"], is_png)

            size_mb = final.stat().st_size / 1024 / 1024
            print(f"   ✅ เสร็จ! บันทึก: {final.name} ({size_mb:.1f} MB)")
            success += 1

        except Exception as e:
            print(f"   ❌ เกิดข้อผิดพลาด: {e}")

    print(f"\n{'='*58}")
    print(f"🎉 เสร็จสิ้น!")
    print(f"   ✅ สำเร็จ : {success} / {len(images)} ไฟล์")
    print(f"   📁 ผลลัพธ์: {out_folder}")
    print(f"{'='*58}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n⛔ หยุดการทำงาน")
    except Exception as e:
        print(f"\n❌ {e}"); raise
