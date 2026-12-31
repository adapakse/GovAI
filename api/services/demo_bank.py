"""
Dane demonstracyjne banku „Meridian” (krok 1g; scenariusz Ricardo przyjęty 21.12): pięć systemów AI o różnym
poziomie ryzyka i etapie cyklu życia, użytkownicy w rolach bankowych, deklaracje obowiązków, dowody, działania
naprawcze, ryzyka i wniosek o pilota w toku — tyle, żeby pulpity ról miały co pokazać.

Posiew tylko w organizacji demonstracyjnej (tenants.is_demo) o profilu bank; wywołanie super-admina w kontekście
tej organizacji (tenant_db). Hasła użytkowników demo są generowane przy posiewie i zwracane raz w odpowiedzi.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import date, timedelta

from database import get_pool
from repositories import ai_systems_repository as systems_repo
from repositories import demo_bank_repository as repo
from repositories import governance_repository as gov_repo
from repositories import value_repository as value_repo
from services import lifecycle as lc
from services.auth_service import hash_password

DOMAIN = repo.USER_DOMAIN

# (login, imię i nazwisko, rola bankowa, legacy enum dla triggera 031, dział)
USERS = [
    ("anna.kowalczyk", "Anna Kowalczyk", "business_owner", "associate", "Bankowość detaliczna"),
    ("marek.zawadzki", "Marek Zawadzki", "cto", "it_admin", "IT"),
    ("ewa.lis", "Ewa Lis", "compliance", "compliance_officer", "Compliance"),
    ("jan.wrobel", "Jan Wróbel", "cro", "associate", "Ryzyko"),
    ("piotr.nowicki", "Piotr Nowicki", "ceo", "associate", "Zarząd"),
    ("komitet.ryzyka", "Komitet Ryzyka", "risk_committee", "associate", "Zarząd"),
    ("rada.nadzorcza", "Rada Nadzorcza", "board", "reviewer", "Rada"),
    ("audyt.wewnetrzny", "Audyt Wewnętrzny", "internal_audit", "reviewer", "Audyt"),
    ("tomasz.kaminski", "Tomasz Kamiński", "finance", "associate", "Finanse"),
]

# Pięć systemów Meridian Bank (Ricardo). stage: etap cyklu życia po posiewie.
SYSTEMS = [
    dict(key="credit", name="Ocena zdolności kredytowej", agent="Credit Scoring Assistant", team="Ryzyko kredytowe",
         risk="high", annex="creditworthiness_assessment", oversight=True, stage="production", budget=400,
         description="Model wspiera analityka w ocenie wniosków kredytowych osób fizycznych; decyzję podejmuje człowiek.",
         process="Udzielanie kredytów konsumenckich", role="deployer", basis="annex_iii", persons=True, content=False, autonomy="recommend"),
    dict(key="assistant", name="Asystent obsługi klienta", agent="Customer Service Assistant", team="Obsługa klienta",
         risk="limited", annex=None, oversight=False, stage="production", budget=250,
         description="Chatbot odpowiada na pytania o produkty i status spraw; przekazuje do konsultanta przy reklamacjach.",
         process="Obsługa klienta w kanałach zdalnych", role="deployer", basis="none", persons=True, content=True, autonomy="assist"),
    dict(key="copilot", name="Copilot pracowniczy", agent="Employee Copilot", team="IT",
         risk="minimal", annex=None, oversight=False, stage="pilot", budget=600,
         description="Asystent do pracy z dokumentami wewnętrznymi i pocztą; pilotaż w dwóch departamentach.",
         process="Praca biurowa pracowników", role="deployer", basis="none", persons=False, content=True, autonomy="assist"),
    dict(key="fraud", name="Wykrywanie nadużyć", agent="Fraud Detection Engine", team="Bezpieczeństwo",
         risk="high", annex=None, oversight=True, stage="assessment", budget=0,
         description="Model wskazuje transakcje podejrzane do weryfikacji przez zespół antyfraudowy.",
         process="Monitoring transakcji", role="deployer", basis="none", persons=True, content=False, autonomy="recommend"),
    dict(key="backoffice", name="Autonomiczny agent back-office", agent="Back-office Agent", team="Operacje",
         risk="limited", annex=None, oversight=False, stage="proposed", budget=0,
         description="Agent wykonuje czynności w systemach operacyjnych (księgowania, uzgodnienia) na podstawie poleceń.",
         process="Operacje zaplecza", role="deployer", basis="none", persons=False, content=False, autonomy="act"),
]

RISKS = [
    ("credit", "Dyskryminacja pośrednia w ocenie kredytowej", "ethical", 3, 5, "mitigate", "open",
     "Cechy skorelowane z pochodzeniem (kod pocztowy) mogą wpływać na wynik."),
    ("credit", "Dryf modelu po zmianie warunków makro", "model", 4, 4, "mitigate", "mitigating",
     "Rozkład wniosków w 2026 odbiega od danych treningowych."),
    ("assistant", "Halucynacje w odpowiedziach o produktach", "operational", 3, 3, "mitigate", "mitigating",
     "Błędne informacje o opłatach prowadzą do reklamacji."),
    ("fraud", "Fałszywe alarmy blokujące klientów", "operational", 4, 3, "mitigate", "open",
     "Zbyt czuły próg generuje blokady kart bez podstaw."),
    ("backoffice", "Nieautoryzowane działania agenta w systemach", "security", 2, 5, "avoid", "open",
     "Agent z szerokimi uprawnieniami może wykonać nieodwracalne księgowania."),
    ("copilot", "Wyciek danych wewnętrznych do modelu", "data", 2, 4, "accept", "accepted",
     "Dokumenty poufne w promptach; maskowanie PII włączone, ryzyko rezydualne zaakceptowane."),
]


def _password() -> str:
    return "Demo-" + secrets.token_urlsafe(9)


async def seed(tenant_id: str, created_by: str) -> dict:
    """Posiew w kontekście organizacji. Zwraca utworzone konta z hasłami (do pokazania raz)."""
    today = date.today()
    users: dict[str, str] = {}
    accounts = []
    for login, name, bank_role, legacy, dept in USERS:
        pw = _password()
        uid = await repo.insert_user(f"{login}@{DOMAIN}", name, legacy, hash_password(pw), dept)
        await repo.assign_role(uid, bank_role)
        users[bank_role] = uid
        accounts.append({"email": f"{login}@{DOMAIN}", "full_name": name, "role": bank_role, "password": pw})
    owner, cto, compliance, cro, ceo = users["business_owner"], users["cto"], users["compliance"], users["cro"], users["ceo"]

    systems: dict[str, str] = {}
    for s in SYSTEMS:
        aid = await repo.insert_agent({
            "name": s["agent"], "description": s["description"], "owner_name": "Anna Kowalczyk",
            "owner_email": f"anna.kowalczyk@{DOMAIN}", "team": s["team"], "risk_level": s["risk"],
            "annex_iii_cat": s["annex"], "requires_oversight": s["oversight"], "monthly_budget_eur": s["budget"],
            "intended_purpose": s["process"], "next_review_date": today + timedelta(days=90 if s["key"] != "credit" else -12),
            "compliance_decl": {},
        })
        sid = await repo.system_of_agent(aid)
        await systems_repo.update_system(sid, {
            "name": s["name"], "description": s["description"], "business_process": s["process"],
            "owner_user_id": owner, "ai_act_role": s["role"], "high_risk_basis": s["basis"],
            "interacts_with_persons": s["persons"], "generates_content": s["content"], "autonomy": s["autonomy"],
        }, bump_version=True)
        await systems_repo.set_stage(sid, s["stage"], "demo_bank")
        systems[s["key"]] = sid

    # Obowiązki: ocena kredytowa (wysokie ryzyko) częściowo zadeklarowana i zwalidowana; asystent w komplecie
    credit_reqs = await repo.requirements_for("high")
    for i, r in enumerate(credit_reqs):
        key = r["decl_key"] or ""
        if key in ("art14_human_oversight", "art26_2_human_oversight", "art9_risk_management"):
            await repo.insert_obligation(systems["credit"], str(r["id"]), "yes", "Procedura nadzoru analityka kredytowego v3",
                                         owner, ("validated", compliance, "Zgodne z procedurą KRED-07"))
        elif key in ("art27_fria", "art10_data_governance"):
            await repo.insert_obligation(systems["credit"], str(r["id"]), "partial", "FRIA w przygotowaniu — termin Q1 2027", owner)
        elif key in ("art11_technical_docs", "art13_transparency"):
            await repo.insert_obligation(systems["credit"], str(r["id"]), "yes", "Dokumentacja dostawcy modelu + karta systemu", owner)
        elif i % 3 == 0:
            await repo.insert_obligation(systems["credit"], str(r["id"]), "no", None, owner)
    for r in await repo.requirements_for("limited"):
        await repo.insert_obligation(systems["assistant"], str(r["id"]), "yes", "Komunikat o rozmowie z AI w każdym kanale",
                                     owner, ("validated", compliance, None))

    # Dowody
    def doc(text: str) -> bytes:
        return text.encode("utf-8")
    art_ids = {r["decl_key"]: str(r["id"]) for r in credit_reqs if r["decl_key"]}
    e1 = doc("Procedura nadzoru człowieka nad modelem oceny kredytowej (KRED-07), wersja 3.\nZakres: decyzje odmowne wymagają potwierdzenia analityka.\n")
    await repo.insert_evidence(systems["credit"], title="Procedura KRED-07 — nadzór człowieka", kind="policy",
                               description="Procedura wewnętrzna, zatwierdzona przez Komitet Ryzyka 2026-09.",
                               file_name="KRED-07_nadzor_czlowieka_v3.txt", mime="text/plain", content=e1,
                               sha256=hashlib.sha256(e1).hexdigest(), valid_until=today + timedelta(days=200), uploaded_by=owner,
                               review=("accepted", compliance), requirement_ids=[x for k, x in art_ids.items() if k in ("art14_human_oversight", "art26_2_human_oversight")])
    e2 = doc("Raport walidacji modelu scoringowego Q3 2026: AUC 0,81, stabilność populacji PSI 0,07, test sprawiedliwości wg płci i wieku w normie.\n")
    await repo.insert_evidence(systems["credit"], title="Raport walidacji modelu Q3 2026", kind="test_result",
                               description="Zespół walidacji modeli; kolejny przegląd Q1 2027.",
                               file_name="walidacja_scoring_Q3_2026.txt", mime="text/plain", content=e2,
                               sha256=hashlib.sha256(e2).hexdigest(), valid_until=today + timedelta(days=25), uploaded_by=cro,
                               review=("pending", None), requirement_ids=[x for k, x in art_ids.items() if k in ("art9_risk_management", "art15_accuracy")])
    e3 = doc("Karta systemu AI: Asystent obsługi klienta — komunikaty o AI, zakres tematów, eskalacja do konsultanta.\n")
    await repo.insert_evidence(systems["assistant"], title="Karta systemu — asystent klienta", kind="document",
                               description="Opis przejrzystości wobec klientów (art. 50).", file_name="karta_asystent_klienta.txt",
                               mime="text/plain", content=e3, sha256=hashlib.sha256(e3).hexdigest(), valid_until=None,
                               uploaded_by=owner, review=("accepted", compliance), requirement_ids=[])

    # Ryzyka i działania
    risk_ids: dict[str, str] = {}
    for key, title, cat, l, i, treat, status, desc in RISKS:
        rid = await repo.insert_risk(systems[key], {
            "title": title, "description": desc, "category": cat, "likelihood": l, "impact": i, "treatment": treat,
            "status": status, "owner_user_id": cro, "review_date": today + timedelta(days=60),
            "accepted_by": ceo if status == "accepted" else None,
            "acceptance_note": "Ryzyko rezydualne akceptowalne przy włączonym maskowaniu PII" if status == "accepted" else None,
        }, cro)
        risk_ids[title] = rid
    await repo.insert_action(systems["credit"], {"title": "Przeprowadzić ocenę wpływu na prawa podstawowe (FRIA)", "severity": "critical",
                                                 "source": "gap", "requirement_id": art_ids.get("art27_fria"), "owner_user_id": compliance,
                                                 "due_date": today - timedelta(days=9), "status": "in_progress"}, compliance)
    await repo.insert_action(systems["credit"], {"title": "Usunąć kod pocztowy z cech modelu i powtórzyć test sprawiedliwości", "severity": "major",
                                                 "source": "risk", "risk_id": risk_ids["Dyskryminacja pośrednia w ocenie kredytowej"],
                                                 "owner_user_id": cro, "due_date": today + timedelta(days=45)}, cro)
    await repo.insert_action(systems["assistant"], {"title": "Dodać źródła odpowiedzi (RAG) dla cennika", "severity": "major", "source": "risk",
                                                    "risk_id": risk_ids["Halucynacje w odpowiedziach o produktach"], "owner_user_id": cto,
                                                    "due_date": today - timedelta(days=30), "status": "done",
                                                    "closure_note": "Wdrożone 2026-11; reklamacje -40%", "closed_by": cto}, cto)
    await repo.insert_action(systems["fraud"], {"title": "Kalibracja progu alertów na danych z Q4", "severity": "major", "source": "risk",
                                                "risk_id": risk_ids["Fałszywe alarmy blokujące klientów"], "owner_user_id": cto,
                                                "due_date": today + timedelta(days=20)}, cto)

    # Incydenty (etap 2a): jeden zamknięty z dowodem, jeden w toku z zawieszonym agentem; otwarte naruszenie KRI
    closed_evidence = doc("Raport po incydencie INC: przyczyna — brak maskowania numerów kart w promptach; wdrożono profil PII strict.\n")
    ev_inc = await repo.insert_evidence(systems["assistant"], title="Raport po incydencie — numery kart w promptach", kind="test_result",
                                        description="Analiza przyczyn i potwierdzenie wdrożenia maskowania.", file_name="raport_incydent_PII.txt",
                                        mime="text/plain", content=closed_evidence, sha256=hashlib.sha256(closed_evidence).hexdigest(),
                                        valid_until=None, uploaded_by=cto, review=("accepted", compliance), requirement_ids=[])
    cto_name, cro_name = "Marek Zieliński", "Katarzyna Nowak"
    await repo.insert_incident({
        "title": "Numery kart w promptach asystenta klienta", "description": "Klient wkleił numer karty; asystent powtórzył go w odpowiedzi.",
        "severity": "major", "kind": "pii", "status": "closed", "system_id": systems["assistant"], "impact": "2 rozmowy, dane zamaskowane w logach po 40 min",
        "affected_count": 2, "root_cause": "Profil PII asystenta nie obejmował numerów kart płatniczych.", "owner_user_id": cto,
        "detected_at": today - timedelta(days=21), "contained_at": today - timedelta(days=21), "closed_at": today - timedelta(days=14),
        "closure_note": "Profil PII rozszerzony, test regresji zielony.", "closure_evidence_id": ev_inc, "closed_by": compliance,
        "events": [{"kind": "created", "to_status": "open", "user_id": cto, "user_name": cto_name, "at": today - timedelta(days=21)},
                   {"kind": "status", "from_status": "open", "to_status": "contained", "note": "Maskowanie włączone ręcznie", "user_id": cto, "user_name": cto_name, "at": today - timedelta(days=21)},
                   {"kind": "status", "from_status": "contained", "to_status": "closed", "note": "Profil PII rozszerzony, test regresji zielony.", "user_id": compliance, "user_name": "Ewa Lis", "at": today - timedelta(days=14)}],
    }, cto)
    await repo.insert_incident({
        "title": "Wzrost odmów kredytowych dla jednej grupy wiekowej", "description": "KRI sprawiedliwości modelu przekroczył próg po aktualizacji danych.",
        "severity": "critical", "kind": "model_behaviour", "status": "investigating", "system_id": systems["credit"], "impact": "Ok. 120 decyzji do ponownej weryfikacji",
        "affected_count": 120, "owner_user_id": cro, "detected_at": today - timedelta(days=2),
        "events": [{"kind": "created", "to_status": "open", "user_id": cro, "user_name": cro_name, "at": today - timedelta(days=2)},
                   {"kind": "status", "from_status": "open", "to_status": "investigating", "note": "Zespół walidacji analizuje cechy modelu", "user_id": cro, "user_name": cro_name, "at": today - timedelta(days=1)},
                   {"kind": "escalated", "note": "Eskalacja do zarządu — możliwa zmiana klasyfikacji", "user_id": cro, "user_name": cro_name, "at": today - timedelta(days=1)}],
    }, cro)
    await repo.insert_kri_breach("blocked_ratio", "warn", 7.5, 5, 1)

    # Wniosek o pilota dla wykrywania nadużyć: bramki banku dla wysokiego ryzyka (klasyfikacja + technika + ryzyko)
    tpl = await systems_repo.get_template("high", "pilot")
    gates = lc.snapshot_gates(list(tpl["gates"] or [])) if tpl else []
    if gates:
        gates[0] = {**gates[0], "status": "approved", "approvals": 1, "approved_by": [compliance]} if gates[0]["gate"] == "classification" else gates[0]
    fraud_system = await systems_repo.get_system(systems["fraud"])
    await systems_repo.insert_request(systems["fraud"], "pilot", owner, int(fraud_system["passport_version"]), "high",
                                      gates, "pending", "Pilot na 5% ruchu kartowego, zespół antyfraudowy w trybie shadow.")

    # Ład (etap 2c): komitety z członkami, pytanie rady z odpowiedzią zarządu i zobowiązaniem w toku,
    # opinia niezależna audytu wewnętrznego (z zastrzeżeniami) przy ocenie kredytowej, decyzja zarządu o pilocie fraudów
    board, audit, committee = users["board"], users["internal_audit"], users["risk_committee"]
    for c in await gov_repo.list_committees():
        members = {"risk": [cro, ceo, committee], "audit": [audit, compliance], "board": [board]}.get(c["mandate"])
        if members is not None:
            await gov_repo.update_committee(str(c["id"]), {"member_ids": members, "chair_user_id": members[0]})
    names = {uid: name for (login, name, role, _l, _d) in USERS for r2, uid in users.items() if r2 == role}
    q = await gov_repo.insert_thread({
        "object_type": "ai_system", "object_id": systems["credit"], "system_id": systems["credit"], "kind": "question",
        "is_board_question": True, "title": "Czy model kredytowy może dyskryminować klientów?", "addressed_to": "decisions.record",
        "due_date": today + timedelta(days=14), "created_by": board, "created_by_name": names[board]})
    await gov_repo.insert_post(q, board, names[board], "board.question",
                               "Proszę o informację, jak zarząd nadzoruje ryzyko dyskryminacji w ocenie zdolności kredytowej "
                               "i kiedy zostanie zakończona ocena wpływu na prawa podstawowe.")
    await gov_repo.insert_post(q, ceo, names[ceo], "decisions.record",
                               "Komitet Ryzyka monitoruje test sprawiedliwości co miesiąc. FRIA zostanie zakończona do końca I kwartału; "
                               "do tego czasu decyzje odmowne wymagają potwierdzenia analityka.")
    await gov_repo.set_thread_status(q, "answered")
    await gov_repo.insert_commitment({"title": "Zakończyć FRIA dla oceny zdolności kredytowej i przedstawić radzie",
                                      "thread_id": q, "owner_user_id": compliance, "due_date": today + timedelta(days=75),
                                      "created_by": ceo})
    op = await gov_repo.insert_thread({
        "object_type": "ai_system", "object_id": systems["credit"], "system_id": systems["credit"], "kind": "independent_opinion",
        "stance": "qualified", "title": "Opinia audytu wewnętrznego: nadzór człowieka nad oceną kredytową",
        "addressed_to": "risk.assess", "created_by": audit, "created_by_name": names[audit]})
    await gov_repo.insert_post(op, audit, names[audit], "internal_audit.read",
                               "Procedura KRED-07 jest adekwatna, ale próba 40 decyzji wykazała 3 przypadki potwierdzenia odmowy "
                               "bez uzasadnienia. Zalecamy obowiązkowe pole uzasadnienia przed wdrożeniem kolejnej wersji modelu.")
    dec = await gov_repo.insert_decision({
        "title": "Pilot systemu wykrywania nadużyć na 5% ruchu kartowego", "body": "management", "outcome": "approved",
        "context": "Zespół antyfraudowy wnioskuje o pilotaż modelu w trybie shadow przed decyzją o produkcji.",
        "recommendation": "Zatwierdzić pilot na 60 dni z raportem dla Komitetu Ryzyka.",
        "alternatives": [{"title": "Odroczyć do zakończenia kalibracji progu", "note": "Opóźnienie o kwartał"},
                         {"title": "Pilot na 20% ruchu", "note": "Wyższe ryzyko blokad klientów"}],
        "rationale": "Tryb shadow nie wpływa na klientów; kalibracja progu wymaga danych z ruchu.",
        "related": [{"object_type": "ai_system", "object_id": systems["fraud"]}], "system_id": systems["fraud"],
        "recorded_by": ceo, "recorded_by_name": names[ceo]})
    await gov_repo.insert_commitment({"title": "Raport z pilotu fraudów dla Komitetu Ryzyka", "decision_id": dec,
                                      "owner_user_id": cto, "due_date": today + timedelta(days=60), "created_by": ceo})

    await _seed_value(systems, owner, users["finance"], today)

    # flagi cyklu życia przez funkcję SECURITY DEFINER (RLS na tenants nie pozwala roli aplikacji na UPDATE)
    await systems_repo.set_lifecycle_settings(tenant_id, True, True)
    # profil prawny (055): bank — podmiot prywatny, instytucja finansowa, duża organizacja
    await get_pool().fetchrow("SELECT * FROM set_tenant_legal_profile(true, 'private', true, true, true, 'large', $1)", created_by)
    return {"accounts": accounts, "system_ids": systems, **(await repo.counts())}


# Jednostki organizacyjne Meridian (CEO-06): kod z prefiksem demo — reset usuwa tylko je
ORG_UNITS = [("meridian-retail", "Bankowość detaliczna", ("credit", "assistant")),
             ("meridian-ops", "Operacje i IT", ("copilot", "backoffice")),
             ("meridian-security", "Bezpieczeństwo", ("fraud",))]


def _quarter(d: date, back: int) -> str:
    q = (d.month - 1) // 3 - back
    y = d.year + q // 4
    return f"{y}-Q{q % 4 + 1}"


async def _seed_value(systems: dict[str, str], owner: str, finance: str, today: date) -> None:
    """Wartość biznesowa (054): ocena kredytowa — wysoka wartość, ale ryzyko ponad limit (rekomendacja „kontroluj”),
    dwa kwartały wyników (jeden zwalidowany, jeden czeka na Finanse); asystent klienta — zwalidowany, „przyspiesz”;
    copilot bez przypadku („oceń ponownie”). Składa właścicielka biznesowa, waliduje Finanse (zasada dwóch osób)."""
    unit_of: dict[str, str] = {}
    for code, name, keys in ORG_UNITS:
        uid = await value_repo.insert_org_unit(code, name) or next(
            (str(u["id"]) for u in await value_repo.list_org_units() if u["code"] == code), None)
        for k in keys:
            unit_of[k] = uid
    cases = {
        "credit": dict(summary="Skrócenie czasu decyzji kredytowej z 2 dni do 4 godzin i mniej strat z niespłaconych kredytów.",
                       assumptions="6 000 godzin analityków rocznie × 20 EUR; spadek strat kredytowych o 0,3 p.p. na portfelu 30 mln EUR.",
                       benefits=[dict(kind="released_capacity", description="Czas analityków kredytowych", annual_amount=120000, hours_per_year=6000),
                                 dict(kind="avoided_losses", description="Niższe straty z niespłaconych kredytów", annual_amount=90000),
                                 dict(kind="cash_savings", description="Mniej zewnętrznych raportów kredytowych", annual_amount=30000)],
                       costs=[dict(kind="licences", description="Licencja platformy modelu", amount=35000, recurrence="annual"),
                              dict(kind="run_and_support", description="Utrzymanie i monitoring modelu", amount=25000, recurrence="annual"),
                              dict(kind="infrastructure", description="Infrastruktura chmurowa", amount=10000, recurrence="annual"),
                              dict(kind="development", description="Wdrożenie i walidacja modelu", amount=60000, recurrence="one_off")]),
        "assistant": dict(summary="Odciążenie konsultantów infolinii i dodatkowa sprzedaż w czacie.",
                          assumptions="35% rozmów obsłużonych bez konsultanta; konwersja oferty w czacie 0,4%.",
                          benefits=[dict(kind="cash_savings", description="Mniej godzin konsultantów infolinii", annual_amount=180000),
                                    dict(kind="additional_revenue", description="Sprzedaż produktów w czacie", annual_amount=40000)],
                          costs=[dict(kind="licences", description="Licencja modelu językowego", amount=30000, recurrence="annual"),
                                 dict(kind="run_and_support", description="Utrzymanie bazy wiedzy", amount=20000, recurrence="annual"),
                                 dict(kind="development", description="Integracja z kanałami zdalnymi", amount=40000, recurrence="one_off")]),
    }
    for key, c in cases.items():
        cid = await value_repo.save_case(systems[key], None, {"summary": c["summary"], "assumptions": c["assumptions"],
                                                               "horizon_years": 3, "org_unit_set": True, "org_unit_id": unit_of.get(key)},
                                         c["benefits"], c["costs"], owner)
        await value_repo.submit_case(cid, owner)
        await value_repo.decide_case(cid, "validated", finance, "Tomasz Kamiński", "Założenia zgodne z planem finansowym 2027.")
    # wykrywanie nadużyć: szkic w przygotowaniu (bez linii); copilot i back-office: tylko jednostka, bez przypadku
    await value_repo.save_case(systems["fraud"], None, {"summary": "Mniej strat z nadużyć kartowych — szacunek po pilocie.", "assumptions": None,
                                                       "horizon_years": 3, "org_unit_set": True, "org_unit_id": unit_of.get("fraud")}, [], [], owner)
    for key in ("copilot", "backoffice"):
        await value_repo.set_org_unit(systems[key], unit_of.get(key))
    prev, older = _quarter(today, 1), _quarter(today, 2)
    a1 = await value_repo.upsert_actual(systems["credit"], older, 52000, 21000, "Pierwszy pełny kwartał produkcji.", owner)
    if a1:
        await value_repo.decide_actual(a1, "validated", finance, "Tomasz Kamiński", "Zgodne z raportem kontrolingu.")
    await value_repo.upsert_actual(systems["credit"], prev, 61000, 23500, "Wzrost wolumenu wniosków; straty wg danych ryzyka.", owner)


async def reset(tenant_id: str) -> dict:
    out = await repo.reset()
    await systems_repo.set_lifecycle_settings(tenant_id, False, False)
    return out
