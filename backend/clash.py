"""
Real geometric clash detection from IFC, via IfcOpenShell.

This is the substance of Demo 2: clashes are *computed* from the uploaded model's
geometry, not pre-authored. The pipeline is deliberately simple and fast so it runs
in seconds on real models and is easy to explain on the booth:

    1. Triangulate every physical element in WORLD coordinates (IfcOpenShell iterator).
    2. Reduce each element to a world-space axis-aligned bounding box (AABB) + metadata.
    3. Sweep-and-prune on X, then test AABB overlap for surviving pairs.
    4. Keep meaningful overlaps; classify hard-clash vs clearance; score severity.

AABB is an approximation (it can over-report on diagonal/L-shaped parts), so we lean on
discipline-pairing rules and a minimum-penetration threshold to suppress the obvious
false positives. The output JSON is keyed by IFC GlobalId so the in-browser viewer can
highlight the exact elements.

Runs under Python 3.11 (IfcOpenShell 0.8.x wheels). Standalone:

    python clash.py samples/Schependomlaan.ifc            # -> prints summary
    python clash.py samples/Schependomlaan.ifc out.json   # -> writes clash JSON
"""

from __future__ import annotations

import sys
import json
from typing import Dict, List, Any, Optional

import numpy as np
import ifcopenshell
import ifcopenshell.geom


# ---- element classification --------------------------------------------------
# Map IFC classes to a coarse "discipline" so we can prioritise cross-discipline
# clashes (a duct through a beam matters more than two adjacent finishes).
DISCIPLINE = {
    # Structural
    "IfcBeam": "Structural", "IfcColumn": "Structural", "IfcFooting": "Structural",
    "IfcSlab": "Structural", "IfcPile": "Structural", "IfcMember": "Structural",
    "IfcPlate": "Structural", "IfcReinforcingBar": "Structural",
    # Architectural
    "IfcWall": "Architectural", "IfcWallStandardCase": "Architectural",
    "IfcDoor": "Architectural", "IfcWindow": "Architectural",
    "IfcCovering": "Architectural", "IfcRailing": "Architectural",
    "IfcStair": "Architectural", "IfcStairFlight": "Architectural",
    "IfcRoof": "Architectural", "IfcCurtainWall": "Architectural",
    "IfcRamp": "Architectural", "IfcRampFlight": "Architectural",
    # MEP
    "IfcDuctSegment": "MEP", "IfcDuctFitting": "MEP", "IfcPipeSegment": "MEP",
    "IfcPipeFitting": "MEP", "IfcCableCarrierSegment": "MEP", "IfcCableSegment": "MEP",
    "IfcAirTerminal": "MEP", "IfcFlowSegment": "MEP", "IfcFlowFitting": "MEP",
    "IfcFlowTerminal": "MEP", "IfcSanitaryTerminal": "MEP", "IfcValve": "MEP",
    "IfcPump": "MEP", "IfcSpaceHeater": "MEP", "IfcLightFixture": "MEP",
    "IfcElectricAppliance": "MEP", "IfcOutlet": "MEP",
}

# Never participate in clashes: virtual / spatial / decorative containers.
EXCLUDE_TYPES = {
    "IfcSpace", "IfcOpeningElement", "IfcSite", "IfcBuilding", "IfcBuildingStorey",
    "IfcAnnotation", "IfcGrid", "IfcGridAxis", "IfcVirtualElement",
    "IfcSpaceHeaterType", "IfcFurnishingElement", "IfcFurniture",
}


def discipline_of(ifc_type: str) -> str:
    return DISCIPLINE.get(ifc_type, "Other")


# ---- geometry extraction -----------------------------------------------------
def extract_elements(ifc_path: str, on_progress=None) -> List[Dict[str, Any]]:
    """Triangulate every physical product and reduce it to a world-space AABB."""
    model = ifcopenshell.open(ifc_path)

    # storey lookup so each clash can report which level it's on
    storey_of: Dict[int, str] = {}
    for rel in model.by_type("IfcRelContainedInSpatialStructure"):
        struct = rel.RelatingStructure
        label = getattr(struct, "Name", None) or struct.is_a()
        for e in rel.RelatedElements:
            storey_of[e.id()] = label

    # NOTE: we use create_shape() per element with USE_WORLD_COORDS rather than the
    # geom.iterator — the threaded iterator deadlocks under our Docker runtime, while
    # per-element shaping is rock-solid and returns verts already in world coordinates.
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)

    products = [p for p in model.by_type("IfcProduct")
                if p.Representation is not None and p.is_a() not in EXCLUDE_TYPES]

    elements: List[Dict[str, Any]] = []
    for n, elem in enumerate(products, 1):
        try:
            shape = ifcopenshell.geom.create_shape(settings, elem)
            verts = np.array(shape.geometry.verts, dtype=float).reshape(-1, 3)
        except Exception:
            verts = np.empty((0, 3))
        if verts.size:
            mn = verts.min(axis=0)
            mx = verts.max(axis=0)
            elements.append({
                "ifc_id": elem.id(),
                "global_id": elem.GlobalId,
                "type": elem.is_a(),
                "name": (getattr(elem, "Name", None) or "").strip() or elem.is_a(),
                "discipline": discipline_of(elem.is_a()),
                "storey": storey_of.get(elem.id(), "—"),
                "min": mn.tolist(),
                "max": mx.tolist(),
                "centroid": ((mn + mx) / 2.0).tolist(),
                "diag": float(np.linalg.norm(mx - mn)),
            })
        if on_progress and n % 200 == 0:
            on_progress(n)
    return elements


