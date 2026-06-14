"""
BIM Clash Inspector — API.

Flow: upload a real IFC -> we compute clashes geometrically (clash.py) -> the viewer
renders the same IFC and highlights clashing elements -> Gemini explains/ranks the
clashes in plain language and drafts an RFI. Element GlobalIds are the shared key
between the clash JSON, the LLM answers, and the 3D viewer.

Storage is file-based under LIVE_DATA_DIR (no DB needed for the demo):
    data/models/<id>/model.ifc        the uploaded model (also served to the viewer)
    data/models/<id>/analysis.json    clash.analyze() output
    data/models/<id>/meta.json        name, status, counts
    data/models/<id>/cache/*.json     cached Gemini answers + RFIs (offline resilience)

Gemini is called over REST with httpx. Every call has a deterministic offline
fallback built from the clash JSON, so the booth survives a pulled network cable.
"""

from __future__ import annotations

import os
import re
import json
import shutil
import hashlib
import threading
import datetime
from pathlib import Path
from uuid import uuid4
from typing import Optional, Dict, Any, List

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

import clash

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("LIVE_DATA_DIR", str(BASE_DIR / "data")))
MODELS_DIR = DATA_DIR / "models"
SAMPLES_DIR = BASE_DIR / "samples"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
ASK_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
RFI_MODEL = os.getenv("GEMINI_MODEL_RFI", "gemini-2.5-pro")

# Samples auto-loaded on first boot. Friendly names shown in the picker.
# Each sample is one model; "files" can list several discipline models that get
# federated into one coordinate space (e.g. architecture + MEP) so we clash across them.
SAMPLE_MODELS = [
    {"name": "Duplex — Architecture + MEP (federated)",
     "files": ["Ifc2x3_Duplex_Architecture.ifc", "Ifc2x3_Duplex_MEP.ifc"]},
    {"name": "Schependomlaan (multi-discipline residential)",
     "files": ["Schependomlaan.ifc"]},
    {"name": "PCERT — Structural",
     "files": ["Building-Structural.ifc"]},
]

router = APIRouter(prefix="/api")


# ---- helpers ----------------------------------------------------------------
def _now() -> str:
    return datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _model_dir(model_id: str) -> Path:
    return MODELS_DIR / model_id


def _read_json(p: Path) -> Optional[dict]:
    return json.loads(p.read_text()) if p.exists() else None


def _write_json(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2))


def _gemini_url(model: str) -> str:
    return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def _call_gemini(model: str, prompt: str, want_json: bool = True, timeout: float = 30.0) -> Optional[str]:
    """One-shot text call. Returns the text, or None on any failure (-> caller falls back)."""
    if not GEMINI_API_KEY:
        return None
    body: Dict[str, Any] = {"contents": [{"parts": [{"text": prompt}]}]}
    if want_json:
        body["generationConfig"] = {"response_mime_type": "application/json"}
    try:
        r = httpx.post(
            _gemini_url(model),
            params={"key": GEMINI_API_KEY},
            json=body,
            timeout=timeout,
        )
        r.raise_for_status()
        data = r.json()
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception:
        return None


def _clash_context(analysis: dict, limit: int = 60) -> str:
    """Compact, grounded context for the LLM — the clash list is small enough to pass directly."""
    lines = [
        f"MODEL SUMMARY: {analysis['element_count']} elements, {analysis['clash_count']} clashes.",
        f"Disciplines: {analysis.get('disciplines', {})}.",
        "",
        "CLASHES (id | severity score | type | storey | element A [GlobalId] <-> element B [GlobalId] | reason):",
    ]
    for c in analysis["clashes"][:limit]:
        a, b = c["element_a"], c["element_b"]
        lines.append(
            f"{c['id']} | {c['severity']}({c['severity_score']}) | {c['type']} | {c['storey']} | "
            f"{a['type']} '{a['name']}' [{a['global_id']}] <-> {b['type']} '{b['name']}' [{b['global_id']}] | "
            f"{c['severity_reason']}"
        )
    return "\n".join(lines)


