# -*- coding: utf-8 -*-
"""JSON API routes for 冷链跨段."""
from __future__ import annotations

from typing import Any, Callable

from litestar import Request, Response, get, post
from litestar.exceptions import HTTPException

from auth import can_write
from services import (
    excursion_svc,
    hold_svc,
    intake_svc,
    lane_svc,
    logger_svc,
    release_svc,
    seal_svc,
    survey_svc,
)
from services import linkage
from services.policy import policy_bundle
from session_util import clear_session_cookie, read_session, set_session_cookie


def _user(request: Request) -> dict[str, Any]:
    u = read_session(request).get("user")
    if not u:
        raise HTTPException(status_code=401, detail="未登录")
    return u


def _require_write(request: Request) -> dict[str, Any]:
    u = _user(request)
    if not can_write(u.get("role", "")):
        raise HTTPException(status_code=403, detail="观察员只读")
    return u


@get("/api/session")
async def api_session(request: Request) -> dict[str, Any]:
    u = read_session(request).get("user")
    if not u:
        return {"ok": False}
    return {"ok": True, "user": u, "can_write": can_write(u.get("role", ""))}


@post("/api/login")
async def api_login(data: dict[str, Any]) -> Response:
    from auth import verify

    u = verify(str(data.get("username") or ""), str(data.get("password") or ""))
    if not u:
        raise HTTPException(status_code=400, detail="账号或密码错误")
    body = {"ok": True, "user": u, "can_write": can_write(u["role"])}
    resp = Response(content=body, media_type="application/json")
    set_session_cookie(resp, {"user": u})
    return resp


@post("/api/logout")
async def api_logout() -> Response:
    resp = Response(content={"ok": True}, media_type="application/json")
    clear_session_cookie(resp)
    return resp


@get("/api/box/{box_code:str}/cross")
async def api_box_cross(request: Request, box_code: str) -> dict[str, Any]:
    _user(request)
    return {
        "notes": intake_svc.cross_check_notes(box_code),
        "snapshot": linkage.snapshot_box(box_code),
        "handoff": linkage.handoff_readiness(box_code),
    }


@get("/api/linkage/overview")
async def api_linkage_overview(request: Request) -> dict[str, Any]:
    _user(request)
    return linkage.lab_overview()


@get("/api/policy")
async def api_policy(request: Request) -> dict[str, Any]:
    _user(request)
    return policy_bundle()


@get("/api/health")
async def api_health(request: Request) -> dict[str, Any]:
    from db import health_snapshot, recent_audit

    _user(request)
    snap = health_snapshot()
    snap["recent_audit"] = recent_audit(12)
    return snap


