"""
Prompty A i B aktualizacji przepisów (krok 1h, część 3; plan — „Projekt promptów”). Oba zwracają JSON według stałego
schematu, oba mają zakaz twierdzeń bez cytatu i oba są wyłącznie PROPOZYCJĄ, którą zatwierdza człowiek.

  Prompt A — różnica katalogu (platforma, raz na wydanie, recenzuje kancelaria): poprzednie wydanie katalogu + tekst aktu
            podzielony na artykuły → lista pozycji (requirement_key, change_kind, article_ref, quote, addressee, applies_when,
            effective_from/to, confidence, note). Kontrola automatyczna: cytat musi wystąpić w tekście (dopasowanie znakowe
            po normalizacji białych znaków i cudzysłowów), artykuł musi istnieć w tekście, schemat JSON. Pozycja bez
            zweryfikowanego cytatu jest odrzucana i liczona w statystykach.
  Prompt B — przemapowanie systemu (organizacja, zadanie tła po wdrożeniu wydania, recenzuje Compliance): zatwierdzone
            wydanie + różnica + paszport systemu (bez treści dowodów) + wynik części deterministycznej → per wymaganie:
            applies + reason, declaration_action, risk_review_suggested, actions, confidence. Model nie może przeczyć części
            deterministycznej (reguła „dotyczy” → model może tylko dopisać wątpliwość), nie zmienia poziomu ryzyka, brak
            danych paszportu = unknown, nie zgadywanie.

Model: ten sam klient co klasyfikator (services.llm_client, klucz platformy; organizacja z własnym providerem anthropic
używa swojego). Tryb zastępczy LLM_FAKE=1 (testy izolacji, CI): odpowiedź jest czytana z wejścia promptu — blok
między znacznikami FAKE_LLM_RESPONSE: … END_FAKE_LLM_RESPONSE (w treści dokumentu dla A, w opisie systemu dla B);
bez znacznika model zastępczy zwraca pustą listę. Dzięki temu testy sterują odpowiedzią, a walidacja cytatów i reguł
działa na prawdziwym kodzie.
"""
from __future__ import annotations

import io
import json
import logging
import re
from datetime import date
from typing import Any, Optional

from config import settings
from repositories import compliance_repository as compliance_repo
from services import catalog, regulatory, settings_service
from services.llm_client import anthropic_client

logger = logging.getLogger(__name__)

FAKE_MODEL = "fake-llm"
MAX_CHUNKS = 60
MAX_CHUNK_CHARS = 12000
CONFIDENCES = ("high", "medium", "low")
DECLARATION_ACTIONS = ("keep", "revalidate", "new_gap", "closed")
OWNER_ROLES = ("it", "business", "compliance")

PROMPT_A_SYSTEM = """Jesteś prawnikiem specjalizującym się w prawie UE o sztucznej inteligencji. Dostajesz POPRZEDNIE WYDANIE katalogu
wymagań GOVai (pozycje z kluczem, treścią, regułami zastosowania i datami) oraz FRAGMENT nowego aktu prawnego podzielony na artykuły.
Twoje zadanie: wskazać WYŁĄCZNIE różnice, jakie ten fragment wprowadza względem poprzedniego wydania.

Zasady (stosuj dosłownie):
1. Każda pozycja ma pole "quote" — DOSŁOWNY fragment podanego tekstu aktu (co najmniej jedno pełne zdanie lub jednostka redakcyjna). Brak cytatu = brak pozycji. Nie parafrazuj cytatu.
2. Każda pozycja ma "article_ref" — artykuł (i ustęp) występujący w podanym tekście, np. "Art. 6 ust. 2".
3. Zgłaszaj tylko różnice: "changed" (treść obowiązku zmieniona), "relaxed" (złagodzony), "withdrawn" (uchylony), "date_shift" (zmiana terminu stosowania), "new" (obowiązek bez odpowiednika w poprzednim wydaniu), "editorial" (zmiana wyłącznie redakcyjna, bez skutku dla deklaracji). Pozycji "unchanged" NIE wypisuj.
4. Dla pozycji zmienianych podaj "requirement_key" z poprzedniego wydania; dla nowych "requirement_key" = null.
5. "addressee": "provider" (dostawca), "deployer" (podmiot stosujący) albo "both" — zawsze wskazany, bo podmiot stosujący nie odpowiada za obowiązki dostawcy.
6. "applies_when": obiekt z opcjonalnymi listami "risk_levels" (unacceptable|high|limited|minimal), "high_risk_basis" (annex_i|annex_iii), "ai_act_role" (provider|deployer|both). Pusty obiekt = dotyczy wszystkich w danym poziomie ryzyka.
7. "effective_from" / "effective_to": daty ISO (RRRR-MM-DD) tylko wtedy, gdy tekst je podaje; inaczej null.
8. "confidence": "high" (tekst jednoznaczny), "medium" (wymaga potwierdzenia), "low" (przypadek graniczny). Niepewność zgłaszaj jawnie w "note" zamiast zgadywać.
9. Dla pozycji "new" podaj "requirement_title" (do 150 znaków) i "requirement_text" (2–4 zdania, czym jest obowiązek) oraz "risk_level"; dla pozostałych te pola mogą być null.
10. Nie wymyślaj artykułów ani dat, których nie ma w tekście. Jeśli fragment nie wprowadza różnic — zwróć pustą listę.

Odpowiedz TYLKO tablicą JSON (bez markdown, bez komentarzy):
[{"requirement_key": "eu.art_9"|null, "change_kind": "changed|relaxed|withdrawn|date_shift|new|editorial", "article_ref": "Art. …",
  "quote": "…", "addressee": "provider|deployer|both", "applies_when": {}, "effective_from": null, "effective_to": null,
  "confidence": "high|medium|low", "note": null, "requirement_title": null, "requirement_text": null, "risk_level": null}]"""