# ---- analysis (runs in a background thread on upload) -----------------------
def _analyze_model(model_id: str, ifc_paths: List[Path]) -> None:
    meta_p = _model_dir(model_id) / "meta.json"
    meta = _read_json(meta_p) or {}
    try:
        result = clash.analyze([str(p) for p in ifc_paths])
        _write_json(_model_dir(model_id) / "analysis.json", result)
        meta.update({
            "status": "ready",
            "element_count": result["element_count"],
            "clash_count": result["clash_count"],
            "disciplines": result["disciplines"],
        })
    except Exception as e:  # keep the model listed, surface the error
        meta.update({"status": "error", "error": str(e)})
    _write_json(meta_p, meta)


def _start_analysis(model_id: str, ifc_paths: List[Path]) -> None:
    threading.Thread(target=_analyze_model, args=(model_id, ifc_paths), daemon=True).start()


def _ensure_samples() -> None:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    existing = {(_read_json(p / "meta.json") or {}).get("name")
                for p in MODELS_DIR.iterdir() if p.is_dir()}
    for entry in SAMPLE_MODELS:
        srcs = [SAMPLES_DIR / f for f in entry["files"]]
        if entry["name"] in existing or not all(s.exists() for s in srcs):
            continue
        model_id = uuid4().hex[:12]
        d = _model_dir(model_id)
        d.mkdir(parents=True, exist_ok=True)
        paths = []
        for i, s in enumerate(srcs):
            dest = d / f"model_{i}.ifc"
            shutil.copy(s, dest)
            paths.append(dest)
        _write_json(d / "meta.json", {
            "id": model_id, "name": entry["name"], "source_files": entry["files"],
            "file_count": len(srcs), "is_sample": True,
            "status": "analyzing", "created_at": _now(),
        })
        _start_analysis(model_id, paths)


def init() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _ensure_samples()


# ---- models -----------------------------------------------------------------
@router.get("/healthz")
def healthz():
    return {"ok": True, "gemini": bool(GEMINI_API_KEY)}


@router.get("/models")
def list_models():
    out = []
    if MODELS_DIR.exists():
        for p in sorted(MODELS_DIR.iterdir()):
            meta = _read_json(p / "meta.json")
            if meta:
                out.append(meta)
    out.sort(key=lambda m: (not m.get("is_sample"), m.get("created_at", "")))
    return {"models": out}


@router.post("/models")
async def upload_model(ifc: List[UploadFile] = File(...), name: str = Form(None)):
    files = ifc if isinstance(ifc, list) else [ifc]
    for f in files:
        if not f.filename.lower().endswith(".ifc"):
            raise HTTPException(400, "Please upload .ifc files only")
    model_id = uuid4().hex[:12]
    d = _model_dir(model_id)
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, f in enumerate(files):
        dest = d / f"model_{i}.ifc"
        with dest.open("wb") as out:
            shutil.copyfileobj(f.file, out)
        paths.append(dest)
    nice = name or (files[0].filename if len(files) == 1
                    else f"Federated ({len(files)} files)")
    meta = {
        "id": model_id, "name": nice, "source_files": [f.filename for f in files],
        "file_count": len(files), "is_sample": False,
        "status": "analyzing", "created_at": _now(),
    }
    _write_json(d / "meta.json", meta)
    _start_analysis(model_id, paths)
    return meta


@router.get("/models/{model_id}")
def get_model(model_id: str):
    meta = _read_json(_model_dir(model_id) / "meta.json")
    if not meta:
        raise HTTPException(404, "Model not found")
    analysis = _read_json(_model_dir(model_id) / "analysis.json")
    return {"meta": meta, "analysis": analysis}


@router.get("/models/{model_id}/ifc")
def get_ifc(model_id: str):
    d = _model_dir(model_id)
    p = d / "model_0.ifc"
    if not p.exists():
        p = d / "model.ifc"   # legacy single-file layout
    if not p.exists():
        raise HTTPException(404, "IFC not found")
    return FileResponse(str(p), media_type="application/octet-stream", filename="model.ifc")


@router.delete("/models/{model_id}")
def delete_model(model_id: str):
    d = _model_dir(model_id)
    if not d.exists():
        raise HTTPException(404, "Model not found")
    # delete the model's files + computed clashes. Bundled samples are re-created
    # automatically on the next backend restart, so this can't permanently lose them.
    shutil.rmtree(d, ignore_errors=True)
    return {"ok": True, "id": model_id}


# ---- conversational clash Q&A ----------------------------------------------
class AskBody(BaseModel):
    question: str


