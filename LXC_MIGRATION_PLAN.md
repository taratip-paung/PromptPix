# PromptPix — Proxmox LXC Migration Roadmap

> สรุปแผนการย้าย PromptPix (StockTool) จาก monolithic server ไปเป็น Multi-LXC Architecture บน Proxmox

---

## 1. Current State (As-Is)

| Component | Current | Problem |
|-----------|---------|---------|
| Web Server | Flask monolith (`app.py`) | ทุก logic อยู่ในไฟล์เดียว ~31k tokens |
| Database | JSON files (`jobs.json`, `gallery.json`, etc.) | ไม่ scalable, backup ยาก |
| Object Storage | Local disk (`previews/`, `processed/`, `Finish/`) | disk เต็มง่าย, ไม่ share ข้าม container ได้ |
| LLM | Local Ollama (`localhost:11434`) | ผูกติดกับ server เดียว |
| Background Tasks | In-process threads | บล็อก main process, ไม่มี retry/queue |

---

## 2. Target Architecture — 5 LXC Containers

```
┌─────────────────────────────────────────────────────────────┐
│                        Proxmox Host                         │
│                                                             │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐      │
│  │  app-lxc     │  │  db-lxc      │  │  minio-lxc   │      │
│  │              │  │              │  │              │      │
│  │ Flask +      │  │ PostgreSQL   │  │ MinIO        │      │
│  │ Gunicorn     │  │ + Redis      │  │ (S3-compat)  │      │
│  │              │  │              │  │              │      │
│  │ Port: 8080   │  │ Port: 5432   │  │ Port: 9000   │      │
│  │              │  │ Port: 6379   │  │ Port: 9001   │      │
│  └──────┬───────┘  └──────────────┘  └──────────────┘      │
│         │                                                   │
│         │          ┌──────────────┐  ┌──────────────┐      │
│         │          │  vllm-lxc    │  │  worker-lxc  │      │
│         └─────────►│              │  │              │      │
│                    │ vLLM +       │  │ Celery +     │      │
│                    │ HAProxy      │  │ rembg +      │      │
│                    │              │  │ CUDA         │      │
│                    │ GPU: Yes     │  │ GPU: Yes     │      │
│                    │ Port: 8000   │  │ (internal)   │      │
│                    └──────────────┘  └──────────────┘      │
│                                                             │
│  ┌──────────────┐                                           │
│  │  nginx-lxc   │  (Optional — Reverse Proxy)               │
│  │  Port: 80/443│                                           │
│  └──────────────┘                                           │
└─────────────────────────────────────────────────────────────┘
```

---

## 3. Container Details

### 3.1 app-lxc — Web Application Server

| Item | Detail |
|------|--------|
| **OS Template** | Ubuntu 22.04 / Debian 12 |
| **CPU/RAM** | 2 vCPU / 2 GB RAM |
| **Disk** | 20 GB |
| **Runtime** | Docker → `Dockerfile.app` |
| **Port** | 8080 |
| **Responsibilities** | Flask API, Web UI, job orchestration |
| **Connects to** | db-lxc (Postgres + Redis), minio-lxc (S3), vllm-lxc (LLM) |

**Files involved:**
- `app.py` — Flask routes + API
- `config.py` — Environment-based config
- `db.py` + `models.py` — SQLAlchemy ORM
- `templates/index.html` — Web UI

---

### 3.2 db-lxc — Database + Message Broker

| Item | Detail |
|------|--------|
| **OS Template** | Ubuntu 22.04 / Debian 12 |
| **CPU/RAM** | 1 vCPU / 2 GB RAM |
| **Disk** | 50 GB (SSD recommended) |
| **Services** | PostgreSQL 15+, Redis 7+ |
| **Port** | 5432 (Postgres), 6379 (Redis) |

**Tables (from `models.py`):**
- `jobs` — Job history + status
- `gallery_groups` — Gallery/image groups
- `log_entries` — Application logs
- `mj_credits` — Midjourney credit tracking

---

### 3.3 minio-lxc — Object Storage