@post("/api/linkage/evaluate")
async def api_linkage_evaluate(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    _user(request)
    box = str(data.get("box_code") or "").strip()
    lane = str(data.get("lane_code") or "").strip() or None
    if not box:
        raise HTTPException(status_code=400, detail="箱号不能为空")
    return {
        "box_code": box,
        "lane_code": lane,
        "blockers": linkage.explain_blockers(box, lane),
        "snapshot": linkage.snapshot_box(box),
        "handoff": linkage.handoff_readiness(box),
        "formal_ok": linkage.can_issue_formal(box),
        "policy": policy_bundle(),
    }


def _bind_crud(svc: Any, prefix: str, tag: str) -> list[Callable[..., Any]]:
    @get(prefix, name=f"list_{tag}")
    async def list_items(request: Request) -> dict[str, Any]:
        _user(request)
        return {"items": svc.list_items(), "page": svc.describe_for_page()}

    @get(prefix + "/summary", name=f"summary_{tag}")
    async def summary(request: Request) -> dict[str, Any]:
        _user(request)
        return svc.summarize()

    @get(prefix + "/risks", name=f"risks_{tag}")
    async def risks(request: Request) -> dict[str, Any]:
        _user(request)
        return {
            "risks": svc.list_open_risks(),
            "checklists": [getattr(svc, f"checklist_item_{i:02d}")() for i in range(1, 12)],
        }

    @get(prefix + "/{item_id:int}", name=f"get_{tag}")
    async def get_one(request: Request, item_id: int) -> dict[str, Any]:
        _user(request)
        item = svc.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="记录不存在")
        return {"item": item}

    @post(prefix, name=f"create_{tag}")
    async def create(request: Request, data: dict[str, Any]) -> dict[str, Any]:
        u = _require_write(request)
        try:
            item = svc.create_item(data, u["username"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"item": item}

    @post(prefix + "/{item_id:int}/status", name=f"status_{tag}")
    async def set_status(request: Request, item_id: int, data: dict[str, Any]) -> dict[str, Any]:
        u = _require_write(request)
        try:
            item = svc.update_status(item_id, str(data.get("status") or ""), u["username"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"item": item}

    @get(prefix + "/search", name=f"search_{tag}")
    async def search(request: Request) -> dict[str, Any]:
        _user(request)
        kw = str(request.query_params.get("q") or "")
        return {"items": svc.search_keyword(kw), "q": kw}

    return [list_items, summary, risks, get_one, create, set_status, search]


@get("/api/seals/continuity")
async def api_seals_continuity(request: Request) -> dict[str, Any]:
    _user(request)
    return {
        "continuity": survey_svc.continuity_report(),
        "light": survey_svc.continuity_light(),
        "gap_marks": seal_svc.list_gap_marks(),
        "jumps": seal_svc.list_jumps(200),
    }


@get("/api/seals/jumps/{jump_id:int}")
async def api_seals_jump(request: Request, jump_id: int) -> dict[str, Any]:
    _user(request)
    row = seal_svc.get_jump(jump_id)
    if not row:
        raise HTTPException(status_code=404, detail="旁路账册无此记录")
    return {"jump": row}


@post("/api/seals/take-next")
async def api_seals_take_next(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    u = _require_write(request)
    try:
        item = seal_svc.take_next(
            str(data.get("box_code") or "").strip(),
            str(data.get("route_seg") or "").strip(),
            u["username"],
            str(data.get("status") or "完好"),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"item": item}


@get("/api/intake/batch/{box_code:str}")
async def api_intake_batch(request: Request, box_code: str) -> dict[str, Any]:
    _user(request)
    batch = intake_svc.batch_ref(box_code)
    if not batch:
        raise HTTPException(status_code=404, detail="该箱无到件批次")
    return {"batch": batch, "seal_lock": intake_svc.seal_lock_state(box_code)}


@get("/api/surveys/seal-gate/{box_code:str}")
async def api_survey_seal_gate(request: Request, box_code: str) -> dict[str, Any]:
    _user(request)
    return survey_svc.handoff_seal_gate(box_code)


@get("/api/surveys/continuity")
async def api_surveys_continuity(request: Request) -> dict[str, Any]:
    _user(request)
    return {"continuity": survey_svc.continuity_report(), "light": survey_svc.continuity_light()}


API_HANDLERS: list[Any] = [
    api_session,
    api_login,
    api_logout,
    api_box_cross,
    api_linkage_overview,
    api_policy,
    api_health,
    api_linkage_evaluate,
    api_seals_continuity,
    api_seals_jump,
    api_seals_take_next,
    api_intake_batch,
    api_survey_seal_gate,
    api_surveys_continuity,
    *_bind_crud(lane_svc, "/api/lanes", "lanes"),
    *_bind_crud(intake_svc, "/api/intake", "intake"),
    *_bind_crud(logger_svc, "/api/loggers", "loggers"),
    *_bind_crud(excursion_svc, "/api/excursions", "excursions"),
    *_bind_crud(hold_svc, "/api/holds", "holds"),
    *_bind_crud(release_svc, "/api/releases", "releases"),
    *_bind_crud(seal_svc, "/api/seals", "seals"),
    *_bind_crud(survey_svc, "/api/surveys", "surveys"),
]