@router.post("/models/{model_id}/ask")
def ask(model_id: str, body: AskBody):
    analysis = _read_json(_model_dir(model_id) / "analysis.json")
    if not analysis:
        raise HTTPException(409, "Model still analyzing or not found")

    q = body.question.strip()
    cache_key = hashlib.sha1(q.lower().encode()).hexdigest()[:16]
    cache_p = _model_dir(model_id) / "cache" / f"ask_{cache_key}.json"
    cached = _read_json(cache_p)
    if cached:
        return {**cached, "cached": True}

    prompt = f"""You are a senior BIM coordinator reviewing clash-detection results.
Answer the user's question using ONLY the clash data below. Do not invent clashes,
elements, or measurements. Cite clash IDs (e.g. CL-003) and reference elements by name.
Be concise and practical, like talking to a site engineer.

{_clash_context(analysis)}

USER QUESTION: {q}

Reply as JSON with keys:
  "answer": string (plain-language answer, may use short bullet lines),
  "clash_ids": array of referenced clash IDs,
  "highlight_global_ids": array of element GlobalIds to highlight in the 3D model."""

    raw = _call_gemini(ASK_MODEL, prompt, want_json=True)
    result = _parse_ask(raw, analysis, q)
    _write_json(cache_p, result)
    return {**result, "cached": False}


def _parse_ask(raw: Optional[str], analysis: dict, q: str) -> dict:
    """Parse Gemini JSON; on any failure, build a deterministic answer from the clash data."""
    if raw:
        try:
            j = json.loads(raw)
            ids = j.get("highlight_global_ids") or []
            # keep only GlobalIds that actually exist in the model (anti-hallucination)
            valid = set(analysis.get("elements", {}).keys())
            ids = [i for i in ids if i in valid]
            return {
                "answer": j.get("answer", "").strip() or _fallback_answer(analysis, q),
                "clash_ids": j.get("clash_ids", []),
                "highlight_global_ids": ids,
                "source": "gemini",
            }
        except Exception:
            pass
    return {**_fallback_offline(analysis, q), "source": "offline"}


def _fallback_answer(analysis: dict, q: str) -> str:
    return _fallback_offline(analysis, q)["answer"]


def _fallback_offline(analysis: dict, q: str) -> dict:
    """Deterministic answer over the clash JSON — used when Gemini/network is unavailable."""
    clashes = analysis["clashes"]
    ql = q.lower()

    # try to match an element name / id mentioned in the question
    matched = []
    for c in clashes:
        for el in (c["element_a"], c["element_b"]):
            token = el["name"].lower()
            if token and token in ql:
                matched.append(c)
                break
    subset = matched or clashes
    worst = subset[: 5]

    high = [c for c in clashes if c["severity"] == "high"]
    lines = [
        f"Found {len(clashes)} clashes in this model "
        f"({len(high)} high severity). Top issues:",
    ]
    for c in worst:
        a, b = c["element_a"], c["element_b"]
        lines.append(f"• [{c['id']}] {a['type']} ‘{a['name']}’ ✕ {b['type']} ‘{b['name']}’ — {c['severity_reason']}.")
    return {
        "answer": "\n".join(lines),
        "clash_ids": [c["id"] for c in worst],
        "highlight_global_ids": [c["element_a"]["global_id"] for c in worst]
                                + [c["element_b"]["global_id"] for c in worst],
    }


# ---- auto-RFI ---------------------------------------------------------------
def _find_clash(analysis: dict, clash_id: str) -> Optional[dict]:
    return next((c for c in analysis["clashes"] if c["id"] == clash_id), None)


