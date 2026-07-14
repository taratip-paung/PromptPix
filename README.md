# PromptPix

AI workflow ครบวงจรสำหรับสร้าง stock photography — ตั้งแต่ generate ภาพด้วย Midjourney ไปจนถึง upload ขึ้น Adobe Stock โดยอัตโนมัติ

---

## Pipeline Overview

```
[Prompt Input — TH หรือ EN]
           │
           ▼
  [แปลภาษา TH→EN]  ←── Ollama qwen2.5vl:7b (local)
           │
           ▼
  [Generate ภาพ]  ←── Midjourney / Discord Interaction API
           │
           ▼
  [Gallery — เลือกภาพ]  ←── Web UI
           │
           ├─────────────────────────────────────┐
           ▼                                     │
  [MJ Upscale U1-U4]  ←── Discord Component API │
           │                                     │
           ▼                                     │
  [4x Super-resolution]  ←── Real-ESRGAN (local) │
           │                                     │
           ▼                                     │
  [Remove Background]  ←── PhotoRoom API (opt.)  │
           │                                     │
           ▼                                     │
  [ตั้ง 300 DPI]  ←── Pillow                    │
           │                                     │
           ▼                                     │
  [AI Metadata]  ←── Ollama qwen2.5vl:7b vision  │
    title / description / keywords               │
           │                                     │
           ▼                                     │
  [ฝัง EXIF]  ←── piexif                        │
           │                                     │
           ▼                                     │
  [Rename ตาม AI Title]                          │
           │                                     │
           ▼                                     │
  [Export adobe stock.csv]  ◄────────────────────┘
           │
           ▼
  [Upload Google Drive]  ←── Drive API v3
    PromptPix_Stock/YYYY-MM-DD/{JPEG|PNG}/
```

---

## ขั้นตอนการทำงาน

| # | ขั้นตอน | รันด้วย | Input | Output |
|---|---------|---------|-------|--------|
| 1 | รับ Prompt | Web UI (Prompt tab) | ข้อความ TH หรือ EN | รายการ prompt พร้อมตั้งค่า |
| 2 | แปลภาษา | Ollama `qwen2.5vl:7b` — local | prompt ภาษาไทย | prompt ภาษาอังกฤษ |
| 3 | Generate ภาพ | Midjourney ผ่าน Discord Interaction API (`/imagine`) | prompt EN | Grid 4 ภาพ (~2048px) บน Discord |
| 4 | บันทึก thumbnail | Pillow — local | Grid image จาก Discord CDN | JPEG thumbnail ใน `previews/` |
| 5 | เลือกภาพ | Web UI Gallery | thumbnail 4 ช่อง | ภาพที่ถูก select (checkbox) |
| 6 | MJ Upscale (U1-U4) | Discord Component API (กด U button) | grid `message_id` + index | Full-resolution PNG จาก Midjourney |
| 7 | 4x Super-resolution | Real-ESRGAN ncnn-vulkan — **local binary** | PNG จาก MJ | PNG ขนาด 4× เช่น 5824×3264 px |
| 8 | Remove Background | PhotoRoom API (optional) | JPEG/PNG | PNG พร้อม transparent background |
| 9 | ตั้ง 300 DPI | Pillow — local | PIL Image | JPEG หรือ PNG พร้อม dpi=(300,300) |
| 10 | AI Metadata | Ollama `qwen2.5vl:7b` vision — **local, ไม่มีค่าใช้จ่าย** | ภาพ (base64) + MJ prompt | `title`, `description`, `keywords` (25-60 คำ) |
| 11 | ฝัง EXIF | piexif — local | ภาพ + metadata dict | ภาพพร้อม EXIF: `XPTitle`, `XPKeywords`, `ImageDescription` |
| 12 | Rename ไฟล์ | Python — local | `title` จาก AI (max 70-250 ตัวอักษร) | ชื่อไฟล์ที่ clean เช่น `female delivery worker.jpg` |
| 13 | Export CSV | Python — local | metadata ทุกภาพในรอบนั้น | `adobe stock.csv` (Filename, Title, Description, Keywords) |
| 14 | Upload Google Drive | Google Drive API v3 | ไฟล์ภาพ + CSV | `PromptPix_Stock/YYYY-MM-DD/{JPEG\|PNG}/` |

> **หมายเหตุ:** ขั้นตอน 7-14 รันอัตโนมัติทั้งหมดเมื่อกด **เริ่ม Process** ใน Download modal

---

## Tech Stack

| Layer | Technology | หมายเหตุ |
|-------|-----------|---------|
| Backend | Python 3 + Flask | รันที่ `localhost:8080` |
| Frontend | HTML5 + Vanilla JavaScript | Dark theme, Single-page |
| AI — แปลภาษา + Metadata | Ollama `qwen2.5vl:7b` | รัน local, ไม่มีค่าใช้จ่าย |
| Image Generation | Midjourney ผ่าน Discord Interaction API | ใช้ User token (ไม่ใช่ Bot token) |
| 4x Upscaling | Real-ESRGAN ncnn-vulkan (local binary) | Fallback เป็น Pillow LANCZOS ถ้าไม่มี binary |
| Background Removal | PhotoRoom API | ต้องมี `PHOTOROOM_API_KEY` |
| Image Manipulation | Pillow, piexif | ตั้ง DPI + ฝัง EXIF |
| Cloud Storage | Google Drive API v3 | OAuth2, แยก folder ตามวันที่ |

