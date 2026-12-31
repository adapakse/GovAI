"""
Pakiet PDF z migawki (039): liczony wyłącznie z zapisanego payloadu i wskaźników, nie ze stanu bieżącego —
dokument na posiedzenie komitetu/rady musi odpowiadać temu, co zapisano w dniu X. Teksty przez i18n
(namespace snapshots, język żądania). Fonty i style jak w pozostałych raportach (DejaVu — polskie znaki).
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import HRFlowable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from i18n import t
from services.report_generator import _F, _FB  # rejestracja fontów DejaVu dzieje się przy imporcie

_NAVY = colors.HexColor("#1B355E")
_TEAL = colors.HexColor("#00B4D8")
_KPI_ORDER = ("systems_total", "systems_high", "systems_production", "risks_open", "risks_high",
              "obligations_declared", "obligations_validated", "obligations_gaps", "evidence_current",
              "evidence_review", "evidence_expiring", "actions_open", "actions_overdue", "actions_critical",
              "approvals_pending", "calls_total", "calls_blocked", "calls_pii", "cost_eur", "decisions",
              "regulatory_systems_affected", "regulatory_new_gaps", "regulatory_revalidate",
              "incidents_open", "incidents_critical", "incidents_material", "kri_breaches_open", "kri_critical",
              "board_questions_open", "opinions_dissent", "governance_decisions", "commitments_open", "commitments_overdue",
              "access_keys_overdue", "access_shared_keys", "access_keys_unused", "access_requests_pending",
              "discovery_resources", "discovery_unmanaged", "discovery_monitored", "discovery_security_findings",
              "value_annual_net", "value_realised_benefit", "value_systems_without_case", "value_risk_overrides")


def _s(name: str, **kw) -> ParagraphStyle:
    d = {"fontName": _F, "fontSize": 9.5, "leading": 13.5}
    d.update(kw)
    return ParagraphStyle(name, **d)


S = {
    "brand": _s("brand", fontSize=22, fontName=_FB, leading=26, textColor=_TEAL, spaceAfter=2),
    "title": _s("title", fontSize=15, fontName=_FB, leading=19, textColor=_NAVY, spaceAfter=4),
    "meta": _s("meta", fontSize=8.5, leading=12, textColor=colors.grey, spaceAfter=10),
    "h2": _s("h2", fontSize=12, fontName=_FB, leading=16, textColor=_NAVY, spaceBefore=12, spaceAfter=5),
    "body": _s("body"),
    "small": _s("small", fontSize=7.5, leading=10.5, textColor=colors.grey),
    "cell": _s("cell", fontSize=8.5, leading=11.5),
    "cellb": _s("cellb", fontSize=8.5, leading=11.5, fontName=_FB, textColor=colors.white),
}


def _esc(v: Any) -> str:
    return str(v if v is not None else "—").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _table(rows: list[list[Any]], widths: list[float], align_right_from: int | None = None) -> Table:
    rich = [[Paragraph(_esc(c), S["cellb"] if i == 0 else S["cell"]) for c in row] for i, row in enumerate(rows)]
    tbl = Table(rich, colWidths=widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), _NAVY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F6FA")]),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#D5DCE6")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    if align_right_from is not None:
        style.append(("ALIGN", (align_right_from, 1), (-1, -1), "RIGHT"))
    tbl.setStyle(TableStyle(style))
    return tbl


def _num(v: Any) -> str:
    if isinstance(v, float) and not v.is_integer():
        return f"{v:.2f}"
    return str(int(v)) if isinstance(v, (int, float)) else _esc(v)


def _delta(v: float) -> str:
    if not v:
        return "0"
    return f"+{_num(v)}" if v > 0 else _num(v)


def _date(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return iso or "—"


def _label(group: str, code: Any) -> str:
    return t(f"snapshots.labels.{group}.{code}") if code else "—"


def render(snap: dict[str, Any], *, org_name: str) -> bytes:
    p: dict[str, Any] = snap["payload"]
    kind = snap["kind"]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2*cm, rightMargin=2*cm, topMargin=1.8*cm, bottomMargin=1.8*cm,
                            title=snap["title"], author="GOVai")
    W = A4[0] - 4*cm
    el: list[Any] = [
        Paragraph("GOVai", S["brand"]),
        Paragraph(_esc(snap["title"]), S["title"]),
        Paragraph(_esc(t("snapshots.pdf.meta", org=org_name, kind=(snap.get("payload") or {}).get("committee", {}).get("name") if kind == "committee" else t(f"snapshots.kinds.{kind}"),
                         date=_date(snap["created_at"]), by=snap.get("created_by_name") or "—")), S["meta"]),
        HRFlowable(width="100%", thickness=0.8, color=_TEAL), Spacer(1, 6),
    ]

    # Wskaźniki + porównanie
    el.append(Paragraph(t("snapshots.pdf.kpi_title"), S["h2"]))
    d = snap.get("diff") or {}
    kp = snap.get("kpis") or {}
    if d:
        el.append(Paragraph(_esc(t("snapshots.pdf.compared")), S["small"]))
        rows = [[t("snapshots.pdf.cols.indicator"), t("snapshots.pdf.cols.current"), t("snapshots.pdf.cols.previous"), t("snapshots.pdf.cols.delta")]]
        for key in _KPI_ORDER:
            if key in kp:
                dd = d.get(key)
                rows.append([t(f"snapshots.kpi.{key}"), _num(kp[key]), _num(dd["previous"]) if dd else "—", _delta(dd["delta"]) if dd else "—"])
        el.append(_table(rows, [W*0.52, W*0.16, W*0.16, W*0.16], align_right_from=1))
    else:
        el.append(Paragraph(_esc(t("snapshots.pdf.first")), S["small"]))
        rows = [[t("snapshots.pdf.cols.indicator"), t("snapshots.pdf.cols.current")]]
        rows += [[t(f"snapshots.kpi.{key}"), _num(kp[key])] for key in _KPI_ORDER if key in kp]
        el.append(_table(rows, [W*0.7, W*0.3], align_right_from=1))

    # Systemy wg etapu i ryzyka
    sysm = p.get("systems") or {}
    if sysm:
        el.append(Paragraph(t("snapshots.pdf.systems_title"), S["h2"]))
        stages = [(s, n) for s, n in (sysm.get("by_stage") or {}).items() if n]
        risks = [(r, n) for r, n in (sysm.get("by_risk") or {}).items() if n]
        el.append(Paragraph(_esc(t("snapshots.pdf.by_stage") + ": " + (", ".join(f"{_label('stages', s)} {n}" for s, n in stages) or "—")), S["body"]))
        el.append(Paragraph(_esc(t("snapshots.pdf.by_risk") + ": " + (", ".join(f"{_label('risk', r)} {n}" for r, n in risks) or "—")), S["body"]))

    # Wnioski oczekujące (listy — nie dla rady)
    appr = p.get("approvals")
    if isinstance(appr, list):
        el.append(Paragraph(t("snapshots.pdf.approvals_title"), S["h2"]))
        if appr:
            rows = [[t("snapshots.pdf.cols.system"), t("snapshots.pdf.cols.target"), t("snapshots.pdf.cols.risk"), t("snapshots.pdf.cols.gates"), t("snapshots.pdf.cols.since")]]
            for a in appr:
                rows.append([a.get("system_name"), _label("stages", a.get("target_stage")), _label("risk", a.get("risk_level")),
                             ", ".join(_label("gates", g) for g in (a.get("pending_gates") or [])), _date(a.get("created_at"))[:10]])
            el.append(_table(rows, [W*0.32, W*0.14, W*0.14, W*0.24, W*0.16]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))

    # Ryzyka
    risks_b = p.get("risks")
    if isinstance(risks_b, dict) and isinstance(risks_b.get("items"), list):
        el.append(Paragraph(t("snapshots.pdf.risks_title"), S["h2"]))
        if risks_b["items"]:
            rows = [[t("snapshots.pdf.cols.score"), t("snapshots.pdf.cols.risk_title"), t("snapshots.pdf.cols.system"), t("snapshots.pdf.cols.treatment"), t("snapshots.pdf.cols.status"), t("snapshots.pdf.cols.owner")]]
            for r in risks_b["items"]:
                rows.append([r.get("score"), r.get("title"), r.get("system_name"), _label("treatments", r.get("treatment")), _label("risk_status", r.get("status")), r.get("owner_name")])
            el.append(_table(rows, [W*0.10, W*0.28, W*0.20, W*0.15, W*0.13, W*0.14]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))

    # Obowiązki per system
    ob = p.get("obligations")
    if isinstance(ob, dict) and isinstance(ob.get("systems"), list):
        el.append(Paragraph(t("snapshots.pdf.obligations_title"), S["h2"]))
        rows = [[t("snapshots.pdf.cols.system"), t("snapshots.pdf.cols.risk"), t("snapshots.pdf.cols.stage"), t("snapshots.pdf.cols.declared"), t("snapshots.pdf.cols.validated"), t("snapshots.pdf.cols.gaps")]]
        for s_ in ob["systems"]:
            gaps = (s_.get("required") or 0) - (s_.get("declared") or 0) + (s_.get("declared_gaps") or 0)
            rows.append([s_.get("name"), _label("risk", s_.get("risk_level")), _label("stages", s_.get("lifecycle_stage")),
                         f"{s_.get('declared', 0)}/{s_.get('required', 0)}", s_.get("validated", 0), gaps])
        el.append(_table(rows, [W*0.34, W*0.14, W*0.14, W*0.13, W*0.13, W*0.12], align_right_from=3))

    # Dowody wygasające
    ev = p.get("evidence")
    if isinstance(ev, dict) and isinstance(ev.get("expiring_items"), list):
        el.append(Paragraph(t("snapshots.pdf.evidence_title"), S["h2"]))
        if ev["expiring_items"]:
            rows = [[t("snapshots.pdf.cols.evidence"), t("snapshots.pdf.cols.system"), t("snapshots.pdf.cols.status"), t("snapshots.pdf.cols.valid_until")]]
            for e in ev["expiring_items"]:
                rows.append([e.get("title"), e.get("system_name"), _label("review", e.get("review_status")), (e.get("valid_until") or "—")[:10]])
            el.append(_table(rows, [W*0.40, W*0.28, W*0.16, W*0.16]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))

    # Działania
    ac = p.get("actions")
    if isinstance(ac, dict) and isinstance(ac.get("items"), list):
        el.append(Paragraph(t("snapshots.pdf.actions_title"), S["h2"]))
        if ac["items"]:
            rows = [[t("snapshots.pdf.cols.severity"), t("snapshots.pdf.cols.action"), t("snapshots.pdf.cols.system"), t("snapshots.pdf.cols.status"), t("snapshots.pdf.cols.due")]]
            for a in ac["items"]:
                due = (a.get("due_date") or "—")[:10] + (" !" if a.get("overdue") else "")
                rows.append([_label("severity", a.get("severity")), a.get("title"), a.get("system_name"), _label("action_status", a.get("status")), due])
            el.append(_table(rows, [W*0.12, W*0.36, W*0.24, W*0.14, W*0.14]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))

    # Bramki (CTO)
    gw = p.get("gateway")
    if isinstance(gw, dict) and isinstance(gw.get("gateways"), list):
        el.append(Paragraph(t("snapshots.pdf.gateways_title"), S["h2"]))
        if gw["gateways"]:
            rows = [[t("snapshots.pdf.cols.gateway"), t("snapshots.pdf.cols.version"), t("snapshots.pdf.cols.status"), t("snapshots.pdf.cols.last_seen")]]
            for g in gw["gateways"]:
                rows.append([g.get("name"), g.get("gateway_version"), t("snapshots.pdf.stale") if g.get("stale") else g.get("status"), _date(g.get("last_seen_at") or "")])
            el.append(_table(rows, [W*0.40, W*0.15, W*0.20, W*0.25]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))

    # Zmiany przepisów (042)
    reg = p.get("regulatory")
    if isinstance(reg, dict):
        el.append(Paragraph(t("snapshots.pdf.regulatory_title"), S["h2"]))
        latest = reg.get("latest")
        if latest:
            el.append(Paragraph(_esc(t("snapshots.pdf.regulatory_latest", jurisdiction=latest.get("jurisdiction"), version=latest.get("version"),
                                       date=_date(latest.get("applied_at") or "")[:10], systems=latest.get("systems_affected", 0),
                                       gaps=latest.get("new_gaps", 0), reval=reg.get("needs_revalidation", 0),
                                       reviews=latest.get("classification_review", 0))), S["body"]))
        else:
            el.append(Paragraph(t("snapshots.pdf.regulatory_none"), S["small"]))

    # Decyzje
    dec = p.get("decisions")
    if isinstance(dec, list):
        el.append(Paragraph(t("snapshots.pdf.decisions_title"), S["h2"]))
        if dec:
            rows = [[t("snapshots.pdf.cols.system"), t("snapshots.pdf.cols.target"), t("snapshots.pdf.cols.risk"), t("snapshots.pdf.cols.decision"), t("snapshots.pdf.cols.decided")]]
            for d_ in dec:
                rows.append([d_.get("system_name"), _label("stages", d_.get("target_stage")), _label("risk", d_.get("risk_level")),
                             _label("decision", d_.get("status")), _date(d_.get("decided_at") or "")[:10]])
            el.append(_table(rows, [W*0.34, W*0.16, W*0.16, W*0.16, W*0.18]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))

    # Incydenty i KRI (044) — listy tylko gdy widok je ma (rada: same liczby w tabeli wskaźników)
    inc = p.get("incidents")
    if isinstance(inc, dict) and isinstance(inc.get("items"), list):
        el.append(Paragraph(t("snapshots.pdf.incidents_title"), S["h2"]))
        if inc["items"]:
            rows = [[t("snapshots.pdf.cols.number"), t("snapshots.pdf.cols.incident"), t("snapshots.pdf.cols.severity"), t("snapshots.pdf.cols.status"), t("snapshots.pdf.cols.system"), t("snapshots.pdf.cols.since")]]
            for i in inc["items"]:
                rows.append([f"INC-{int(i.get('seq') or 0):04d}", i.get("title"), _label("severity", i.get("severity")), _label("incident_status", i.get("status")),
                             i.get("system_name"), _date(i.get("detected_at") or "")[:10]])
            el.append(_table(rows, [W*0.12, W*0.34, W*0.12, W*0.14, W*0.16, W*0.12]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))
    kr = p.get("kris")
    if isinstance(kr, dict) and isinstance(kr.get("items"), list):
        el.append(Paragraph(t("snapshots.pdf.kris_title"), S["h2"]))
        if kr["items"]:
            rows = [[t("snapshots.pdf.cols.indicator"), t("snapshots.pdf.cols.current"), t("snapshots.pdf.cols.warn"), t("snapshots.pdf.cols.critical"), t("snapshots.pdf.cols.status")]]
            for k_ in kr["items"]:
                rows.append([k_.get("name"), _num(float(k_.get("last_value") or 0)), _num(float(k_.get("warn_threshold") or 0)), _num(float(k_.get("critical_threshold") or 0)), _label("kri_status", k_.get("last_status"))])
            el.append(_table(rows, [W*0.40, W*0.15, W*0.15, W*0.15, W*0.15], align_right_from=1))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))

    # Tożsamości agentów (051): stan poświadczeń w liczbach (bez list kluczy)
    acc = p.get("access")
    if isinstance(acc, dict):
        el.append(Paragraph(t("snapshots.pdf.access_title"), S["h2"]))
        rows = [[t("snapshots.pdf.cols.indicator"), t("snapshots.pdf.cols.current")]]
        for key, kpi in (("keys_overdue_rotation", "access_keys_overdue"), ("shared_keys", "access_shared_keys"),
                         ("keys_unused", "access_keys_unused"), ("keys_without_owner", "access_keys_without_owner"),
                         ("requests_pending", "access_requests_pending"), ("other_credentials", "access_other_credentials")):
            rows.append([t(f"snapshots.kpi.{kpi}"), _num(float(acc.get(key) or 0))])
        el.append(_table(rows, [W*0.75, W*0.25], align_right_from=1))

    # Odkrywanie (052): pokrycie zasobów AI w skanowanych subskrypcjach — z zastrzeżeniem o kompletności
    dis = p.get("discovery")
    if isinstance(dis, dict):
        el.append(Paragraph(t("snapshots.pdf.discovery_title"), S["h2"]))
        cov = dis.get("coverage") or {}
        rows = [[t("snapshots.pdf.cols.indicator"), t("snapshots.pdf.cols.current")]]
        rows.append([t("snapshots.kpi.discovery_resources"), _num(float(dis.get("resources") or 0))])
        for c in ("unmanaged", "known", "monitored", "controlled"):
            rows.append([t(f"snapshots.pdf.discovery_coverage.{c}"), _num(float(cov.get(c) or 0))])
        rows.append([t("snapshots.pdf.discovery_systems_without_resource"), _num(float(dis.get("systems_without_resource") or 0))])
        rows.append([t("snapshots.kpi.discovery_security_findings"), _num(float(dis.get("security_findings") or 0))])
        el.append(_table(rows, [W*0.75, W*0.25], align_right_from=1))
        el.append(Paragraph(t("snapshots.pdf.discovery_disclaimer"), S["small"]))

    # Wartość biznesowa (054): sumy portfela w walucie organizacji; rekomendacje (limity ryzyka wygrywają z wartością)
    val = p.get("value")
    if isinstance(val, dict):
        cur = val.get("currency") or "EUR"
        el.append(Paragraph(t("snapshots.pdf.value_title", currency=cur), S["h2"]))
        rows = [[t("snapshots.pdf.cols.indicator"), t("snapshots.pdf.cols.current")]]
        for key in ("annual_benefit", "annual_cost", "annual_net", "realised_benefit", "model_usage_annual"):
            rows.append([t(f"snapshots.pdf.value.{key}"), _num(float(val.get(key) or 0))])
        for key in ("with_validated_case", "without_case", "risk_overrides", "pending_validations"):
            rows.append([t(f"snapshots.pdf.value.{key}"), _num(float(val.get(key) or 0))])
        for rec, n in (val.get("by_recommendation") or {}).items():
            rows.append([t(f"snapshots.pdf.value.rec_{rec}"), _num(float(n or 0))])
        el.append(_table(rows, [W*0.75, W*0.25], align_right_from=1))
        el.append(Paragraph(t("snapshots.pdf.value_disclaimer"), S["small"]))

    # Ład (047): pytania i odpowiedzi, opinie niezależne, decyzje i zobowiązania; dopisek o uchwałach
    gov = p.get("governance")
    if isinstance(gov, dict):
        el.append(Paragraph(t("snapshots.pdf.governance_title"), S["h2"]))
        qs = gov.get("questions") or []
        el.append(Paragraph(t("snapshots.pdf.questions_title"), S["h3"] if "h3" in S else S["body"]))
        if qs:
            rows = [[t("snapshots.pdf.cols.question"), t("snapshots.pdf.cols.asked_by"), t("snapshots.pdf.cols.answer"), t("snapshots.pdf.cols.status")]]
            for q in qs:
                rows.append([q.get("title"), q.get("created_by_name"), (q.get("last_answer") or "—")[:300], _label("thread_status", q.get("status"))])
            el.append(_table(rows, [W*0.28, W*0.17, W*0.40, W*0.15]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))
        ops = gov.get("opinions") or []
        if ops:
            el.append(Paragraph(t("snapshots.pdf.opinions_title"), S["body"]))
            rows = [[t("snapshots.pdf.cols.opinion"), t("snapshots.pdf.cols.stance"), t("snapshots.pdf.cols.system"), t("snapshots.pdf.cols.asked_by")]]
            for o in ops:
                rows.append([o.get("title"), _label("stance", o.get("stance")), o.get("system_name"), o.get("created_by_name")])
            el.append(_table(rows, [W*0.40, W*0.15, W*0.25, W*0.20]))
        decs = gov.get("decisions") or []
        el.append(Paragraph(t("snapshots.pdf.register_title"), S["body"]))
        if decs:
            rows = [[t("snapshots.pdf.cols.number"), t("snapshots.pdf.cols.decision_title"), t("snapshots.pdf.cols.body"), t("snapshots.pdf.cols.decision"), t("snapshots.pdf.cols.decided")]]
            for d_ in decs:
                rows.append([d_.get("number"), d_.get("title"), _label("body", d_.get("body")), _label("outcome", d_.get("outcome")), (d_.get("decided_at") or "")[:10]])
            el.append(_table(rows, [W*0.12, W*0.38, W*0.20, W*0.15, W*0.15]))
        else:
            el.append(Paragraph(t("snapshots.pdf.none"), S["small"]))
        coms = gov.get("commitments") or []
        if coms:
            el.append(Paragraph(t("snapshots.pdf.commitments_title"), S["body"]))
            rows = [[t("snapshots.pdf.cols.commitment"), t("snapshots.pdf.cols.owner"), t("snapshots.pdf.cols.due"), t("snapshots.pdf.cols.status")]]
            for c in coms:
                due = (c.get("due_date") or "—")[:10] + (" !" if c.get("overdue") else "")
                rows.append([c.get("title"), c.get("owner_name"), due, _label("commitment_status", c.get("status"))])
            el.append(_table(rows, [W*0.46, W*0.22, W*0.16, W*0.16]))
        el.append(Paragraph(_esc(t("snapshots.pdf.resolutions_note")), S["small"]))

    el += [Spacer(1, 14), HRFlowable(width="100%", thickness=0.5, color=colors.lightgrey),
           Paragraph(_esc(t("snapshots.pdf.footer", id=snap["id"], period=snap.get("period_days", 90))), S["small"])]
    doc.build(el)
    return buf.getvalue()