| Item | Detail |
|------|--------|
| **OS Template** | Ubuntu 22.04 / Debian 12 |
| **CPU/RAM** | 1 vCPU / 2 GB RAM |
| **Disk** | 200 GB+ (large disk for images) |
| **Service** | MinIO |
| **Port** | 9000 (API), 9001 (Console) |

**Storage paths (S3 keys):**
- `previews/` — Thumbnails
- `processed/` — Upscale cache
- `Finish/` — Final output images
- `uploads/metadata_only/` — Metadata-only uploads
- `csv/` — Adobe Stock CSV exports

**Accessed via:** `storage.py` wrapper (boto3 S3 client)

---

### 3.4 vllm-lxc — LLM Inference

| Item | Detail |
|------|--------|
| **OS Template** | Ubuntu 22.04 |
| **CPU/RAM** | 4 vCPU / 16 GB RAM |
| **GPU** | NVIDIA GPU passthrough (RTX 3060+ recommended) |
| **Disk** | 100 GB (for model weights) |
| **Services** | vLLM + HAProxy (load balancer) |
| **Port** | 8000 (vLLM via HAProxy) |
| **Model** | `qwen2.5vl:7b` (or similar vision-language model) |

**Responsibilities:**
- Language translation (TH→EN)
- AI metadata generation (title, description, keywords)
- Vision analysis for image understanding

**Accessed via:** `llm_client.py` (OpenAI-compatible API)

---

### 3.5 worker-lxc — GPU Background Worker

| Item | Detail |
|------|--------|
| **OS Template** | Ubuntu 22.04 |
| **CPU/RAM** | 2 vCPU / 8 GB RAM |
| **GPU** | NVIDIA GPU passthrough (shared with vllm-lxc or separate) |
| **Disk** | 50 GB |
| **Runtime** | Docker → `Dockerfile.worker` (NVIDIA CUDA 12.4.1) |
| **Service** | Celery worker |

**Tasks:**
- `tasks.remove_bg_task` — Background removal with rembg/BiRefNet
- Future: upscale tasks, batch processing

**Accessed via:** Celery (Redis broker on db-lxc)

---

## 4. Data Flow

```
User Request
    │
    ▼
[app-lxc] Flask API
    │
    ├──► [db-lxc] PostgreSQL ──── Read/Write job status, gallery, logs
    ├──► [db-lxc] Redis ───────── Celery broker + result backend
    ├──► [minio-lxc] MinIO ────── Upload/download images
    └──► [vllm-lxc] vLLM ─────── LLM inference (translate, metadata)
              │
              └──► [worker-lxc] Celery ──── Background tasks (remove_bg)
                        │
                        └──► [minio-lxc] MinIO ──── Download source → Upload result
```

---

## 5. Migration Phases

### Phase 1: Infrastructure Setup (LXC Containers)
- [ ] Create 5 LXC containers on Proxmox
- [ ] Configure networking (static IPs, DNS/hosts)
- [ ] Install base software on each container
- [ ] Setup GPU passthrough for vllm-lxc + worker-lxc

### Phase 2: Database Layer (db-lxc)
- [ ] Install PostgreSQL 15+
- [ ] Install Redis 7+
- [ ] Create database and user
- [ ] Run Alembic initial migration
- [ ] Migrate data from JSON files → Postgres

### Phase 3: Object Storage (minio-lxc)
- [ ] Install MinIO
- [ ] Create bucket (`stocktool`)
- [ ] Migrate local files → MinIO
- [ ] Configure access policies

### Phase 4: LLM Service (vllm-lxc)
- [ ] Install NVIDIA drivers + CUDA
- [ ] Install vLLM
- [ ] Deploy model (qwen2.5vl:7b)
- [ ] Setup HAProxy for load balancing
- [ ] Test OpenAI-compatible API endpoint

### Phase 5: App Server (app-lxc)
- [ ] Build Docker image (`Dockerfile.app`)
- [ ] Configure `.env.prod` with all service endpoints
- [ ] Deploy with Docker Compose
- [ ] Test all API endpoints