PROMPT_B_SYSTEM = """Jesteś specjalistą ds. zgodności z AI Act w organizacji. Dostajesz ZATWIERDZONE WYDANIE katalogu wymagań (różnicę
względem poprzedniego), PASZPORT jednego systemu AI (cel, rola AI Act, podstawa wysokiego ryzyka, dane, autonomia, użytkownicy,
jurysdykcje, data wprowadzenia, bieżące deklaracje i metadane dowodów) oraz WYNIK CZĘŚCI DETERMINISTYCZNEJ (które pozycje wydania
pasują do systemu według reguł zastosowania).

Zasady (stosuj dosłownie):
1. Dla każdej pozycji wydania zwróć "applies" (true/false) z "reason" zawierającym CYTAT z paszportu (dosłowny fragment podanych pól). Brak danych w paszporcie = "applies": "unknown" i pytanie do właściciela w "reason" — nie zgaduj.
2. Nie przecz części deterministycznej: jeśli reguła mówi "dotyczy", możesz tylko dopisać wątpliwość w "reason" (pole "applies" zostaje true).
3. "declaration_action": "keep" (deklaracja aktualna), "revalidate" (deklaracja odnosiła się do starej treści), "new_gap" (brak deklaracji, obowiązek dotyczy), "closed" (obowiązek wycofany/złagodzony — luka znika).
4. "risk_review_suggested": true tylko gdy wydanie zmienia zakres klasyfikacji w sposób dotyczący tego systemu; podaj "risk_review_reason". NIGDY nie proponuj nowego poziomu ryzyka — tylko przegląd.
5. "actions": lista działań dla roli, która je wykona: {"owner_role": "it|business|compliance", "title": "…", "due_date": data ISO = effective_from pozycji albo null}. Formułuj konkretnie, dla tego systemu.
6. Nie oceniaj treści dowodów — tylko czy istnieją i do której wersji wymagania się odnoszą.
7. "confidence": "high|medium|low".

Odpowiedz TYLKO tablicą JSON (bez markdown):
[{"requirement_key": "…", "applies": true|false|"unknown", "reason": "…", "declaration_action": "keep|revalidate|new_gap|closed",
  "risk_review_suggested": false, "risk_review_reason": null, "actions": [{"owner_role": "it|business|compliance", "title": "…", "due_date": null}],
  "confidence": "high|medium|low"}]"""


# ── Klient modelu (prawdziwy albo zastępczy) ─────────────────────────────────────────────────────────────────

def fake_enabled() -> bool:
    return bool(settings.llm_fake)


def model_name() -> str:
    if fake_enabled():
        return FAKE_MODEL
    return settings_service.get_str("models.classifier_model", settings.classifier_model)


_FAKE_RE = re.compile(r"FAKE_LLM_RESPONSE:\s*(.*?)\s*END_FAKE_LLM_RESPONSE", re.DOTALL)


