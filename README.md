---
title: DevisionX BIM Clash Inspector
emoji: 🏗️
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 8000
pinned: false
---

# DevisionX × Syteq — Demo 2: BIM Clash Inspector

Upload a **real IFC model** → the backend computes clashes **geometrically** with
IfcOpenShell → a 3D viewer shows the model massing with clashes glowing red →
**Gemini** explains/ranks the clashes in plain language and drafts an **RFI**.

The clash detection is real (not pre-authored): every element is triangulated, reduced
to a world-space bounding box, and tested pairwise (sweep-and-prune) with discipline
pairing rules. Element **GlobalId** is the shared key between the clash JSON, the LLM
answers, and the 3D viewer.

## Architecture (twin of Demo 1)
- **Backend** — FastAPI, `clash.py` (IfcOpenShell + numpy AABB engine), Gemini via REST
  (`httpx`), file-based storage under `LIVE_DATA_DIR`. Every Gemini call has a
  deterministic **offline fallback** built from the clash JSON (survives a pulled cable).
- **Frontend** — React 19 + Vite + Tailwind v4; three.js clash viewer.
- **Deploy** — one Docker image (React build → `./static`, served single-origin by FastAPI).

## ⚠️ Local dev needs Python 3.11 (via Docker)
IfcOpenShell's wheels need glibc ≥ 2.32; Ubuntu 20.04 has 2.31, so the engine **runs in
Docker locally** (the cloud image is Debian bookworm — fine). Build the deps image once:

```bash
cd backend
docker build -t bim-backend-deps -f - . <<'EOF'
FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
WORKDIR /work
EOF
```

## Run (dev)
```bash
# 1) backend (in Docker, hot-reload, serves /api on :8000)
cd /home/loaai/demo2big5
cp backend/.env.example backend/.env   # put your GEMINI_API_KEY in it
docker compose up backend

# 2) frontend (native, proxies /api -> :8000)
cd frontend
npm install
npm run dev        # http://127.0.0.1:5174
```
On first boot the backend auto-analyzes the bundled sample models in `backend/samples/`.

## Run (production, single image)
```bash
docker build -t bim-clash .
docker run -p 8000:8000 -e GEMINI_API_KEY=... -v $PWD/data:/data bim-clash
# open http://localhost:8000
```

## API
| Method | Path | Purpose |
|---|---|---|
| GET  | `/api/models` | list models |
| POST | `/api/models` | upload an IFC (multipart `ifc`) → async clash analysis |
| GET  | `/api/models/{id}` | meta + analysis (clashes, elements, bbox) |
| GET  | `/api/models/{id}/ifc` | raw IFC (for an optional full-geometry viewer) |
| POST | `/api/models/{id}/ask` | grounded clash Q&A → answer + GlobalIds to highlight |
| POST | `/api/models/{id}/clashes/{cid}/rfi` | draft an RFI (JSON) |
| GET  | `/api/models/{id}/clashes/{cid}/rfi.pdf` | RFI as PDF |

## Samples
- `Schependomlaan.ifc` — full multi-discipline residential model (real clashes).
- `Building-Structural.ifc` — small PCERT structural model (fast).
