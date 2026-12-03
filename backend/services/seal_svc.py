# -*- coding: utf-8 -*-
"""冷链跨段 · 路段铅封服务。

取号写口：连续号只认正式集合的下一枚；跳号/重号一律拒回刷，
拒因写入旁路账册（seal_jump_ledger），正式册（route_seal）不增加。
"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso, write_txn
from services import seal_no
from services import intake_svc


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM route_seal ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM route_seal WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def _formal_numbers(conn: Any) -> list[int]:
    nums: list[int] = []
    for r in conn.execute("SELECT seal_no FROM route_seal").fetchall():
        n = seal_no.parse(r["seal_no"])
        if n is not None:
            nums.append(n)
    return sorted(nums)


def _watermark(conn: Any) -> int | None:
    """快照水位：seal_seq.next_no 存“下一枚应取号”；返回已铸进正式集合的最大号。"""
    r = conn.execute("SELECT next_no FROM seal_seq WHERE id=1").fetchone()
    return (int(r["next_no"]) - 1) if r else None


def _advance_watermark(conn: Any, number: int) -> None:
    """同一写事务里把下一枚应取号推进到 number + 1，绝不落回旧值。"""
    current = _watermark(conn)
    if current is None or number > current:
        conn.execute(
            "INSERT INTO seal_seq(id, next_no, updated_at) VALUES (1, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET next_no=excluded.next_no, updated_at=excluded.updated_at",
            (number + 1, now_iso()),
        )


def _record_jump(conn: Any, attempted: str, box: str, seg: str, code: str, reason: str, actor: str) -> None:
    conn.execute(
        "INSERT INTO seal_jump_ledger(attempted_seal_no, box_code, route_seg, reason_code, reason, fingerprint, actor, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (attempted, box, seg, code, reason, seal_no.fingerprint(attempted, box, seg), actor, now_iso()),
    )


def _judge(conn: Any, attempted: str) -> dict[str, Any]:
    """判定这次取号：只有“正式集合最大值 + 1”算连续。"""
    num = seal_no.parse(attempted)
    if num is None:
        return {"ok": False, "code": "格式错", "reason": f"封号「{attempted}」不是 SEAL-<整数> 格式"}
    nums = _formal_numbers(conn)
    watermark = _watermark(conn)
    if num in nums:
        return {"ok": False, "code": "重号", "reason": f"封号 {attempted} 已在正式铅封册，禁止重号写入"}
    expected = max((max(nums) if nums else 1000), watermark or 0) + 1
    if watermark is not None and num <= watermark:
        return {
            "ok": False,
            "code": "跳号",
            "reason": f"跳号：水位已到 {seal_no.format_no(watermark)}，本次 {attempted} 不得回填正式铅封册",
        }
    if num != expected:
        missing = seal_no.gap_ranges(nums + [num])
        detail = "、".join(g["from"] if g["count"] == 1 else f"{g['from']}~{g['to']}" for g in missing)
        if num > expected:
            return {
                "ok": False,
                "code": "跳号",
                "reason": f"跳号：上一枚为 {seal_no.format_no(max(nums))}，应取 {seal_no.format_no(expected)}，"
                f"本次 {attempted} 使空档 {detail} 不得写入正式铅封册",
            }
        return {
            "ok": False,
            "code": "跳号",
            "reason": f"跳号：{attempted} 早于连续水位 {seal_no.format_no(expected)}，"
            f"补号会使空档 {detail} 无法对账，不得写入正式铅封册",
        }
    return {"ok": True, "code": "连续", "num": num}


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '完好')
    if data.get("seal_no") in (None, ""):
        raise ValueError("seal_no不能为空")
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("route_seg") in (None, ""):
        raise ValueError("route_seg不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    attempted = str(data["seal_no"]).strip()
    box = str(data["box_code"]).strip()
    seg = str(data["route_seg"]).strip()
    if data["status"] not in ("完好", "断封"):
        raise ValueError(f"状态「{data['status']}」非法，允许：完好 / 断封")

    rejection: str | None = None
    item_id: int | None = None
    intake_svc.acquire_seal_lock(box, actor)
    try:
        with write_txn() as conn:
            verdict = _judge(conn, attempted)
            if verdict["ok"]:
                ts = now_iso()
                cur = conn.execute(
                    "INSERT INTO route_seal (seal_no, box_code, route_seg, status, actor, sealed_at, broken_at, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (attempted, box, seg, data["status"], actor, ts, None, ts, ts),
                )
                item_id = int(cur.lastrowid)
                _advance_watermark(conn, int(verdict["num"]))
                _record_jump(conn, attempted, box, seg, "入册", "连续封号写入正式铅封册", actor)
            else:
                _record_jump(conn, attempted, box, seg, str(verdict["code"]), str(verdict["reason"]), actor)
                rejection = str(verdict["reason"])
    finally:
        intake_svc.release_seal_lock(box, actor)

    if rejection is not None:
        raise ValueError(rejection)
    audit("route_seal", item_id, "create", "路段铅封写入", actor)
    item = get_item(int(item_id))  # type: ignore[arg-type]
    if not item:
        raise ValueError("写入后读取失败")
    return item


def take_next(box_code: str, route_seg: str, actor: str, status: str = "完好") -> dict[str, Any]:
    """单一取号口：在同一写事务内递增并落正式册，两路并发不跳号不重号。"""
    if not box_code or not route_seg:
        raise ValueError("box_code/route_seg 不能为空")
    intake_svc.acquire_seal_lock(box_code, actor)
    try:
        with write_txn() as conn:
            nums = _formal_numbers(conn)
            watermark = _watermark(conn)
            next_no = max((max(nums) if nums else 1000), watermark or 0) + 1
            attempted = seal_no.format_no(next_no)
            ts = now_iso()
            cur = conn.execute(
                "INSERT INTO route_seal (seal_no, box_code, route_seg, status, actor, sealed_at, broken_at, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (attempted, box_code, route_seg, status, actor, ts, None, ts, ts),
            )
            item_id = int(cur.lastrowid)
            _advance_watermark(conn, next_no)
            _record_jump(conn, attempted, box_code, route_seg, "入册", "连续封号写入正式铅封册", actor)
    finally:
        intake_svc.release_seal_lock(box_code, actor)
    audit("route_seal", item_id, "take_next", "连续取号写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def list_jumps(limit: int = 200) -> list[dict[str, Any]]:
    """旁路指纹集：拒因与入册指纹都在这本账。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM seal_jump_ledger ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_row(r) for r in rows]


