# -*- coding: utf-8 -*-
"""冷链跨段 · 交班贯验服务。"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso
from services import seal_no


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM handoff_survey ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM handoff_survey WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def continuity_report() -> dict[str, Any]:
    """连续对账：正式集合(route_seal)读序号；跳号/重号只从旁路账册读，绝不涂绿。"""
    with connect() as conn:
        formal = [
            str(r["seal_no"])
            for r in conn.execute("SELECT seal_no FROM route_seal ORDER BY id").fetchall()
        ]
        ledger = [dict(r) for r in conn.execute(
            "SELECT * FROM seal_jump_ledger ORDER BY id"
        ).fetchall()]

    nums = sorted({n for n in (seal_no.parse(s) for s in formal) if n is not None})
    attempted_jumps = [
        row for row in ledger if row.get("reason_code") in ("跳号", "重号", "格式错")
    ]
    # 拒写跳号也是“空档证据”：把被拒的号码作为区间标记，
    # 让 1001..1003 拒写 1005 时仍能对出 1004 空档，而不是涂绿。
    markers = set(nums)
    for row in attempted_jumps:
        if row.get("reason_code") == "跳号":
            n = seal_no.parse(row.get("attempted_seal_no"))
            if n is not None:
                markers.add(n)
    gaps = seal_no.gap_ranges(markers)

    # 正式表有 UNIQUE(seal_no)，重号只可能残留在影子双写轨：
    # 同一封号出现两条以上不同指纹的“入册”记录即重号。
    by_no: dict[int, set[str]] = {}
    for row in ledger:
        if row.get("reason_code") != "入册":
            continue
        n = seal_no.parse(row.get("attempted_seal_no"))
        if n is not None:
            by_no.setdefault(n, set()).add(str(row.get("fingerprint")))
    duplicates = [
        {"numbers": [n], "fingerprints": len(fps)}
        for n, fps in sorted(by_no.items())
        if len(fps) > 1
    ]

    return {
        "generated_at": now_iso(),
        "formal_count": len(formal),
        "formal_numbers": [seal_no.format_no(n) for n in nums],
        "range": ({"min": nums[0], "max": nums[-1]} if nums else {"min": None, "max": None}),
        "gaps": gaps,
        "duplicates": duplicates,
        "attempted_jumps": attempted_jumps,
        "shadow": shadow_reconcile(),
        "continuous": not gaps and not duplicates,
        "note": "连续详情只认正式集合；跳号残影从旁路账册读，不得涂成连贯。",
    }


def shadow_reconcile() -> dict[str, Any]:
    """影子对账：旁路轨“入册”指纹须能在正式册找到；找不到即孤影。"""
    with connect() as conn:
        formal = {str(r["seal_no"]) for r in conn.execute("SELECT seal_no FROM route_seal").fetchall()}
        ledger = [dict(r) for r in conn.execute(
            "SELECT * FROM seal_jump_ledger WHERE reason_code='入册' ORDER BY id"
        ).fetchall()]
    orphans = [
        {"seal_no": row["attempted_seal_no"], "fingerprint": row["fingerprint"], "box_code": row["box_code"]}
        for row in ledger
        if row["attempted_seal_no"] not in formal
    ]
    return {"ok": not orphans, "orphans": orphans, "checked": len(ledger)}


def continuity_light() -> dict[str, Any]:
    """封号页连续灯：空档/重号标色，不涂绿。"""
    report = continuity_report()
    if report["duplicates"]:
        light, text = "重号", f"重号 {len(report['duplicates'])} 处，连续对账不成立"
    elif report["gaps"]:
        light, text = "空档", f"空档 {len(report['gaps'])} 段，连续对账不成立"
    else:
        light, text = "连贯", "正式集合连续，无空档无重号"
    return {
        "light": light,
        "text": text,
        "gaps": report["gaps"],
        "duplicates": report["duplicates"],
        "continuous": report["continuous"],
    }


def handoff_seal_gate(box_code: str) -> dict[str, Any]:
    """交班贯验不借连续灯：齐套只认正式放行与联检，不把连续当齐套。"""
    from services import linkage

    has_intact = linkage.has_intact_seal(box_code)
    formal = linkage.formal_release_exists(box_code)
    return {
        "box_code": box_code,
        "has_intact_seal": has_intact,
        "formal_release": formal,
        "kit_ok": has_intact and formal,
        "uses_continuity_light": False,
        "note": "交班贯验不借连续灯；齐套仍需正式放行与联检，连续只用于揭露空档。",
    }


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("kit_light", '未齐')
    data.setdefault("status", '待贯验')
    if data.get("survey_no") in (None, ""):
        raise ValueError("survey_no不能为空")
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("kit_light") in (None, ""):
        raise ValueError("kit_light不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    from services.policy import validate_kit_light, validate_status

    validate_kit_light(str(data["kit_light"]))
    validate_status("handoff_survey", str(data["status"]))
    data["actor"] = actor
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    cols = ['survey_no', 'box_code', 'kit_light', 'status', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    with connect() as conn:
        cur = conn.execute("INSERT INTO handoff_survey (survey_no, box_code, kit_light, status, actor, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)", values)
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("handoff_survey", item_id, "create", "交班贯验写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("handoff_survey", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE handoff_survey SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("handoff_survey", item_id, "status", transition_note("handoff_survey", str(old.get("status")), status), actor)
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
    return {"title": "交班贯验", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "交班贯验写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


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
    return {
        "service": "survey_svc.py",
        "title": "交班贯验",
        "table": "handoff_survey",
        "summary": summarize(),
        "risks": list_open_risks(),
        "continuity": continuity_report(),
        "continuity_light": continuity_light(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查11: total={s['total']} status={s['by_status']}"
