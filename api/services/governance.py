"""
Ład korporacyjny (047; plan „Opinie i pytania”, „Zarząd i rada”; Ricardo CRO-02/03, CEO-04, BOARD-01–07).

Wątki przy obiektach: pytanie, zastrzeżenie (challenge), opinia niezależna, komentarz. Posty są tylko dopisywane.
Opinia niezależna (stanowisko concur | qualified | dissent) wyświetla się obok oceny i jej nie zmienia.
Pytanie rady (is_board_question) zadaje osoba z board.question; odpowiada adresat (domyślnie zarząd —
decisions.record); zamyka wyłącznie rada i dopiero po odpowiedzi. Rada poza pytaniami nic nie zapisuje.

Uprawnienia (nie role): threads.post — komentarz, zastrzeżenie, pytanie, odpowiedź; threads.independent_opinion —
opinia niezależna (audyt wewnętrzny, compliance, CRO); board.question — pytanie rady i odpowiedzi w nim.
Powiadomienia (tabela notifications + e-mail z pętli KRI): nowy wątek → adresaci; odpowiedź → autor i uczestnicy;
termin minął → przypomnienie raz (pętla KRI, hook remind_due); zaległe zobowiązanie → właściciel i zarząd (raz).

Komitet: mandat, członkowie, bloki widoku i filtr systemów; widok komitetu to dane jak widok roli, ograniczone
do bloków i systemów mandatu, plus wątki adresowane do komitetu, jego decyzje i zobowiązania.
Rejestr decyzji nie zastępuje uchwał organów — formalne uchwały pozostają w dokumentacji spółki.
"""
from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from repositories import governance_repository as repo
from repositories import incidents_repository as incidents_repo
from repositories import kri_repository as kri_repo
from repositories import regulatory_llm_repository as llm_repo
from repositories import regulatory_repository as notif_repo
from repositories import workspace_repository as ws_repo

KINDS = ("question", "challenge", "independent_opinion", "comment")
STANCES = ("concur", "qualified", "dissent")
OBJECT_TYPES = tuple(repo.OBJECT_TABLES)
ADDRESSEES = ("decisions.record", "risk.assess", "compliance.validate", "gateways.manage", "internal_audit.read", "board.read")
BODIES = ("management", "risk_committee", "board", "audit_committee")
OUTCOMES = ("approved", "rejected", "deferred")
MANDATES = ("risk", "audit", "ai_ethics", "board", "custom")
BLOCKS = ("risks", "incidents", "kris", "obligations", "evidence", "actions", "regulatory", "gateway", "decisions", "opinions")
COMMITMENT_STATUSES = ("open", "in_progress", "done", "cancelled")

KIND_NEW, KIND_REPLY, KIND_DUE, KIND_COMMITMENT = "thread.new", "thread.reply", "thread.due", "commitment.overdue"

# kto może zapisywać w wątkach (dowolne z uprawnień otwiera dostęp do zapisu)
WRITE_PERMS = frozenset({"threads.post", "threads.independent_opinion", "board.question"})
# kto widzi każdy komitet bez członkostwa
COMMITTEE_READERS = frozenset({"board.read", "decisions.record", "committees.manage"})
# organ decyzji ↔ mandat komitetu
BODY_FOR_MANDATE = {"risk": "risk_committee", "audit": "audit_committee", "board": "board"}


def is_uuid(v: Any) -> bool:
    try:
        UUID(str(v))
        return True
    except (TypeError, ValueError):
        return False


class GovernanceError(Exception):
    def __init__(self, code: str, status: int = 400, **params: Any):
        super().__init__(code)
        self.code, self.status, self.params = code, status, params


def role_snapshot(permissions: frozenset[str] | set[str], thread: Optional[Any] = None) -> str:
    """Uprawnienie, w którym autor pisze — zapisywane przy poście (jak rola przy decyzji w cyklu życia)."""
    perms = set(permissions)
    if thread is not None and thread["addressed_to"] and thread["addressed_to"] in perms:
        return thread["addressed_to"]
    for code in ("board.question", "decisions.record", "risk.accept", "risk.assess", "compliance.validate",
                 "internal_audit.read", "gateways.manage", "threads.independent_opinion", "threads.post"):
        if code in perms:
            return code
    return "threads.post"


def check_create(kind: str, permissions: frozenset[str] | set[str], stance: Optional[str]) -> bool:
    """Zwraca is_board_question. Rada (board.question bez threads.post) może zadawać wyłącznie pytania."""
    perms = set(permissions)
    if kind not in KINDS:
        raise GovernanceError("invalid_kind", 422)
    if kind == "independent_opinion":
        if "threads.independent_opinion" not in perms:
            raise GovernanceError("forbidden", 403)
        if stance not in STANCES:
            raise GovernanceError("stance_required", 422)
        return False
    if stance is not None:
        raise GovernanceError("stance_only_for_opinion", 422)
    if "threads.post" in perms:
        return kind == "question" and "board.question" in perms and "decisions.record" not in perms
    if "board.question" in perms and kind == "question":
        return True
    raise GovernanceError("forbidden", 403)