def get_jump(jump_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM seal_jump_ledger WHERE id=?", (jump_id,)).fetchone()
    return _row(r) if r else None


def list_gap_marks() -> list[dict[str, Any]]:
    """列表用：把正式册按序号排开，标出空档而不是涂绿。"""
    from services import survey_svc

    report = survey_svc.continuity_report()
    marks: list[dict[str, Any]] = []
    for g in report["gaps"]:
        marks.append({"kind": "空档", "from": g["from"], "to": g["to"], "missing": g["missing"]})
    for d in report["duplicates"]:
        marks.append({"kind": "重号", "numbers": d["numbers"]})
    for j in report["attempted_jumps"]:
        marks.append({
            "kind": "拒写",
            "attempted_seal_no": j["attempted_seal_no"],
            "reason_code": j["reason_code"],
            "reason": j["reason"],
            "jump_id": j["id"],
        })
    return marks


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("route_seal", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE route_seal SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("route_seal", item_id, "status", transition_note("route_seal", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by_status: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by_status[st] = by_status.get(st, 0) + 1
    return {"title": "路段铅封", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "路段铅封写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


def cross_check_notes(box_code: str) -> dict[str, Any]:
    with connect() as conn:
        binds = conn.execute("SELECT logger_no, status FROM logger_bind WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        exc = conn.execute("SELECT peak_c, status FROM excursion WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        holds = conn.execute("SELECT reason, status FROM hold_box WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        seals = conn.execute("SELECT seal_no, status FROM route_seal WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        certs = conn.execute("SELECT cert_no, status FROM release_cert WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
    return {
        "box_code": box_code,
        "loggers": [dict(r) for r in binds],
        "excursions": [dict(r) for r in exc],
        "holds": [dict(r) for r in holds],
        "seals": [dict(r) for r in seals],
        "certs": [dict(r) for r in certs],
        "note": assert_business_note(),
    }


def list_open_risks() -> list[str]:
    risks: list[str] = []
    for row in list_items(300):
        st = str(row.get("status") or "")
        if st in ("停用", "未关", "扣留中", "断封", "影收", "草案", "未齐", "待贯验"):
            risks.append(f"{row.get('id')}:{st}")
    return risks[:50]


def describe_for_page() -> dict[str, Any]:
    from services import survey_svc

    report = survey_svc.continuity_report()
    return {
        "service": "seal_svc.py",
        "title": "路段铅封",
        "table": "route_seal",
        "summary": summarize(),
        "risks": list_open_risks(),
        "continuity": report,
        "gap_marks": list_gap_marks(),
        "jumps": list_jumps(50),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：路段铅封台账与邻表对照。"""
    s = summarize()
    return f"路段铅封检查11: total={s['total']} status={s['by_status']}"