def _fake_response(user_prompt: str) -> str:
    m = _FAKE_RE.search(user_prompt)
    return m.group(1) if m else "[]"


async def complete(system_prompt: str, user_prompt: str, max_tokens: int = 6000) -> str:
    if fake_enabled():
        return _fake_response(user_prompt)
    client = await anthropic_client()
    response = await client.messages.create(model=model_name(), max_tokens=max_tokens, system=system_prompt,
                                            messages=[{"role": "user", "content": user_prompt}])
    return response.content[0].text.strip()


def parse_json_array(raw: str) -> list[dict[str, Any]]:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        if re.fullmatch(r"\s*(\[\s*\])?\s*", text):
            return []
        raise ValueError("Brak tablicy JSON w odpowiedzi modelu")
    data = json.loads(m.group())
    if not isinstance(data, list):
        raise ValueError("Odpowiedź modelu nie jest tablicą")
    return [d for d in data if isinstance(d, dict)]


# ── Tekst dokumentu i podział na artykuły ───────────────────────────────────────────────────────────────────

_TAG_RE = re.compile(r"<[^>]+>")
_ARTICLE_RE = re.compile(r"^\s*(?:Artyku[łl]|Art\.?|Article)\s+(\d+[a-z]?)\b", re.IGNORECASE | re.MULTILINE)


def document_text(mime_type: str, data: bytes) -> str:
    mime = (mime_type or "").split(";")[0].strip().lower()
    if mime == "application/pdf":
        from pypdf import PdfReader   # import leniwy: tylko przy PDF
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    text = data.decode("utf-8", errors="replace")
    if mime in ("text/html", "application/xhtml+xml"):
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = _TAG_RE.sub(" ", text)
    return text


def split_articles(text: str) -> list[dict[str, str]]:
    """Fragmenty po artykułach (Artykuł 5 / Art. 5 / Article 5); długie artykuły dzielone, brak nagłówków = podział po długości."""
    text = text.replace("\r\n", "\n")
    starts = [(m.start(), m.group(1)) for m in _ARTICLE_RE.finditer(text)]
    chunks: list[dict[str, str]] = []
    if not starts:
        for i in range(0, len(text), MAX_CHUNK_CHARS):
            chunks.append({"article_ref": "", "text": text[i:i + MAX_CHUNK_CHARS]})
        return chunks[:MAX_CHUNKS]
    if starts[0][0] > 0:
        chunks.append({"article_ref": "", "text": text[:starts[0][0]]})
    for idx, (pos, num) in enumerate(starts):
        end = starts[idx + 1][0] if idx + 1 < len(starts) else len(text)
        body = text[pos:end]
        for i in range(0, len(body), MAX_CHUNK_CHARS):
            chunks.append({"article_ref": f"Art. {num}", "text": body[i:i + MAX_CHUNK_CHARS]})
    return [c for c in chunks if c["text"].strip()][:MAX_CHUNKS]


# ── Walidacja pozycji Promptu A ──────────────────────────────────────────────────────────────────────────────

_QUOTES = str.maketrans({"„": '"', "”": '"', "“": '"', "«": '"', "»": '"', "’": "'", "‘": "'", " ": " ", "‑": "-", "–": "-", "—": "-"})