def is_addressee(thread: Any, user_id: str, permissions: frozenset[str] | set[str], committee_ids: list[str]) -> bool:
    if thread["addressed_user_id"] and str(thread["addressed_user_id"]) == user_id:
        return True
    if thread["addressed_to"] and thread["addressed_to"] in set(permissions):
        return True
    return bool(thread["addressed_committee_id"]) and str(thread["addressed_committee_id"]) in committee_ids


def check_post(thread: Any, user_id: str, permissions: frozenset[str] | set[str], committee_ids: list[str]) -> None:
    perms = set(permissions)
    if thread["status"] == "closed":
        raise GovernanceError("thread_closed", 409)
    if "threads.post" in perms or "threads.independent_opinion" in perms:
        return
    # rada: tylko w pytaniach rady; adresat osobisty/komitetowy może odpowiedzieć
    if thread["is_board_question"] and "board.question" in perms:
        return
    if is_addressee(thread, user_id, permissions, committee_ids):
        return
    raise GovernanceError("forbidden", 403)


def check_close(thread: Any, user_id: str, permissions: frozenset[str] | set[str], committee_ids: list[str]) -> None:
    perms = set(permissions)
    if thread["status"] == "closed":
        raise GovernanceError("thread_closed", 409)
    if thread["is_board_question"]:
        if "board.question" not in perms:
            raise GovernanceError("board_close_only", 403)
        if thread["status"] != "answered":
            raise GovernanceError("not_answered", 409)
        return
    if str(thread["created_by"] or "") == user_id or is_addressee(thread, user_id, permissions, committee_ids):
        return
    raise GovernanceError("close_forbidden", 403)


def can_view_committee(committee: Any, user_id: str, permissions: frozenset[str] | set[str]) -> bool:
    if COMMITTEE_READERS & set(permissions):
        return True
    members = {str(x) for x in (committee["member_ids"] or [])}
    return user_id in members or (committee["chair_user_id"] is not None and str(committee["chair_user_id"]) == user_id)


# ── Powiadomienia ──────────────────────────────────────────────────────────────────────────────────────────────

async def _addressee_users(thread: Any) -> dict[str, Any]:
    users: dict[str, Any] = {}
    if thread["addressed_user_id"]:
        for u in await notif_repo.users_by_ids([str(thread["addressed_user_id"])]):
            users[str(u["id"])] = u
    if thread["addressed_to"]:
        for u in await notif_repo.users_with_permission(thread["addressed_to"]):
            users[str(u["id"])] = u
    if thread["addressed_committee_id"]:
        for u in await notif_repo.users_by_ids(await repo.committee_member_users(str(thread["addressed_committee_id"]))):
            users[str(u["id"])] = u
    return users


def _payload(thread: Any, audience: str, **extra: Any) -> dict[str, Any]:
    return {"audience": audience, "thread_id": str(thread["id"]), "title": thread["title"], "kind": thread["kind"],
            "object_type": thread["object_type"], "object_id": str(thread["object_id"]),
            "is_board_question": bool(thread["is_board_question"]), "name": thread["system_name"] or "",
            "due_date": thread["due_date"].isoformat() if thread["due_date"] else None, "total": 1, **extra}


async def notify_new(thread: Any, author_id: str) -> int:
    n = 0
    for uid in await _addressee_users(thread):
        if uid == author_id:
            continue
        if await notif_repo.insert_notification(uid, KIND_NEW, "thread", str(thread["id"]), _payload(thread, "thread_new")):
            n += 1
    return n


async def notify_reply(thread: Any, post_id: str, author_id: str, author_name: str) -> int:
    targets = set(await repo.thread_participants(str(thread["id"])))
    if thread["created_by"]:
        targets.add(str(thread["created_by"]))
    targets.discard(author_id)
    n = 0
    for uid in targets:
        if await notif_repo.insert_notification(uid, KIND_REPLY, "thread", post_id,
                                                _payload(thread, "thread_reply", author=author_name)):
            n += 1
    return n


async def remind_due() -> int:
    """Przypomnienia o wątkach po terminie (raz) i o zaległych zobowiązaniach (raz) — wołane z pętli KRI."""
    n = 0
    for th in await repo.threads_due_for_reminder():
        for uid in await _addressee_users(th):
            if await notif_repo.insert_notification(uid, KIND_DUE, "thread", str(th["id"]), _payload(th, "thread_due")):
                n += 1
        await repo.mark_reminder(str(th["id"]))
    for c in await repo.commitments_overdue_unnotified():
        users = {str(u["id"]) for u in await notif_repo.users_with_permission("decisions.record")}
        if c["owner_user_id"]:
            users.add(str(c["owner_user_id"]))
        payload = {"audience": "commitment_overdue", "commitment_id": str(c["id"]), "title": c["title"],
                   "name": c["owner_name"] or "", "due_date": c["due_date"].isoformat() if c["due_date"] else None, "total": 1}
        for uid in users:
            if await notif_repo.insert_notification(uid, KIND_COMMITMENT, "commitment", str(c["id"]), payload):
                n += 1
        await repo.mark_commitment_notified(str(c["id"]))
    return n