---

## โครงสร้างโปรเจค

```
StockTool/
├── app.py                    # Flask server + ทุก API route + processing pipeline
├── templates/
│   └── index.html            # Web UI (dark theme)
├── realesrgan-ncnn-vulkan    # Local binary สำหรับ 4x upscale
├── realesrgan_models/        # Model weights สำหรับ Real-ESRGAN
├── .env                      # API keys & config (ไม่ commit)
├── credentials.json          # Google OAuth2 credentials
├── token.json                # Drive auth token (auto-generated)
├── gallery.json              # Gallery state (auto-saved)
├── jobs.json                 # Job history (auto-saved)
├── previews/                 # Thumbnail cache (สูงสุด 500 รูป, ลบเก่าอัตโนมัติเมื่อเกิน)
├── processed/                # Upscale cache จาก MJ U-button (ลบอัตโนมัติหลัง 72 ชั่วโมง)
└── Finish/
    └── YYYY-MM-DD/
        └── HH-MM-SS/         # Output สุดท้ายแยกตาม batch
            ├── *.jpg / *.png
            └── adobe stock.csv
```

---

## Installation

**Prerequisites:** Python 3.7+, Ollama (รัน local), Midjourney subscription

```bash
cd StockTool
python3 app.py   # dependencies จะ install อัตโนมัติครั้งแรก
```

Dependencies หลัก:
```
flask, requests, pillow, piexif,
google-auth, google-auth-oauthlib, google-api-python-client
```

---

## Configuration

สร้างไฟล์ `.env` ในโฟลเดอร์โปรเจค:

```env
# Discord (สำหรับ Midjourney)
DISCORD_TOKEN=...           # User token จาก Discord
DISCORD_CHANNEL_ID=...      # Channel ที่ใช้ส่ง /imagine
DISCORD_GUILD_ID=...        # Server ID
DISCORD_SESSION_ID=...      # Session ID จาก Discord Network tab

# Background Removal
PHOTOROOM_API_KEY=...       # จาก photoroom.com
```

**Google Drive:** วาง `credentials.json` จาก Google Cloud Console ไว้ใน root — OAuth flow จะเปิดอัตโนมัติครั้งแรก

**Ollama:** ต้องรัน Ollama server ที่ `localhost:11434` และ pull model:
```bash
ollama pull qwen2.5vl:7b
```

---

## การใช้งาน

```bash
python3 app.py
# เปิด http://localhost:8080
```

**หน้าต่างใน Web UI:**

| Tab | หน้าที่ |
|-----|--------|
| **Jobs** | ดูประวัติ batch ทั้งหมด, รันซ้ำ, แก้ไข prompt |
| **Prompt** | ใส่ prompt + ตั้งค่า MJ parameters, เริ่ม batch |
| **Gallery** | เลือกภาพจาก grid, กด Download & Process |
| **Log** | ดู real-time log ระหว่าง processing |
| **Schedule** | ตั้งเวลารัน bot อัตโนมัติ |

---

## Download Source Priority

เมื่อกด **เริ่ม Process** ระบบเลือกภาพต้นทางตามลำดับ:

| ลำดับ | เงื่อนไข | ผล |
|-------|---------|-----|
| 1 | มี upscale cache (`processed/`) และอายุ **< 72 ชั่วโมง** | ใช้ cache ทันที — ไม่รอ MJ |
| 2 | ไม่มี cache / หมดอายุ + MJ ยังไม่ลบ grid | ส่ง U button ใหม่ → รอ ~5 นาที |
| 3 | MJ ลบ grid ไปแล้ว / timeout | ใช้ thumbnail จาก `previews/` (คุณภาพต่ำกว่า) |

---

## Storage & Cleanup

| ที่เก็บ | นโยบาย |
|--------|--------|
| `previews/` (thumbnails) | สูงสุด 500 รูป รวมทั้ง gallery — เกินนี้ลบกลุ่มเก่าสุดออกทันที |
| `processed/` (upscale cache) | ลบอัตโนมัติหลัง 72 ชั่วโมง (cleanup daemon ทำงานทุก 24 ชม.) |
| `Finish/` (output สุดท้าย) | เก็บไว้จนกว่า user จะลบ หรือถูกลบหลัง Drive upload |

---

## Notes

- **Real-ESRGAN** — ถ้าไม่มี binary ระบบจะ fallback เป็น Pillow LANCZOS อัตโนมัติ (คุณภาพต่ำกว่า)
- **Circuit Breaker** — bot จะ pause อัตโนมัติถ้า Midjourney มี outage และ resume เมื่อกลับมา
- **AI Metadata** — ใช้ทั้ง visual analysis (มองภาพจริง) + MJ prompt เป็น context ร่วมกัน
- **Bot delay** — ตั้งหน่วงเวลาสุ่มระหว่าง prompt เพื่อป้องกันถูก rate-limit
- **Job recovery** — jobs ที่ค้างอยู่จะถูก mark เป็น stopped เมื่อ restart app
- **JPEG+PNG** — เลือก format "JPEG+PNG" ใน Download modal เพื่อได้ทั้งสองไฟล์พร้อม upload Drive ทั้งคู่