def normalize(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").translate(_QUOTES)).strip().lower()


def quote_in_text(quote: str, text: str) -> bool:
    q = normalize(quote)
    return len(q) >= 12 and q in normalize(text)


def article_in_text(article_ref: str, text: str) -> bool:
    m = re.search(r"(\d+[a-z]?)", article_ref or "")
    if not m:
        return False
    num = re.escape(m.group(1))
    return re.search(rf"(?:artyku[łl]|art\.?|article)\s*{num}\b", text, re.IGNORECASE) is not None


def _date_or_none(v: Any) -> Optional[date]:
    if not v or not isinstance(v, str):
        return None
    try:
        return date.fromisoformat(v[:10])
    except ValueError:
        return None


def validate_extraction_item(raw: dict[str, Any], chunk_text: str, base_keys: set[str]) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Pozycja gotowa do zapisu albo (None, powód odrzucenia): no_quote | schema."""
    quote = raw.get("quote")
    article = raw.get("article_ref")
    ck = raw.get("change_kind")
    if not isinstance(quote, str) or not isinstance(article, str) or ck not in catalog.CHANGE_KINDS or ck == "unchanged":
        return None, "schema"
    if not quote_in_text(quote, chunk_text) or not article_in_text(article, chunk_text):
        return None, "no_quote"
    key = raw.get("requirement_key")
    key = key.strip() if isinstance(key, str) and key.strip() else None
    if key is not None and not catalog.valid_key(key):
        return None, "schema"
    if ck != "new" and key is not None and base_keys and key not in base_keys:
        return None, "schema"              # zmiana „istniejącego” wymagania, którego nie ma w poprzednim wydaniu
    addressee = raw.get("addressee") if raw.get("addressee") in catalog.ADDRESSEES else "both"
    rule = raw.get("applies_when") if isinstance(raw.get("applies_when"), dict) else {}
    risk = raw.get("risk_level") if raw.get("risk_level") in catalog.RISK_LEVELS else None
    conf = raw.get("confidence") if raw.get("confidence") in CONFIDENCES else "medium"
    return {
        "requirement_key": key, "change_kind": ck, "article_ref": article.strip()[:50], "quote": quote.strip(), "quote_verified": True,
        "requirement_title": (raw.get("requirement_title") or None) and str(raw["requirement_title"])[:200],
        "requirement_text": (raw.get("requirement_text") or None) and str(raw["requirement_text"]),
        "risk_level": risk, "addressee": addressee, "applies_when": rule, "effective_from": _date_or_none(raw.get("effective_from")),
        "effective_to": _date_or_none(raw.get("effective_to")), "confidence": conf,
        "note": (raw.get("note") or None) and str(raw["note"])[:1000],
    }, None


def _base_catalog_text(base_items: list[Any]) -> str:
    lines = []
    for i in base_items:
        rule = i["applies_when"] if isinstance(i["applies_when"], dict) else {}
        lines.append(f"- {i['requirement_key']} | {i['article_ref']} | {i['requirement_title']} | ryzyko: {i['risk_level']} | "
                     f"adresat: {i['addressee']} | reguły: {json.dumps(rule, ensure_ascii=False)} | od: {i['effective_from'] or '-'} | "
                     f"treść: {(i['requirement_text'] or '')[:400]}")
    return "\n".join(lines) or "(poprzednie wydanie bez pozycji)"


async def extract_diff(document_mime: str, document_data: bytes, base_items: list[Any], release: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Prompt A dla całego dokumentu: lista pozycji zweryfikowanych + statystyki. Nie zapisuje — to robi router."""
    text = document_text(document_mime, document_data)
    # tryb zastępczy: blok odpowiedzi nie jest częścią aktu — nie może posłużyć do weryfikacji cytatów
    fake_block = _FAKE_RE.search(text) if fake_enabled() else None
    if fake_block:
        text = text[:fake_block.start()] + text[fake_block.end():]
    chunks = split_articles(text)
    base_text = _base_catalog_text(base_items)
    base_keys = {i["requirement_key"] for i in base_items if i["requirement_key"]}
    stats = {"chunks": len(chunks), "proposed": 0, "rejected_no_quote": 0, "rejected_schema": 0, "model_errors": 0, "accepted": 0,
             "edited": 0, "rejected": 0}
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for chunk in chunks:
        user = (f"WYDANIE DOCELOWE: {release['jurisdiction']}/{release['version']} — {release['title']}\n\n"
                f"POPRZEDNIE WYDANIE KATALOGU:\n{base_text}\n\n"
                f"FRAGMENT AKTU ({chunk['article_ref'] or 'bez nagłówka artykułu'}):\n{chunk['text']}"
                + (f"\n\n{fake_block.group(0)}" if fake_block else ""))
        try:
            raw_items = parse_json_array(await complete(PROMPT_A_SYSTEM, user))
        except Exception as exc:                       # jeden fragment nie zatrzymuje reszty
            stats["model_errors"] += 1
            logger.warning("Prompt A: błąd dla fragmentu %s: %s", chunk["article_ref"], exc)
            continue
        for raw in raw_items:
            stats["proposed"] += 1
            item, reason = validate_extraction_item(raw, chunk["text"], base_keys)
            if item is None:
                stats[f"rejected_{reason}"] += 1
                continue
            dedupe = (item["requirement_key"] or item["article_ref"].lower(), item["change_kind"])
            if dedupe in seen:
                continue
            seen.add(dedupe)
            items.append(item)
    return items, stats


# ── Prompt B: przemapowanie systemu ──────────────────────────────────────────────────────────────────────────

def _passport_text(system: Any, obligations: dict[str, Any], evidence: list[Any], release_items: list[Any]) -> str:
    def v(x):
        return "unknown" if x is None or x == "" or x == [] else x
    decl = []
    for rid, o in obligations.items():
        decl.append(f"  - wymaganie {rid}: deklaracja {o['declared_status']} / walidacja {o['validation_status']}"
                    + (" / do ponownej walidacji" if o["needs_revalidation"] else ""))
    ev = [f"  - {e['title']} ({e['kind']}, przegląd: {e['review_status']}, ważny do: {e['valid_until'] or '-'})" for e in evidence]
    return "\n".join([
        f"Nazwa: {system['name']}", f"Opis / cel: {v(system['description'])}", f"Proces biznesowy: {v(system['business_process'])}",
        f"Etap cyklu życia: {v(system['lifecycle_stage'])}", f"Poziom ryzyka (klasyfikacja): {v(system['risk_level'])}",
        f"Kategoria zał. III: {v(system['annex_iii_cat'])}", f"Rola AI Act: {v(system['ai_act_role'])}",
        f"Podstawa wysokiego ryzyka: {v(system['high_risk_basis'])}", f"Interakcja z osobami: {v(system['interacts_with_persons'])}",
        f"Generuje treści: {v(system['generates_content'])}", f"Autonomia: {v(system['autonomy'])}",
        f"Data wprowadzenia do obrotu / użytku: {v(system['placed_on_market_at'])}",
        f"Jurysdykcje: {', '.join(regulatory._effective_jurisdictions(system))}",
        "Bieżące deklaracje:", *(decl or ["  (brak)"]), "Dowody (tylko metadane):", *(ev or ["  (brak)"]),
    ])


def _release_items_text(items: list[Any]) -> str:
    return "\n".join(
        f"- {i['requirement_key']} | {i['article_ref']} | {i['requirement_title']} | zmiana: {i['change_kind']} | adresat: {i['addressee']} | "
        f"od: {i['effective_from'] or '-'} | informacyjna: {bool(i['informative'])}" for i in items) or "(brak pozycji)"


def enforce_rules(raw_items: list[dict[str, Any]], release_items: list[Any], deterministic: set[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scalenie odpowiedzi modelu z częścią deterministyczną: reguła „dotyczy” jest nienaruszalna, brak pozycji = unknown."""
    by_key = {str(r.get("requirement_key") or ""): r for r in raw_items}
    out: list[dict[str, Any]] = []
    stats = {"items": 0, "high": 0, "medium": 0, "low": 0, "overridden": 0, "unknown": 0, "risk_review": 0, "actions": 0}
    for item in release_items:
        key = item["requirement_key"]
        det = key in deterministic
        r = by_key.get(key)
        applies: Any = r.get("applies") if r else "unknown"
        if applies not in (True, False, "unknown"):
            applies = "unknown"
        overridden = False
        if det and applies is not True:
            overridden, applies = True, True
        conf = r.get("confidence") if r and r.get("confidence") in CONFIDENCES else "low"
        action = r.get("declaration_action") if r and r.get("declaration_action") in DECLARATION_ACTIONS else None
        if action is None:
            action = {"new": "new_gap", "changed": "revalidate", "relaxed": "closed", "withdrawn": "closed"}.get(item["change_kind"] or "", "keep") if det else "keep"
        actions = []
        for a in (r.get("actions") or []) if r else []:
            if isinstance(a, dict) and isinstance(a.get("title"), str) and a["title"].strip():
                role = a.get("owner_role") if a.get("owner_role") in OWNER_ROLES else "compliance"
                due = _date_or_none(a.get("due_date")) or item["effective_from"]
                actions.append({"owner_role": role, "title": a["title"].strip()[:300], "due_date": due.isoformat() if due else None, "accepted": None})
        entry = {
            "requirement_key": key, "article_ref": item["article_ref"], "title": item["requirement_title"], "change_kind": item["change_kind"],
            "deterministic": det, "applies": applies, "overridden": overridden,
            "reason": (str(r.get("reason"))[:1500] if r and r.get("reason") else None),
            "declaration_action": action, "risk_review_suggested": bool(r and r.get("risk_review_suggested")),
            "risk_review_reason": (str(r.get("risk_review_reason"))[:800] if r and r.get("risk_review_reason") else None),
            "actions": actions, "confidence": conf, "decision": None,
        }
        if overridden:
            entry["reason"] = ((entry["reason"] or "") + " [model uznał, że nie dotyczy — nadpisane regułą zastosowania]").strip()
        stats["items"] += 1
        stats[conf] += 1
        stats["overridden"] += int(overridden)
        stats["unknown"] += int(applies == "unknown")
        stats["risk_review"] += int(entry["risk_review_suggested"])
        stats["actions"] += len(actions)
        out.append(entry)
    return out, stats


async def remap_system(release: Any, release_items: list[Any], system: Any, obligations: dict[str, Any], evidence: list[Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    org = await compliance_repo.org_legal_profile()      # profil prawny organizacji (055)
    deterministic = {i["requirement_key"] for i in release_items if regulatory.item_applies(i, system, org)}
    user = (f"WYDANIE: {release['jurisdiction']}/{release['version']} — {release['title']}\nPOZYCJE WYDANIA (różnica):\n"
            f"{_release_items_text(release_items)}\n\nCZĘŚĆ DETERMINISTYCZNA (pozycje, które według reguł DOTYCZĄ systemu): "
            f"{', '.join(sorted(deterministic)) or '(żadna)'}\n\nPASZPORT SYSTEMU:\n{_passport_text(system, obligations, evidence, release_items)}")
    raw_items = parse_json_array(await complete(PROMPT_B_SYSTEM, user))
    return enforce_rules(raw_items, release_items, deterministic)


# ── Kolejka przemapowań po wdrożeniu wydania ────────────────────────────────────────────────────────────────

async def run_remaps() -> int:
    """Jeden przebieg kolejki Promptu B: dla wdrożeń z remap_status = pending, w organizacjach z włączonym catalog.llm_remap,
    najwyżej catalog.llm_max_systems systemów na organizację i przebieg. Zwraca liczbę zapisanych propozycji."""
    from database import platform_db, tenant_db
    from repositories import assessment_repository as assess_repo
    from repositories import regulatory_llm_repository as llm_repo
    from repositories import regulatory_repository as repo

    async with platform_db():
        queue = [dict(r) for r in await llm_repo.pending_remaps()]
        items_by_release: dict[str, list[Any]] = {}
        for q in queue:
            rid = str(q["release_id"])
            if rid not in items_by_release:
                items_by_release[rid] = await repo.release_items(rid)
    done = 0
    for q in queue:
        tid, rid = str(q["tenant_id"]), str(q["release_id"])
        release = {"id": rid, "jurisdiction": q["jurisdiction"], "version": q["version"], "title": q["title"], "effective_from": q["effective_from"]}
        try:
            async with tenant_db(tid):
                if not await llm_repo.tenant_bool_setting("catalog.llm_remap", False):
                    await llm_repo.set_remap_status(rid, "skipped")
                    continue
                limit = await llm_repo.tenant_int_setting("catalog.llm_max_systems", 20)
                systems = await llm_repo.systems_with_deltas(rid, limit)
                for s in systems:
                    obligations = {str(o["requirement_id"]): o for o in await assess_repo.obligations_for_system(str(s["id"]))}
                    evidence = await llm_repo.evidence_meta(str(s["id"]))
                    try:
                        items, stats = await remap_system(release, items_by_release[rid], s, obligations, evidence)
                        await llm_repo.upsert_suggestion(str(s["id"]), rid, model_name(), items, stats, None)
                        done += 1
                    except Exception as exc:                 # jeden system nie zatrzymuje pozostałych; ponowienie w kolejnym przebiegu
                        logger.warning("Prompt B: system %s w organizacji %s: %s", s["name"], q["slug"], exc)
                        await llm_repo.upsert_suggestion(str(s["id"]), rid, model_name(), [], {"items": 0}, f"{type(exc).__name__}: {exc}"[:500])
                remaining = await llm_repo.count_systems_without_suggestion(rid)
                await llm_repo.set_remap_status(rid, "pending" if remaining else "done")
        except Exception as exc:
            logger.exception("Kolejka przemapowań: organizacja %s, wydanie %s", q["slug"], rid)
            try:
                async with tenant_db(tid):
                    await llm_repo.set_remap_status(rid, "failed", f"{type(exc).__name__}: {exc}"[:1000])
            except Exception:
                logger.exception("Nie udało się zapisać błędu przemapowania dla %s", q["slug"])
    return done