# ── Bloki widoków (rada, zarząd, komitet) ──────────────────────────────────────────────────────────────────────

def _thread_brief(r: Any) -> dict[str, Any]:
    d = repo.json_row(r)
    for k in ("first_body", "last_answer"):
        if d.get(k):
            d[k] = d[k][:400]
    d["posts_count"] = int(d.get("posts_count") or 0)
    return d


def _decision_brief(r: Any) -> dict[str, Any]:
    d = repo.json_row(r)
    d["number"] = f"DEC-{int(r['seq']):04d}"
    for k in ("commitments_total", "commitments_open"):
        d[k] = int(d.get(k) or 0)
    return d


async def governance_block(*, aggregates_only: bool = False, committee_id: Optional[str] = None,
                           body: Optional[str] = None) -> dict[str, Any]:
    """Pytania rady, opinie niezależne, decyzje (rejestr) i zobowiązania, komitety — do widoku rady/zarządu/komitetu.
    aggregates_only nie usuwa autorów pytań/opinii ani właścicieli zobowiązań (to celowo widoczne), tylko treść list operacyjnych."""
    questions = [_thread_brief(r) for r in await repo.list_threads(board_only=committee_id is None, committee_id=committee_id, limit=20)]
    opinions = [_thread_brief(r) for r in await repo.opinions(20)]
    decisions = [_decision_brief(r) for r in await repo.list_decisions(body=body, committee_id=None, days=365, limit=20)]
    decision_ids = [d["id"] for d in decisions] if body else None
    commitments = [repo.json_row(r) for r in await repo.list_commitments(open_only=True, decision_ids=decision_ids, limit=30)]
    summary = await repo.commitments_summary()
    out = {
        "questions": questions,
        "questions_open": sum(1 for q in questions if q["status"] != "closed"),
        "opinions": opinions,
        "opinions_dissent": sum(1 for o in opinions if o["stance"] == "dissent"),
        "decisions": decisions,
        "commitments": commitments,
        "commitments_summary": summary,
    }
    if committee_id is None:
        out["committees"] = [repo.json_row(r) for r in await repo.list_committees()]
    if aggregates_only:
        for d in out["decisions"]:
            d.pop("context", None)
    return out


def _filter_systems(block: Any, allowed: Optional[set[str]]) -> Any:
    """Filtr mandatu „tylko wysokie ryzyko” na listach z system_id; agregaty zostają dla organizacji."""
    if allowed is None or not isinstance(block, dict):
        return block
    out = dict(block)
    for key in ("items", "systems", "expiring_items"):
        if isinstance(out.get(key), list):
            out[key] = [x for x in out[key] if not isinstance(x, dict) or not x.get("system_id") or str(x["system_id"]) in allowed]
    return out


async def committee_view(committee: Any) -> dict[str, Any]:
    blocks = set(committee["blocks"] or [])
    allowed = await repo.high_risk_system_ids() if committee["system_filter"] == "high_risk" else None
    out: dict[str, Any] = {"kind": "committee", "committee": repo.json_row(committee),
                           "systems": await ws_repo.systems_by_stage_and_risk()}
    if "risks" in blocks:
        out["risks"] = _filter_systems(await ws_repo.risks_overview(), allowed)
    if "incidents" in blocks:
        out["incidents"] = _filter_systems(await incidents_repo.overview(), allowed)
    if "kris" in blocks:
        out["kris"] = await kri_repo.overview()
    if "obligations" in blocks:
        out["obligations"] = _filter_systems(await ws_repo.obligations_overview(), allowed)
    if "evidence" in blocks:
        out["evidence"] = _filter_systems(await ws_repo.evidence_overview(90), allowed)
    if "actions" in blocks:
        out["actions"] = _filter_systems(await ws_repo.actions_overview(), allowed)
    if "regulatory" in blocks:
        out["regulatory"] = await llm_repo.regulatory_overview()
    if "gateway" in blocks:
        out["gateway"] = await ws_repo.gateway_overview(30)
    if "decisions" in blocks:
        out["decisions"] = await ws_repo.decisions_recent(90)
    body = BODY_FOR_MANDATE.get(committee["mandate"])
    gov = await governance_block(committee_id=str(committee["id"]), body=body)
    if "opinions" not in blocks:
        gov["opinions"] = []
    out["governance"] = gov
    return out