### Phase 6: Background Worker (worker-lxc)
- [ ] Build Docker image (`Dockerfile.worker`)
- [ ] Configure Celery to connect to Redis on db-lxc
- [ ] Deploy worker
- [ ] Test background tasks

### Phase 7: Reverse Proxy + SSL (Optional)
- [ ] Setup Nginx reverse proxy
- [ ] Configure SSL (Let's Encrypt)
- [ ] Setup domain/subdomain

---

## 6. Configuration Map

| Config Key | Value | Source |
|------------|-------|--------|
| `DATABASE_URL` | `postgresql://user:pass@db-lxc:5432/stocktool` | db-lxc |
| `CELERY_BROKER_URL` | `redis://db-lxc:6379/0` | db-lxc |
| `CELERY_RESULT_BACKEND` | `redis://db-lxc:6379/0` | db-lxc |
| `S3_ENDPOINT` | `http://minio-lxc:9000` | minio-lxc |
| `S3_ACCESS_KEY` | `minioadmin` | minio-lxc |
| `S3_SECRET_KEY` | `minioadmin` | minio-lxc |
| `S3_BUCKET` | `stocktool` | minio-lxc |
| `LLM_BASE_URL` | `http://vllm-lxc:8000/v1` | vllm-lxc |
| `LLM_MODEL` | `qwen2.5vl:7b` | vllm-lxc |

---

## 7. Network Configuration

| Container | IP (Example) | Ports Exposed |
|-----------|--------------|---------------|
| app-lxc | 192.168.1.101 | 8080 |
| db-lxc | 192.168.1.102 | 5432, 6379 |
| minio-lxc | 192.168.1.103 | 9000, 9001 |
| vllm-lxc | 192.168.1.104 | 8000 |
| worker-lxc | 192.168.1.105 | (internal only) |
| nginx-lxc | 192.168.1.100 | 80, 443 |

> **Note:** IP addresses are examples. Adjust to your Proxmox network configuration.

---

## 8. Current Code Status

| File | Status | Notes |
|------|--------|-------|
| `app.py` | ✅ Refactored | Monolith but service-ready |
| `config.py` | ✅ Ready | Centralized env-based config |
| `db.py` | ✅ Ready | SQLAlchemy engine |
| `models.py` | ✅ Ready | 4 tables defined |
| `storage.py` | ✅ Ready | MinIO/S3 wrapper |
| `tasks.py` | ✅ Ready | Celery + remove_bg_task |
| `llm_client.py` | ✅ Ready | OpenAI-compatible client |
| `Dockerfile.app` | ✅ Ready | Python 3.11-slim + Gunicorn |
| `Dockerfile.worker` | ✅ Ready | NVIDIA CUDA + Celery |
| `docker-compose.prod.yml` | ✅ Ready | App server only |
| `alembic/` | ⚠️ Setup only | Need to create migration scripts |
| `.env.prod` | ❌ Missing | Need to create from template |
| `nginx.conf` | ❌ Missing | Need to create for reverse proxy |

---

## 9. Risks & Considerations

| Risk | Mitigation |
|------|------------|
| GPU passthrough complexity | Test with single LXC first, verify `nvidia-smi` works |
| Network latency between LXC containers | Use Proxmox bridge network, keep containers on same host |
| MinIO disk space | Monitor usage, setup lifecycle policies for processed/ (72h TTL) |
| Single point of failure | Consider Proxmox HA cluster for production |
| Model download size (~15GB) | Pre-download models, store on persistent volume |

---

## 10. Next Steps (Immediate Actions)

1. **ตกลง scope** — Review แผนนี้และ confirm architecture
2. **สร้าง LXC templates** — เขียน setup script สำหรับแต่ละ container
3. **Setup db-lxc** — เริ่มจาก database layer เพราะ services อื่น depend on it
4. **Run Alembic migration** — สร้าง initial migration จาก models.py
5. **สร้าง `.env.prod`** — Template สำหรับ production config

---

*Last updated: 2025-01-20*