# ---- clash detection ---------------------------------------------------------
def _overlap(a: Dict[str, Any], b: Dict[str, Any]):
    """Per-axis AABB overlap lengths (metres). Negative on any axis => no overlap."""
    amn, amx, bmn, bmx = a["min"], a["max"], b["min"], b["max"]
    ox = min(amx[0], bmx[0]) - max(amn[0], bmn[0])
    oy = min(amx[1], bmx[1]) - max(amn[1], bmn[1])
    oz = min(amx[2], bmx[2]) - max(amn[2], bmn[2])
    return ox, oy, oz


def detect_clashes(
    elements: List[Dict[str, Any]],
    hard_tol_m: float = 0.01,     # < 1 cm interpenetration is treated as "touching", ignored
    clearance_m: float = 0.025,   # near-misses within 2.5 cm -> clearance issue
    max_clashes: int = 400,
) -> List[Dict[str, Any]]:
    """Sweep-and-prune on X, then AABB overlap test. Returns ranked clash records."""
    order = sorted(range(len(elements)), key=lambda i: elements[i]["min"][0])
    clashes: List[Dict[str, Any]] = []

    for ii in range(len(order)):
        a = elements[order[ii]]
        a_max_x = a["max"][0]
        for jj in range(ii + 1, len(order)):
            b = elements[order[jj]]
            if b["min"][0] > a_max_x + clearance_m:
                break  # no later element can overlap on X -> prune the rest

            ox, oy, oz = _overlap(a, b)

            # hard clash: real interpenetration on all three axes
            if ox > hard_tol_m and oy > hard_tol_m and oz > hard_tol_m:
                if _is_expected_pair(a, b):
                    continue
                pen = min(ox, oy, oz)            # smallest overlap ~ penetration depth
                vol = ox * oy * oz
                clashes.append(_record(a, b, "hard", pen, vol, ox, oy, oz))
            # clearance: separated on exactly one axis by less than the tolerance
            else:
                gaps = [g for g in (ox, oy, oz)]
                neg = [g for g in gaps if g < 0]
                if len(neg) == 1 and abs(neg[0]) <= clearance_m and min(gaps[i] for i in range(3) if gaps[i] >= 0) > 0:
                    if a["discipline"] == b["discipline"] or a["discipline"] == "Other":
                        continue  # only flag cross-discipline clearance, keeps noise down
                    clashes.append(_record(a, b, "clearance", -neg[0], 0.0, ox, oy, oz))

    clashes.sort(key=lambda c: c["severity_score"], reverse=True)
    for i, c in enumerate(clashes[:max_clashes], 1):
        c["id"] = f"CL-{i:03d}"
    return clashes[:max_clashes]


