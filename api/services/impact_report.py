"""
Raport wpływu zmiany przepisów (PDF) per wydanie × organizacja (krok 1h, część 3; plan — sekcja 5): liczony wyłącznie
z zamrożonych danych wdrożenia (stan wdrożenia, migawki oceny przed/po, różnice per system, zadania naprawcze), więc
jest taki sam dziś i za rok — do pakietu komitetu (CRO-08/COMP-08). Teksty z i18n (namespace regulatory), fonty DejaVu.
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from i18n import t
from repositories import regulatory_llm_repository as llm_repo
from repositories import regulatory_repository as repo
from services.report_generator import _F, _FB  # rejestracja fontów DejaVu przy imporcie

_NAVY = colors.HexColor("#1B355E")
_TEAL = colors.HexColor("#00B4D8")


def _s(name: str, **kw) -> ParagraphStyle:
    d = {"fontName": _F, "fontSize": 9.5, "leading": 13.5}
    d.update(kw)
    return ParagraphStyle(name, **d)


S = {
    "brand": _s("brand", fontSize=22, fontName=_FB, leading=26, textColor=_TEAL, spaceAfter=2),
    "title": _s("title", fontSize=15, fontName=_FB, leading=19, textColor=_NAVY, spaceAfter=4),
    "meta": _s("meta", fontSize=8.5, leading=12, textColor=colors.grey, spaceAfter=10),
    "h2": _s("h2", fontSize=12, fontName=_FB, leading=16, textColor=_NAVY, spaceBefore=12, spaceAfter=5),
    "body": _s("body"), "small": _s("small", fontSize=7.5, leading=10.5, textColor=colors.grey),
    "cell": _s("cell", fontSize=8.5, leading=11.5), "cellb": _s("cellb", fontSize=8.5, leading=11.5, fontName=_FB, textColor=colors.white),
}


def _esc(v: Any) -> str:
    return str(v if v is not None and v != "" else "—").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _table(rows: list[list[Any]], widths: list[float], right_from: Optional[int] = None) -> Table:
    rich = [[Paragraph(_esc(c), S["cellb"] if i == 0 else S["cell"]) for c in row] for i, row in enumerate(rows)]
    tbl = Table(rich, colWidths=widths, repeatRows=1)
    style = [("BACKGROUND", (0, 0), (-1, 0), _NAVY), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F6FA")]),
             ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#D5DCE6")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
    if right_from is not None:
        style.append(("ALIGN", (right_from, 1), (-1, -1), "RIGHT"))
    tbl.setStyle(TableStyle(style))
    return tbl


def _d(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    return str(v)[:10]


def _pct(a: int, b: int) -> str:
    return f"{round(a * 100 / b)}%" if b else "—"


# ── Dane raportu (kontekst organizacji) ──────────────────────────────────────────────────────────────────────

async def build(release_id: str) -> Optional[dict[str, Any]]:
    rel = await llm_repo.release_for_report(release_id)
    if not rel or rel["rollout_status"] != "applied":
        return None
    deltas = [dict(d) for d in await repo.list_deltas(release_id=release_id, limit=5000)]
    system_ids = sorted({str(d["system_id"]) for d in deltas})
    snaps = await llm_repo.snapshots_for_systems(system_ids) if system_ids else []
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for s in snaps:                                   # po czasie: ostatnia migawka dla tego wydania = „po”, poprzednia = „przed”
        sid = str(s["system_id"])
        if s["release_id"] and str(s["release_id"]) == release_id:
            after[sid] = s
        elif sid not in after:
            before[sid] = s
    systems: list[dict[str, Any]] = []
    for sid in system_ids:
        ds = [d for d in deltas if str(d["system_id"]) == sid]
        kinds: dict[str, int] = {}
        for d in ds:
            kinds[d["kind"]] = kinds.get(d["kind"], 0) + 1
        b, a = before.get(sid), after.get(sid)
        systems.append({"system_id": sid, "name": ds[0]["system_name"], "kinds": kinds,
                        "before": {"overall": b["overall"], "gaps": b["gaps"], "upcoming": b["upcoming_gaps"]} if b else None,
                        "after": {"overall": a["overall"], "gaps": a["gaps"], "upcoming": a["upcoming_gaps"]} if a else None})
    kpi = {
        "systems_affected": len(system_ids), "systems_total": rel["systems_total"], "deltas": len(deltas),
        "new_gaps": sum(1 for d in deltas if d["kind"] == "new_gap"),
        "revalidate": sum(1 for d in deltas if d["kind"] == "changed_revalidate"),
        "classification_review": sum(1 for d in deltas if d["kind"] == "classification_review"),
        "date_shift": sum(1 for d in deltas if d["kind"] == "date_shift"),
        "relaxed": sum(1 for d in deltas if d["kind"] in ("relaxed", "withdrawn")),
        "compliant_before": sum(1 for s in systems if s["before"] and s["before"]["overall"] == "compliant"),
        "compliant_after": sum(1 for s in systems if s["after"] and s["after"]["overall"] == "compliant"),
        "gaps_before": sum(s["before"]["gaps"] for s in systems if s["before"]),
        "gaps_after": sum(s["after"]["gaps"] for s in systems if s["after"]),
        "needs_revalidation": await llm_repo.revalidation_count(system_ids),
    }
    return {
        "release": dict(rel), "sources": [dict(s) for s in await llm_repo.release_sources(rel["source_ids"] or [])],
        "changes": [dict(c) for c in await llm_repo.release_change_items(release_id)], "systems": systems, "deltas": deltas,
        "actions": [dict(a) for a in await llm_repo.actions_for_deltas(release_id)], "kpi": kpi,
    }


# ── PDF ───────────────────────────────────────────────────────────────────────────────────────────────────────

def render(data: dict[str, Any], *, org_name: str) -> bytes:
    rel, kpi = data["release"], data["kpi"]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2*cm, rightMargin=2*cm, topMargin=1.8*cm, bottomMargin=1.8*cm,
                            title=t("regulatory.report.title", jurisdiction=rel["jurisdiction"], version=rel["version"]), author="GOVai")
    W = A4[0] - 4*cm
    L = lambda k, **p: t(f"regulatory.report.{k}", **p)   # noqa: E731
    el: list[Any] = [
        Paragraph("GOVai", S["brand"]),
        Paragraph(_esc(L("title", jurisdiction=rel["jurisdiction"], version=rel["version"])), S["title"]),
        Paragraph(_esc(L("meta", org=org_name, release=rel["title"], published=_d(rel["published_at"]), applied=_d(rel["applied_at"]),
                         reviewer=rel["reviewed_by"] or "—")), S["meta"]),
        HRFlowable(width="100%", thickness=0.8, color=_TEAL), Spacer(1, 6),
    ]
    # Wskaźniki przed / po
    el.append(Paragraph(L("kpi_title"), S["h2"]))
    rows = [[L("cols.indicator"), L("cols.before"), L("cols.after")],
            [L("kpi.compliant_share"), _pct(kpi["compliant_before"], kpi["systems_affected"]), _pct(kpi["compliant_after"], kpi["systems_affected"])],
            [L("kpi.gaps"), kpi["gaps_before"], kpi["gaps_after"]],
            [L("kpi.needs_revalidation"), 0, kpi["needs_revalidation"]]]
    el.append(_table(rows, [W*0.6, W*0.2, W*0.2], right_from=1))
    el.append(Spacer(1, 6))
    el.append(Paragraph(_esc(L("summary", affected=kpi["systems_affected"], total=kpi["systems_total"], deltas=kpi["deltas"],
                               new_gaps=kpi["new_gaps"], revalidate=kpi["revalidate"], reviews=kpi["classification_review"],
                               shifts=kpi["date_shift"], relaxed=kpi["relaxed"])), S["body"]))
    # Źródła
    el.append(Paragraph(L("sources_title"), S["h2"]))
    if data["sources"]:
        rows = [[L("cols.source"), L("cols.identifier"), L("cols.publisher"), L("cols.version_date")]]
        rows += [[s["title"], s["identifier"], s["publisher"], _d(s["version_date"])] for s in data["sources"]]
        el.append(_table(rows, [W*0.42, W*0.24, W*0.18, W*0.16]))
    else:
        el.append(Paragraph(L("none"), S["small"]))
    # Zmiany wydania
    el.append(Paragraph(L("changes_title"), S["h2"]))
    if data["changes"]:
        rows = [[L("cols.article"), L("cols.change"), L("cols.requirement"), L("cols.addressee"), L("cols.effective"), L("cols.quote")]]
        for c in data["changes"]:
            rows.append([c["article_ref"], t(f"regulatory.change_kinds.{c['change_kind']}"), c["requirement_title"],
                         t(f"regulatory.addressees.{c['addressee']}"), _d(c["effective_from"]), (c["quote"] or "")[:300]])
        el.append(_table(rows, [W*0.11, W*0.12, W*0.23, W*0.12, W*0.12, W*0.30]))
    else:
        el.append(Paragraph(L("none"), S["small"]))
    # Systemy z różnicami
    el.append(Paragraph(L("systems_title"), S["h2"]))
    if data["systems"]:
        rows = [[L("cols.system"), L("cols.new_gaps"), L("cols.revalidate"), L("cols.other"), L("cols.before"), L("cols.after")]]
        for s in data["systems"]:
            k = s["kinds"]
            other = sum(v for kk, v in k.items() if kk not in ("new_gap", "changed_revalidate"))
            fmt = lambda x: f"{t('regulatory.overall.' + x['overall'])} ({x['gaps']})" if x else "—"   # noqa: E731
            rows.append([s["name"], k.get("new_gap", 0), k.get("changed_revalidate", 0), other, fmt(s["before"]), fmt(s["after"])])
        el.append(_table(rows, [W*0.34, W*0.11, W*0.13, W*0.1, W*0.16, W*0.16], right_from=1))
    else:
        el.append(Paragraph(L("none"), S["small"]))
    # Zadania
    el.append(Paragraph(L("actions_title"), S["h2"]))
    if data["actions"]:
        rows = [[L("cols.action"), L("cols.system"), L("cols.severity"), L("cols.status"), L("cols.owner"), L("cols.due")]]
        for a in data["actions"]:
            rows.append([a["title"], a["system_name"], a["severity"], a["status"], a["owner_name"], _d(a["due_date"])])
        el.append(_table(rows, [W*0.30, W*0.2, W*0.1, W*0.1, W*0.16, W*0.14]))
    else:
        el.append(Paragraph(L("none"), S["small"]))
    el += [Spacer(1, 14), HRFlowable(width="100%", thickness=0.5, color=colors.lightgrey),
           Paragraph(_esc(L("footer", release_id=str(rel["id"]))), S["small"])]
    doc.build(el)
    return buf.getvalue()
