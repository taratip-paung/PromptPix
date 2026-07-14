#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
========================================================
  PromptPix Stock Tool — Vision AI + Processing
  รูปจาก Midjourney → เลือก Processing Options →
  อัปสเกล 4x + 300dpi + Remove BG (optional) →
  AI ฝัง Metadata + CSV
========================================================
"""

import os, sys, csv, json, re, base64, subprocess
from pathlib import Path
from datetime import datetime

# ── ติดตั้ง dependency อัตโนมัติ ─────────────────────────────────────────────
def install_if_missing(packages):
    import importlib
    mapping = {
        "pillow": "PIL", "piexif": "piexif",
        "pandas": "pandas", "openai": "openai",
        "rembg": "rembg",
    }
    for pkg in packages:
        mod = mapping.get(pkg, pkg)
        try:
            importlib.import_module(mod)
        except ImportError:
            print(f"📦 กำลังติดตั้ง {pkg} ...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", pkg, "-q"])

install_if_missing([
    "openai", "pillow", "piexif", "pandas", "rembg",
])

import openai, piexif
from PIL import Image

# ══════════════════════════════════════════════════════════════════════════════
#  ตั้งค่า
# ══════════════════════════════════════════════════════════════════════════════

SUPPORTED_EXT     = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
SCRIPT_DIR        = Path(__file__).parent
TARGET_DPI        = 300
UPSCALE_FACTOR    = 4


def get_ollama_client() -> openai.OpenAI:
    return openai.OpenAI(base_url="http://localhost:11434/v1", api_key="ollama")


# ══════════════════════════════════════════════════════════════════════════════
#  เมนูตัวเลือก
# ══════════════════════════════════════════════════════════════════════════════

def choose_options() -> dict:
    """ให้ผู้ใช้เลือก processing options ก่อนเริ่มงาน"""
    print("\n" + "═" * 58)
    print("  ⚙️   เลือก Processing Options")
    print("═" * 58)

    def ask(prompt) -> bool:
        while True:
            c = input(f"  {prompt} (y/n): ").strip().lower()
            if c == "y": return True
            if c == "n": return False
            print("  ⚠️  พิมพ์ y หรือ n")

    print("\n📐 Image Processing:")
    upscale   = ask("อัปสเกล 4x (ขยายรูปใหญ่ขึ้น 4 เท่า)?")
    dpi       = ask("แปลงเป็น 300dpi (สำหรับ Adobe Stock)?")
    remove_bg = ask("Remove Background (ตัดพื้นหลังออก → PNG)?")

    print("\n🤖 AI Metadata:")
    do_meta   = ask("ให้ AI วิเคราะห์รูปและฝัง Metadata อัตโนมัติ?")

    kw_count = 40
    if do_meta:
        print("\n🔢 จำนวนคีย์เวิร์ด:")
        print("   1 = 25 คำ   2 = 40 คำ (แนะนำ)   3 = 60 คำ")
        while True:
            c = input("   เลือก (1/2/3): ").strip()
            if c == "1": kw_count = 25; break
            if c == "2": kw_count = 40; break
            if c == "3": kw_count = 60; break
            print("   ⚠️  พิมพ์ 1, 2 หรือ 3")

    print("\n" + "─" * 58)
    print("📋 สรุปสิ่งที่จะทำ:")
    print(f"   {'✅' if upscale   else '⬜'} อัปสเกล {UPSCALE_FACTOR}x")
    print(f"   {'✅' if dpi       else '⬜'} แปลง {TARGET_DPI}dpi")
    print(f"   {'✅' if remove_bg else '⬜'} Remove Background")
    print(f"   {'✅' if do_meta   else '⬜'} AI Metadata ({kw_count} keywords)")
    print("─" * 58)

    confirm = input("\n▶️  เริ่มงานเลยไหม? (y/n): ").strip().lower()
    if confirm != "y":
        print("ยกเลิก"); sys.exit(0)

    return {
        "upscale":   upscale,
        "dpi":       dpi,
        "remove_bg": remove_bg,
        "do_meta":   do_meta,
        "kw_count":  kw_count,
    }


# ══════════════════════════════════════════════════════════════════════════════
#  Image Processing
# ══════════════════════════════════════════════════════════════════════════════

def upscale_image(img: Image.Image, factor: int = 4) -> Image.Image:
    """ขยายรูป factor เท่า ด้วย LANCZOS (คุณภาพดี)"""
    new_w = img.width  * factor
    new_h = img.height * factor
    return img.resize((new_w, new_h), Image.LANCZOS)


def set_dpi(img: Image.Image, dpi: int = 300) -> Image.Image:
    """ตั้งค่า DPI metadata ของรูป (ไม่เปลี่ยน pixel จริง)"""
    img.info["dpi"] = (dpi, dpi)
    return img


def remove_background(img: Image.Image) -> Image.Image:
    """ตัด background ออกด้วย rembg → คืนเป็น PNG ที่มี transparency"""
    from rembg import remove
    from io import BytesIO
    buf_in = BytesIO()
    img.save(buf_in, format="PNG")
    buf_in.seek(0)
    out_bytes = remove(buf_in.read())
    return Image.open(BytesIO(out_bytes)).convert("RGBA")


def process_image(image_path: Path, opts: dict) -> Path:
    """
    ประมวลผลรูปตาม options ที่เลือก
    คืนค่า Path ของไฟล์ผลลัพธ์ (อาจเปลี่ยนนามสกุลถ้า remove_bg)
    """
    img = Image.open(image_path)

    # 1. อัปสเกล
    if opts["upscale"]:
        print(f"     📐 อัปสเกล {UPSCALE_FACTOR}x: {img.width}x{img.height} → ", end="")
        img = upscale_image(img, UPSCALE_FACTOR)
        print(f"{img.width}x{img.height}")

    # 2. Remove Background (ต้องทำก่อนบันทึก เพราะเปลี่ยนเป็น RGBA)
    if opts["remove_bg"]:
        print(f"     ✂️  กำลัง Remove Background... (อาจใช้เวลา 5-15 วินาที)")
        img = remove_background(img)
        # เปลี่ยนนามสกุลเป็น PNG เพราะต้องการ transparency
        out_path = image_path.with_suffix(".rmbg.png")
    else:
        out_path = image_path

    # 3. ตั้งค่า DPI และบันทึก
    dpi_val = (TARGET_DPI, TARGET_DPI) if opts["dpi"] else img.info.get("dpi", (72, 72))

    if opts["remove_bg"]:
        img.save(out_path, format="PNG", dpi=dpi_val)
    else:
        ext = image_path.suffix.lower()
        if ext in {".jpg", ".jpeg"}:
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            img.save(out_path, format="JPEG", dpi=dpi_val, quality=95, subsampling=0)
        else:
            img.save(out_path, format="PNG", dpi=dpi_val)

    if opts["dpi"]:
        print(f"     🎯 ตั้ง DPI: {TARGET_DPI}dpi ✅")

    return out_path


# ══════════════════════════════════════════════════════════════════════════════
#  Vision AI — วิเคราะห์รูปและสร้าง Metadata
# ══════════════════════════════════════════════════════════════════════════════

def image_to_base64(image_path: Path) -> tuple:
    ext = image_path.suffix.lower()
    media_type = ("image/jpeg" if ext in {".jpg", ".jpeg"} else
                  "image/png"  if ext == ".png" else "image/tiff")
    img = Image.open(image_path)
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    if max(img.size) > 1920:
        img.thumbnail((1920, 1920), Image.LANCZOS)
    from io import BytesIO
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("utf-8"), "image/jpeg"


def analyze_image(client: openai.OpenAI, image_path: Path, kw_count: int) -> dict:
    b64, media_type = image_to_base64(image_path)
    max_tok = {25: 600, 40: 900, 60: 1300}.get(kw_count, 900)

    prompt = f"""You are an Adobe Stock metadata expert.
