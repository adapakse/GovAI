"""
Wątki opinii i pytań przy obiektach (047).

  GET  /threads?object_type=&object_id=&kind=&board=   lista (posty w szczegółach)
  GET  /threads/mine                                   otwarte: adresowane do mnie (osobiście, uprawnieniem, komitetem) i moje
  POST /threads                                        {object_type, object_id, kind, title, body, stance?, addressed_to?,
                                                        addressed_user_id?, addressed_committee_id?, due_date?}
  GET  /threads/{id}                                   wątek z postami
  POST /threads/{id}/posts                             {body} — posty tylko dopisywane
  POST /threads/{id}/close                             autor albo adresat; pytanie rady — tylko rada po odpowiedzi

Odczyt: każdy zalogowany w organizacji (rada i audyt widzą wszystko). Zapis wg services/governance.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from dependencies.auth import CurrentUser, get_current_user
from i18n import t
from repositories import governance_repository as repo
from services import governance as svc

router = APIRouter(prefix="/threads", tags=["governance"])


def _err(key: str, status: int = 400, **params: Any) -> HTTPException:
    return HTTPException(status, t(f"governance.errors.{key}", **params))


def _raise(exc: svc.GovernanceError) -> HTTPException:
    return _err(exc.code, exc.status, **exc.params)


class ThreadCreate(BaseModel):
    object_type: str
    object_id: str
    kind: str
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=1, max_length=8000)
    stance: Optional[str] = None
    addressed_to: Optional[str] = None
    addressed_user_id: Optional[str] = None
    addressed_committee_id: Optional[str] = None
    due_date: Optional[date] = None


class PostCreate(BaseModel):
    body: str = Field(min_length=1, max_length=8000)


def _thread(r, posts=None) -> dict[str, Any]:
    d = svc._thread_brief(r)
    if posts is not None:
        d["posts"] = [repo.json_row(p) for p in posts]
    return d


async def _load(thread_id: str):
    row = await repo.get_thread(thread_id) if svc.is_uuid(thread_id) else None
    if not row:
        raise _err("not_found", 404)
    return row


@router.get("")
async def list_threads(object_type: Optional[str] = None, object_id: Optional[str] = None, kind: Optional[str] = None,
                       board: bool = Query(default=False), user: CurrentUser = Depends(get_current_user, scope="function")):
    if object_type and object_type not in svc.OBJECT_TYPES:
        raise _err("invalid_object", 422)
    if object_id and not svc.is_uuid(object_id):
        raise _err("invalid_object", 422)
    rows = await repo.list_threads(object_type=object_type, object_id=object_id, kind=kind, board_only=board)
    perms = set(user.permissions)
    return {"items": [_thread(r) for r in rows],
            "can_post": bool(perms & {"threads.post"}),
            "can_board_question": "board.question" in perms,
            "can_opinion": "threads.independent_opinion" in perms}


@router.get("/mine")
async def my_threads(user: CurrentUser = Depends(get_current_user, scope="function")):
    committees = await repo.committees_of_member(user.id)
    rows = await repo.threads_addressed(user.id, sorted(user.permissions), committees)
    return {"items": [{**_thread(r), "mine": bool(r["mine"])} for r in rows]}


@router.post("", status_code=201)
async def create_thread(body: ThreadCreate, user: CurrentUser = Depends(get_current_user, scope="function")):
    if body.object_type not in svc.OBJECT_TYPES:
        raise _err("invalid_object", 422)
    try:
        is_board = svc.check_create(body.kind, user.permissions, body.stance)
    except svc.GovernanceError as exc:
        raise _raise(exc)
    if body.addressed_to is not None and body.addressed_to not in svc.ADDRESSEES:
        raise _err("invalid_addressee", 422)
    exists, system_id = (await repo.object_system(body.object_type, body.object_id)
                          if svc.is_uuid(body.object_id) else (False, None))
    if not exists:
        raise _err("object_not_found", 404)
    if body.addressed_user_id and not (svc.is_uuid(body.addressed_user_id) and await repo.valid_user_ids([body.addressed_user_id])):
        raise _err("invalid_addressee", 422)
    if body.addressed_committee_id and not (svc.is_uuid(body.addressed_committee_id)
                                            and await repo.get_committee(body.addressed_committee_id)):
        raise _err("invalid_addressee", 422)
    addressed_to = body.addressed_to
    if is_board and not (addressed_to or body.addressed_user_id or body.addressed_committee_id):
        addressed_to = "decisions.record"                       # pytanie rady trafia domyślnie do zarządu
    tid = await repo.insert_thread({
        "object_type": body.object_type, "object_id": body.object_id, "system_id": system_id, "kind": body.kind,
        "is_board_question": is_board, "stance": body.stance, "title": body.title.strip(), "addressed_to": addressed_to,
        "addressed_user_id": body.addressed_user_id, "addressed_committee_id": body.addressed_committee_id,
        "due_date": body.due_date, "created_by": user.id, "created_by_name": user.full_name or user.email,
    })
    await repo.insert_post(tid, user.id, user.full_name or user.email, svc.role_snapshot(user.permissions), body.body.strip())
    row = await repo.get_thread(tid)
    await svc.notify_new(row, user.id)
    return _thread(row, await repo.list_posts(tid))


@router.get("/{thread_id}")
async def get_thread(thread_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await _load(thread_id)
    committees = await repo.committees_of_member(user.id)
    out = _thread(row, await repo.list_posts(thread_id))
    out["can_post"] = row["status"] != "closed" and _allowed(svc.check_post, row, user, committees)
    out["can_close"] = _allowed(svc.check_close, row, user, committees)
    return out


def _allowed(check, row, user: CurrentUser, committees: list[str]) -> bool:
    try:
        check(row, user.id, user.permissions, committees)
        return True
    except svc.GovernanceError:
        return False


@router.post("/{thread_id}/posts", status_code=201)
async def add_post(thread_id: str, body: PostCreate, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await _load(thread_id)
    committees = await repo.committees_of_member(user.id)
    try:
        svc.check_post(row, user.id, user.permissions, committees)
    except svc.GovernanceError as exc:
        raise _raise(exc)
    pid = await repo.insert_post(thread_id, user.id, user.full_name or user.email, svc.role_snapshot(user.permissions, row),
                                 body.body.strip())
    # odpowiedź kogoś innego niż autor = wątek „z odpowiedzią”; dopisek autora wraca go do „otwarty”
    if str(row["created_by"] or "") != user.id and row["status"] == "open":
        await repo.set_thread_status(thread_id, "answered")
    elif str(row["created_by"] or "") == user.id and row["status"] == "answered" and row["kind"] in ("question", "challenge"):
        await repo.set_thread_status(thread_id, "open")
    await svc.notify_reply(row, pid, user.id, user.full_name or user.email)
    row = await repo.get_thread(thread_id)
    return _thread(row, await repo.list_posts(thread_id))


@router.post("/{thread_id}/close")
async def close_thread(thread_id: str, user: CurrentUser = Depends(get_current_user, scope="function")):
    row = await _load(thread_id)
    committees = await repo.committees_of_member(user.id)
    try:
        svc.check_close(row, user.id, user.permissions, committees)
    except svc.GovernanceError as exc:
        raise _raise(exc)
    await repo.set_thread_status(thread_id, "closed", user.id)
    row = await repo.get_thread(thread_id)
    return _thread(row, await repo.list_posts(thread_id))
