# DevisionX — BIM Clash Inspector (Demo 2). Single image: React build + FastAPI API.

# ---- stage 1: build the React frontend ----
FROM node:22-slim AS frontend
WORKDIR /fe
COPY frontend/package.json ./
RUN npm install
COPY frontend/ ./
RUN npm run build

# ---- stage 2: python runtime serving API + built frontend ----
FROM python:3.11-slim
WORKDIR /app

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./

# Fetch the large public sample models at build time (kept out of git to stay light).
# Failures are non-fatal: PCERT (committed) always works; a missing download just
# means that sample won't appear.
RUN python - <<'PY'
import urllib.request, os
os.makedirs("samples", exist_ok=True)
SAMPLES = {
    "samples/Schependomlaan.ifc":
        "https://raw.githubusercontent.com/ibpsa/project1-wp-2-2-bim/master/IFC_Files/MISC/Schependomlaan.ifc",
    "samples/Ifc2x3_Duplex_Architecture.ifc":
        "https://raw.githubusercontent.com/youshengCode/IfcSampleFiles/HEAD/Ifc2x3_Duplex_Architecture.ifc",
    "samples/Ifc2x3_Duplex_MEP.ifc":
        "https://raw.githubusercontent.com/youshengCode/IfcSampleFiles/HEAD/Ifc2x3_Duplex_MEP.ifc",
}
for path, url in SAMPLES.items():
    if os.path.exists(path):
        continue
    try:
        print("downloading", path, flush=True)
        urllib.request.urlretrieve(url, path)
    except Exception as e:
        print("WARN: could not fetch", path, "->", e, flush=True)
print("samples ready:", os.listdir("samples"))
PY

# built SPA -> ./static (served by app.py when present)
COPY --from=frontend /fe/dist ./static

# uploaded models + clashes live here; mount a persistent disk at /data in cloud.
ENV LIVE_DATA_DIR=/data
RUN mkdir -p /data && chmod 777 /data

EXPOSE 8000
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"]
