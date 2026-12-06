"""
Strona podglądu treści sprawy nadzoru w Local Gateway (plan E4.1; projekt §9 wariant A, D15).

Panel GovAI pokazuje recenzentowi metadane sprawy i link „Pokaż treść” → adres tej bramki w sieci klienta:
    GET /oversight/{id}#token=…        → lekka strona HTML (skrypt czyta token z fragmentu)
    GET /oversight/{id}/content        → JSON z treścią z lokalnego dziennika (Authorization: Bearer <token>)
Token (5 min) wystawia platforma kluczem przypiętym przy rejestracji; aud = ta bramka, sub = ta sprawa.
Treść nie opuszcza sieci klienta; każde wyświetlenie trafia do outboxu jako zdarzenie `content_viewed`
(kto, kiedy, która sprawa — bez treści). Dodatkowo dla aplikacji klienta:
    GET /v1/oversight/{id}             → status decyzji (klucz API organizacji), bez treści.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from html import escape
from typing import Any, Optional
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from i18n import t
from lgw.content_token import ContentTokenInvalid, verify
from models import AuditEntry

logger = logging.getLogger(__name__)
router = APIRouter()

# Zależności ustawiane przez lgw.boot (brak bazy — wszystko z dysku bramki).
_journal = None
_store = None
_identity = None
_events = None


def configure(journal, store, identity, events) -> None:
    global _journal, _store, _identity, _events
    _journal, _store, _identity, _events = journal, store, identity, events


def _platform_keys() -> list[str]:
    keys = _store.platform_keys() if _store else None
    if not keys:
        return []
    out = [keys["public_key"]]
    if keys.get("next"):
        out.append(keys["next"]["public_key"])
    return out


def _decision(oversight_id: str) -> Optional[dict[str, Any]]:
    return _journal.find_by_ref_kind(oversight_id, "decision") if _journal else None


@router.get("/oversight/{oversight_id}", response_class=HTMLResponse, include_in_schema=False)
async def content_page(oversight_id: str):
    """Powłoka HTML — bez treści; treść dociąga skrypt tokenem z fragmentu adresu."""
    labels = {k: t(f"oversight.page.{k}") for k in
              ("title", "loading", "agent", "submitted", "original", "forwarded", "decision", "pending",
               "invalidToken", "notFound", "footer", "role", "closeHint")}
    labels_js = "{" + ",".join(f'"{k}":"{escape(v)}"' for k, v in labels.items()) + "}"
    html = f"""<!doctype html><html lang="{escape(t('oversight.page.lang'))}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<meta name="robots" content="noindex,nofollow"><title>{escape(labels['title'])}</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;margin:0;background:#0f1a2b;color:#e6edf3}}