def _is_expected_pair(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Suppress overlaps that are by-design rather than coordination errors."""
    # repeated members of the same family (e.g. parallel roof rafters "sporenkap")
    # produce huge AABB overlaps without truly intersecting — not coordination clashes.
    if a["type"] == b["type"]:
        base_a = a["name"].split("_(#")[0].strip()
        base_b = b["name"].split("_(#")[0].strip()
        if base_a and base_a == base_b:
            return True

    pair = {a["type"], b["type"]}
    OPENINGS = {"IfcDoor", "IfcWindow"}
    HOSTS = {"IfcWall", "IfcWallStandardCase", "IfcCurtainWall", "IfcSlab", "IfcRoof"}
    # a window/door sits inside its host wall/roof/slab on purpose (incl. skylights)
    if pair & OPENINGS and pair & HOSTS:
        return True
    # finishes/coverings (e.g. zinc roofing) hug the elements they clad
    if "IfcCovering" in pair and pair & {
        "IfcWall", "IfcWallStandardCase", "IfcSlab", "IfcRoof",
        "IfcBuildingElementPart", "IfcCovering",
    }:
        return True
    # roof build-up parts overlap the roof/slab they belong to
    if "IfcBuildingElementPart" in pair and pair & {"IfcRoof", "IfcSlab", "IfcBuildingElementPart"}:
        return True
    # railings sit on stairs/slabs by design
    if "IfcRailing" in pair and pair & {"IfcStair", "IfcStairFlight", "IfcSlab"}:
        return True
    # a member/plate inside its parent beam/column (steel connections) — by design
    if pair & {"IfcPlate", "IfcMember", "IfcDiscreteAccessory", "IfcFastener"} and \
       pair & {"IfcBeam", "IfcColumn", "IfcMember", "IfcPlate"}:
        return True
    return False


def _record(a, b, kind, penetration_m, volume_m3, ox, oy, oz) -> Dict[str, Any]:
    cx = (max(a["min"][0], b["min"][0]) + min(a["max"][0], b["max"][0])) / 2
    cy = (max(a["min"][1], b["min"][1]) + min(a["max"][1], b["max"][1])) / 2
    cz = (max(a["min"][2], b["min"][2]) + min(a["max"][2], b["max"][2])) / 2
    cross = a["discipline"] != b["discipline"]
    score, sev, why = _severity(kind, penetration_m, volume_m3, cross, a, b)
    return {
        "type": kind,
        "severity": sev,
        "severity_score": score,
        "severity_reason": why,
        "cross_discipline": cross,
        "disciplines": sorted({a["discipline"], b["discipline"]}),
        "penetration_mm": round(penetration_m * 1000, 1),
        "overlap_volume_m3": round(volume_m3, 4),
        "storey": a["storey"] if a["storey"] != "—" else b["storey"],
        "location": [round(cx, 3), round(cy, 3), round(cz, 3)],
        "element_a": {k: a[k] for k in ("global_id", "type", "name", "discipline")},
        "element_b": {k: b[k] for k in ("global_id", "type", "name", "discipline")},
    }


def _severity(kind, penetration_m, volume_m3, cross, a, b):
    """Simple, explainable 0-100 score. Bigger penetration + cross-discipline = worse."""
    pen_mm = penetration_m * 1000
    if kind == "clearance":
        return 25, "low", f"Clearance gap of {pen_mm:.0f} mm between {a['discipline']} and {b['discipline']} elements"
    # hard clash — gentle depth curve so only genuinely deep clashes top out
    score = min(70.0, pen_mm / 8.0)          # depth term (560 mm -> 70 pts)
    score += min(15.0, volume_m3 * 800)      # how much material actually overlaps
    if cross:
        score += 15                          # cross-discipline coordination failures hurt most
    score = round(min(100.0, score))
    sev = "high" if score >= 60 else "med" if score >= 30 else "low"
    disc = f"{a['discipline']}↔{b['discipline']}" if cross else a["discipline"]
    why = f"Hard clash, {pen_mm:.0f} mm interpenetration ({disc})"
    return score, sev, why


# ---- top-level entry ---------------------------------------------------------
def analyze(ifc_paths, on_progress=None) -> Dict[str, Any]:
    """Analyze one model, or several discipline models federated into one coordinate
    space (e.g. architecture + MEP). Pass a single path or a list of paths."""
    if isinstance(ifc_paths, str):
        ifc_paths = [ifc_paths]
    elements: List[Dict[str, Any]] = []
    for p in ifc_paths:
        elements.extend(extract_elements(p, on_progress=on_progress))
    clashes = detect_clashes(elements)
    if elements:
        mins = np.array([e["min"] for e in elements]).min(axis=0)
        maxs = np.array([e["max"] for e in elements]).max(axis=0)
        bbox = {"min": mins.tolist(), "max": maxs.tolist()}
    else:
        bbox = {"min": [0, 0, 0], "max": [0, 0, 0]}
    disc_counts: Dict[str, int] = {}
    for e in elements:
        disc_counts[e["discipline"]] = disc_counts.get(e["discipline"], 0) + 1
    return {
        "element_count": len(elements),
        "clash_count": len(clashes),
        "disciplines": disc_counts,
        "bbox": bbox,
        "clashes": clashes,
        # compact table indexed by GlobalId: metadata for the LLM, AABB for the viewer.
        "elements": {
            e["global_id"]: {
                "type": e["type"], "name": e["name"],
                "discipline": e["discipline"], "storey": e["storey"],
                "mn": [round(v, 3) for v in e["min"]],
                "mx": [round(v, 3) for v in e["max"]],
            }
            for e in elements
        },
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    path = sys.argv[1]
    print(f"Analyzing {path} ...")
    result = analyze(path, on_progress=lambda n: print(f"  ...{n} elements", flush=True))
    print(f"\nElements: {result['element_count']}  by discipline: {result['disciplines']}")
    print(f"Clashes:  {result['clash_count']}")
    by_sev: Dict[str, int] = {}
    for c in result["clashes"]:
        by_sev[c["severity"]] = by_sev.get(c["severity"], 0) + 1
    print(f"  severity: {by_sev}")
    print("\nTop clashes:")
    for c in result["clashes"][:8]:
        a, b = c["element_a"], c["element_b"]
        print(f"  [{c['id']}] {c['severity'].upper():4} {c['severity_score']:3}  "
              f"{a['type']}({a['name']}) ⟷ {b['type']}({b['name']})  {c['severity_reason']}")
    if len(sys.argv) > 2:
        with open(sys.argv[2], "w") as f:
            json.dump(result, f, indent=2)
        print(f"\nWrote {sys.argv[2]}")