Analyze this image carefully and respond with ONLY a valid JSON object
(no markdown, no extra text) in this exact format:

{{
  "title": "A concise, descriptive English title for Adobe Stock (max 70 chars)",
  "description": "A natural 1-2 sentence English description of what is in the image.",
  "keywords": ["keyword1", "keyword2", ..., "keyword{kw_count}"]
}}

Rules for keywords:
- Exactly {kw_count} unique English keywords
- Single words or short 2-word phrases
- Highly relevant to stock photography search behavior
- Cover: subject, mood, colors, lighting, style, setting, use-case, concept
- All lowercase, no punctuation inside keywords"""

    response = client.chat.completions.create(
        model="qwen2.5vl:7b",
        messages=[{"role": "user", "content": [
            {"type": "image_url",
             "image_url": {"url": f"data:{media_type};base64,{b64}", "detail": "high"}},
            {"type": "text", "text": prompt}
        ]}],
        max_tokens=max_tok,
        temperature=0.7,
    )

    raw = response.choices[0].message.content.strip()
    raw = re.sub(r"^```(?:json)?", "", raw, flags=re.MULTILINE).strip()
    raw = re.sub(r"```$",          "", raw, flags=re.MULTILINE).strip()
    data = json.loads(raw)
    assert "title" in data and "keywords" in data
    _META_LABELS = {"title", "description", "keywords", "keyword"}
    kws = data["keywords"]
    if isinstance(kws, str):
        kws = [k.strip() for k in kws.split(",") if k.strip()]
    elif not isinstance(kws, list):
        kws = []
    data["keywords"] = [
        k for k in kws
        if isinstance(k, str)
        and len(k.strip()) >= 2
        and k.strip()[0].isalpha()
        and k.strip().lower() not in _META_LABELS
    ][:kw_count]
    return data


# ══════════════════════════════════════════════════════════════════════════════
#  ฝัง Metadata
# ══════════════════════════════════════════════════════════════════════════════

def embed_jpeg(image_path: Path, meta: dict) -> bool:
    try:
        img = Image.open(image_path)
        dpi = img.info.get("dpi", (TARGET_DPI, TARGET_DPI))
        try:    exif_dict = piexif.load(img.info.get("exif", b""))
        except: exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}
        desc = f"{meta['title']} | {meta.get('description', '')}"
        exif_dict["0th"][piexif.ImageIFD.ImageDescription] = desc.encode("utf-8")
        exif_dict["0th"][piexif.ImageIFD.XPKeywords] = "; ".join(meta["keywords"]).encode("utf-16-le")
        exif_dict["0th"][piexif.ImageIFD.XPTitle]    = meta["title"].encode("utf-16-le")
        if img.mode in ("RGBA", "P"): img = img.convert("RGB")
        img.save(image_path, exif=piexif.dump(exif_dict), quality=95,
                 subsampling=0, dpi=dpi)
        return True
    except Exception as e:
        print(f"     ⚠️  EXIF error: {e}"); return False


def embed_png(image_path: Path, meta: dict) -> bool:
    try:
        from PIL.PngImagePlugin import PngInfo
        img  = Image.open(image_path)
        dpi  = img.info.get("dpi", (TARGET_DPI, TARGET_DPI))
        info = PngInfo()
        info.add_text("Title",       meta["title"])
        info.add_text("Description", meta.get("description", ""))
        info.add_text("Keywords",    ", ".join(meta["keywords"]))
        img.save(image_path, pnginfo=info, dpi=dpi)
        return True
    except Exception as e:
        print(f"     ⚠️  PNG error: {e}"); return False


def embed_metadata(image_path: Path, meta: dict) -> bool:
    ext = image_path.suffix.lower()
    if ext in {".jpg", ".jpeg"}: return embed_jpeg(image_path, meta)
    if ext == ".png":            return embed_png(image_path, meta)
    return False



# ══════════════════════════════════════════════════════════════════════════════
#  สร้าง CSV
# ══════════════════════════════════════════════════════════════════════════════

def save_csv(records: list, output_dir: Path) -> Path:
    ts  = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = output_dir / f"adobe_stock_{ts}.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["Filename","Title","Keywords","Category","Editorial"])
        w.writeheader()
        w.writerows(records)
    return out


# ══════════════════════════════════════════════════════════════════════════════
#  โปรแกรมหลัก
# ══════════════════════════════════════════════════════════════════════════════

def print_banner():
    print("=" * 58)
    print("  🖼️   PromptPix Stock Tool")
    print("=" * 58)
    print("  อัปสเกล 4x · 300dpi · Remove BG · AI Metadata · CSV")
    print("=" * 58)


def get_image_folder() -> Path:
    print("\n📁 ระบุโฟลเดอร์ที่มีรูปภาพ")
    print("   (กด Enter = โฟลเดอร์ปัจจุบัน | ลากโฟลเดอร์มาวางได้เลย)")
    s = input("   โฟลเดอร์: ").strip().strip('"').strip("'")
    folder = Path(s) if s else Path.cwd()
    if not folder.exists():
        print(f"❌ ไม่พบโฟลเดอร์: {folder}"); sys.exit(1)
    return folder


def main():
    print_banner()

    folder = get_image_folder()
    images = [p for p in sorted(folder.iterdir())
              if p.is_file() and p.suffix.lower() in SUPPORTED_EXT
              and ".rmbg." not in p.name]   # ข้ามไฟล์ที่ทำไปแล้ว

    if not images:
        print(f"\n❌ ไม่พบรูปภาพในโฟลเดอร์"); sys.exit(1)

    print(f"\n✅ พบรูปภาพ {len(images)} ไฟล์:")
    for i, img in enumerate(images, 1):
        print(f"   {i:>3}. {img.name}")

    # เลือก options
    opts = choose_options()

    # เชื่อม OpenAI
    client = get_ollama_client() if opts["do_meta"] else None

    print(f"\n{'─'*58}")
    print(f"🚀 เริ่มประมวลผล {len(images)} ไฟล์")
    print(f"{'─'*58}")

    records = []

    for i, img_path in enumerate(images, 1):
        print(f"\n[{i}/{len(images)}] 🖼️  {img_path.name}")

        # 1. Image Processing
        try:
            out_path = process_image(img_path, opts)
        except Exception as e:
            print(f"   ❌ Processing error: {e}"); continue

        # 2. AI Metadata
        meta = None
        if opts["do_meta"] and client:
            try:
                print(f"   🤖 AI กำลังวิเคราะห์รูป...")
                meta = analyze_image(client, out_path, opts["kw_count"])
                print(f"   📝 Title: {meta['title']}")
                print(f"   🔑 Keys : {', '.join(meta['keywords'][:6])} ...")
                embed_metadata(out_path, meta)
                print(f"   ✅ ฝัง Metadata สำเร็จ")
            except Exception as e:
                print(f"   ⚠️  AI error: {e}")

        # 3. เก็บข้อมูล CSV
        if meta:
            records.append({
                "Filename":  out_path.name,
                "Title":     meta["title"],
                "Keywords":  ", ".join(meta["keywords"]),
                "Category":  "",
                "Editorial": "No",
            })

    # 5. สร้าง CSV
    csv_path = None
    if records:
        csv_path = save_csv(records, folder)
        print(f"\n{'─'*58}")
        print(f"📄 CSV: {csv_path.name}")

    # 6. สรุป
    print(f"\n{'='*58}")
    print(f"🎉 เสร็จสิ้น!")
    print(f"   🖼️  ประมวลผล : {len(records)} / {len(images)} ไฟล์")
    if csv_path:
        print(f"   📄 CSV      : {csv_path.name}")
    print(f"{'='*58}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n⛔ หยุดการทำงาน (กด Ctrl+C)")
    except Exception as e:
        print(f"\n❌ เกิดข้อผิดพลาด: {e}"); raise