main{{max-width:900px;margin:0 auto;padding:24px}}h1{{font-size:18px;margin:0 0 4px}}.sub{{color:#8aa0b8;font-size:13px}}
section{{background:#16233a;border:1px solid #27405f;border-radius:10px;padding:14px 16px;margin-top:16px}}
h2{{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:#8aa0b8;margin:0 0 10px}}
.msg{{border-left:3px solid #2f6fed;padding:6px 10px;margin:6px 0;white-space:pre-wrap;word-break:break-word}}
.msg.system{{border-color:#8aa0b8}}.msg.assistant{{border-color:#2bb673}}.role{{font-size:11px;color:#8aa0b8;text-transform:uppercase}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;background:#27405f}}
.err{{background:#3a1a1a;border-color:#7a2e2e}}footer{{color:#5d7390;font-size:12px;margin-top:24px}}</style></head>
<body><main><h1>{escape(labels['title'])}</h1><div class="sub" id="meta">{escape(labels['loading'])}</div>
<div id="out"></div><footer>{escape(labels['footer'])}</footer></main>
<script>
(function(){{
 const L={labels_js}; const id={oversight_id!r}; const tok=(location.hash.match(/token=([^&]+)/)||[])[1];
 history.replaceState(null,'',location.pathname);
 const out=document.getElementById('out'), meta=document.getElementById('meta');
 const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));
 const txt=m=>typeof m.content==='string'?m.content:Array.isArray(m.content)?m.content.map(p=>p.text||'').join(' '):JSON.stringify(m.content);
 const block=(title,msgs)=>'<section><h2>'+esc(title)+'</h2>'+(msgs||[]).map(m=>'<div class="msg '+esc(m.role)+'"><div class="role">'+esc(m.role)+'</div>'+esc(txt(m))+'</div>').join('')+'</section>';
 if(!tok){{out.innerHTML='<section class="err">'+esc(L.invalidToken)+'</section>';meta.textContent='';return;}}
 fetch(location.pathname+'/content',{{headers:{{'Authorization':'Bearer '+tok,'Accept':'application/json'}}}})
 .then(async r=>{{if(r.status===404)throw new Error(L.notFound);if(!r.ok)throw new Error(L.invalidToken);return r.json();}})
 .then(d=>{{
   meta.innerHTML=esc(L.agent)+': <b>'+esc(d.agent_name)+'</b> · '+esc(L.submitted)+': '+esc(new Date(d.time*1000).toLocaleString())+' · '+esc(L.role)+': '+esc(d.reviewer||'');
   const dec=d.decision?'<span class="badge">'+esc(d.decision.action)+' · '+esc(new Date(d.decision.decided_at*1000).toLocaleString())+'</span>':'<span class="badge">'+esc(L.pending)+'</span>';
   out.innerHTML='<section><h2>'+esc(L.decision)+'</h2>'+dec+'</section>'+block(L.original,d.messages_original)+block(L.forwarded,d.messages_forwarded)+'<p class="sub">'+esc(L.closeHint)+'</p>';
 }}).catch(e=>{{out.innerHTML='<section class="err">'+esc(e.message)+'</section>';meta.textContent='';}});
}})();
</script></body></html>"""
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                       "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'"})


@router.get("/oversight/{oversight_id}/content", include_in_schema=False)
async def content_json(oversight_id: str, request: Request, authorization: Optional[str] = Header(None)):
    if not _journal or not _identity or not _identity.gateway_id:
        raise HTTPException(503, t("errors.configUnavailable"))
    token = authorization[7:].strip() if authorization and authorization.startswith("Bearer ") else ""
    try:
        claims = verify(token, _platform_keys(), _identity.gateway_id, oversight_id)
    except ContentTokenInvalid as exc:
        logger.warning("Podgląd treści sprawy %s odrzucony: %s", oversight_id, exc)
        raise HTTPException(401, t("oversight.page.invalidToken"))
    entry = _journal.find_by_ref_kind(oversight_id, "oversight")
    if not entry:
        raise HTTPException(404, t("oversight.page.notFound"))
    decision = _decision(oversight_id)
    reviewer = str(claims.get("reviewer") or "")
    # Rozliczalność: kto i kiedy zobaczył treść — metadane do platformy, bez treści.
    if _events:
        _events.audit(AuditEntry(
            agent_id=entry.get("agent_id") or "", agent_name=entry.get("agent_name") or "", task_id=entry.get("task_id") or "",
            call_id=str(uuid4()), event_type="content_viewed", policy_result="allowed", pii_categories=[], pii_count=0,
            input_hash="", model_used=entry.get("model") or "", tenant_id=_identity.tenant_id,
            # Panel pokazuje atrybucję jako funkcja / użytkownik końcowy / klient — recenzent idzie w end_user.
            metadata={"oversight_id": oversight_id, "attribution": {
                "feature": "oversight-content-view", "end_user": reviewer, "user_id": reviewer,
                "client": request.client.host if request.client else ""}},
        ))
    return JSONResponse({
        "oversight_id": oversight_id, "agent_name": entry.get("agent_name"), "agent_id": entry.get("agent_id"),
        "task_id": entry.get("task_id"), "model": entry.get("model"), "time": entry.get("time"), "reviewer": reviewer,
        "messages_original": entry.get("messages_original") or [], "messages_forwarded": entry.get("messages_forwarded") or [],
        "decision": {"action": decision["action"], "decided_at": decision["time"]} if decision else None,
    }, headers={"Cache-Control": "no-store"})


@router.get("/v1/oversight/{oversight_id}")
async def oversight_status(oversight_id: str, request: Request):
    """Status decyzji dla aplikacji klienta (klucz API organizacji — AuthMiddleware). Bez treści."""
    if not _journal:
        raise HTTPException(503, t("errors.configUnavailable"))
    entry = _journal.find_by_ref_kind(oversight_id, "oversight")
    if not entry:
        raise HTTPException(404, t("oversight.page.notFound"))
    decision = _decision(oversight_id)
    return {"oversight_id": oversight_id, "status": decision["action"] if decision else "pending",
            "decided_at": datetime.fromtimestamp(decision["time"], tz=timezone.utc).isoformat() if decision else None,
            "agent_id": entry.get("agent_id"), "task_id": entry.get("task_id")}