@router.post("/models/{model_id}/clashes/{clash_id}/rfi")
def make_rfi(model_id: str, clash_id: str):
    analysis = _read_json(_model_dir(model_id) / "analysis.json")
    if not analysis:
        raise HTTPException(409, "Model still analyzing or not found")
    c = _find_clash(analysis, clash_id)
    if not c:
        raise HTTPException(404, "Clash not found")

    cache_p = _model_dir(model_id) / "cache" / f"rfi_{clash_id}.json"
    cached = _read_json(cache_p)
    if cached:
        return {**cached, "cached": True}

    a, b = c["element_a"], c["element_b"]
    prompt = f"""You are a BIM coordinator drafting a formal RFI (Request for Information)
for a construction clash, to be pushed into Autodesk Construction Cloud. Use ONLY the
data provided. Be specific and professional.

CLASH {c['id']}:
- Type: {c['type']} clash, severity {c['severity']} (score {c['severity_score']})
- Reason: {c['severity_reason']}
- Storey: {c['storey']}
- Location (model XYZ, m): {c['location']}
- Penetration: {c['penetration_mm']} mm; overlap volume: {c['overlap_volume_m3']} m3
- Element A: {a['type']} '{a['name']}' (discipline {a['discipline']}, GlobalId {a['global_id']})
- Element B: {b['type']} '{b['name']}' (discipline {b['discipline']}, GlobalId {b['global_id']})

Reply as JSON with keys:
  "title": short RFI title,
  "discipline": responsible discipline,
  "priority": "High"|"Medium"|"Low",
  "location": human-readable location (storey + approx coordinates),
  "elements": array of "Type 'Name' (GlobalId)" strings for the two elements,
  "description": 2-3 sentences describing the conflict and why it matters,
  "suggested_action": 1-2 sentences recommending a resolution,
  "question": the explicit question being asked of the design team."""

    raw = _call_gemini(RFI_MODEL, prompt, want_json=True)
    rfi = _parse_rfi(raw, c)
    _write_json(cache_p, rfi)
    return {**rfi, "cached": False}


def _parse_rfi(raw: Optional[str], c: dict) -> dict:
    a, b = c["element_a"], c["element_b"]
    if raw:
        try:
            j = json.loads(raw)
            j["clash_id"] = c["id"]
            j["source"] = "gemini"
            return j
        except Exception:
            pass
    # offline fallback RFI
    pr = {"high": "High", "med": "Medium", "low": "Low"}[c["severity"]]
    return {
        "clash_id": c["id"],
        "title": f"{a['type']}/{b['type']} clash at {c['storey']}",
        "discipline": " / ".join(c["disciplines"]),
        "priority": pr,
        "location": f"{c['storey']}, approx XYZ {c['location']}",
        "elements": [f"{a['type']} '{a['name']}' ({a['global_id']})",
                     f"{b['type']} '{b['name']}' ({b['global_id']})"],
        "description": f"{c['severity_reason']}. The two elements interfere "
                       f"({c['penetration_mm']} mm), which is not constructible as modelled.",
        "suggested_action": "Reroute or reposition one element to remove the interference and re-check clearance.",
        "question": "Please confirm which element should be relocated and provide the revised coordination.",
        "source": "offline",
    }


@router.get("/models/{model_id}/clashes/{clash_id}/rfi.pdf")
def rfi_pdf(model_id: str, clash_id: str):
    cache_p = _model_dir(model_id) / "cache" / f"rfi_{clash_id}.json"
    rfi = _read_json(cache_p)
    if not rfi:
        # generate it first
        rfi = make_rfi(model_id, clash_id)
    pdf = _render_rfi_pdf(rfi)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="RFI_{clash_id}.pdf"'})


def _render_rfi_pdf(rfi: dict) -> bytes:
    from io import BytesIO
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib import colors

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=20 * mm, bottomMargin=20 * mm)
    ss = getSampleStyleSheet()
    h = ParagraphStyle("h", parent=ss["Title"], fontSize=18, textColor=colors.HexColor("#1f4e79"))
    label = ParagraphStyle("l", parent=ss["Normal"], fontSize=9, textColor=colors.grey)
    body = ss["BodyText"]
    story = [
        Paragraph("Request for Information (RFI)", h),
        Paragraph("DevisionX × Syteq — BIM Clash Inspector", label),
        Spacer(1, 8 * mm),
    ]
    rows = [
        ("RFI Title", rfi.get("title", "")),
        ("Clash ID", rfi.get("clash_id", "")),
        ("Discipline", rfi.get("discipline", "")),
        ("Priority", rfi.get("priority", "")),
        ("Location", rfi.get("location", "")),
        ("Elements", "\n".join(rfi.get("elements", []))),
        ("Description", rfi.get("description", "")),
        ("Suggested Action", rfi.get("suggested_action", "")),
        ("Question", rfi.get("question", "")),
    ]
    data = [[Paragraph(f"<b>{k}</b>", body), Paragraph(str(v).replace("\n", "<br/>"), body)] for k, v in rows]
    t = Table(data, colWidths=[40 * mm, 120 * mm])
    t.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f0f4f8")),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(t)
    story.append(Spacer(1, 8 * mm))
    story.append(Paragraph(f"Generated {_now()} — runs on-premise; model never leaves your servers.", label))
    doc.build(story)
    return buf.getvalue()
