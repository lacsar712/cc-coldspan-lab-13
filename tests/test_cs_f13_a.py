# -*- coding: utf-8 -*-
"""F13-A 失败测甲：跳号仍写入正式铅封且正式册增加。

预期（修复后）：
- 取号写口只接收连续封号；跳号必须被拒；
- 拒因落旁路账册（封详情可读），正式册条数不增加；
- 路段铅封 / 到件收货 / 廊道名册 / 交班贯验 / 放行证 五页互不串写；
- 到件收货只核对批次未动；封号锁在拒写后不得残留。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import seed  # noqa: E402
from services import intake_svc, seal_svc  # noqa: E402
from services import linkage  # noqa: E402

BOX = "BOX-岛冷托17"


@pytest.fixture()
def f13(tmp_path, monkeypatch):
    """独立库 + 种子 + 岛冷托17 现有封号 SEAL-1003（连续链末端）。"""
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "coldspan.sqlite3")
    db.ensure_db()
    seed.seed_data()
    ts = db.now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO intake_lot(lot_no, box_code, lane_code, product_sku, qty, status, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            ("LOT-017", BOX, "L-D9", "SKU-VAX-U70", 30, "正式收货", "fixture", ts, ts),
        )
        conn.execute(
            "INSERT OR IGNORE INTO logger_bind(box_code, logger_no, status, bound_at, unbound_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (BOX, "LOG-9017", "有效", ts, None, "fixture", ts, ts),
        )
        conn.execute(
            "INSERT OR IGNORE INTO route_seal(seal_no, box_code, route_seg, status, sealed_at, broken_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            ("SEAL-1003", BOX, "仓D→站东", "完好", ts, None, "fixture", ts, ts),
        )
        conn.commit()
    return db


def _snapshot_tables(names: tuple[str, ...]) -> dict[str, list[dict]]:
    with db.connect() as conn:
        return {
            name: [dict(r) for r in conn.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()]
            for name in names
        }


def test_a_jump_rejected_from_formal_register(f13):
    before = seal_svc.list_items(500)
    with pytest.raises(ValueError) as exc:
        seal_svc.create_item(
            {
                "seal_no": "SEAL-1005",
                "box_code": BOX,
                "route_seg": "仓D→站东",
                "status": "完好",
            },
            "dispatcher",
        )
    assert "跳号" in str(exc.value)
    after = seal_svc.list_items(500)
    assert len(after) == len(before), "跳号不得使正式铅封册增加"
    assert all(r["seal_no"] != "SEAL-1005" for r in after)

    jumps = seal_svc.list_jumps()
    row = next(j for j in jumps if j["attempted_seal_no"] == "SEAL-1005")
    assert row["reason_code"] == "跳号"
    assert "跳号" in row["reason"]
    assert row["fingerprint"], "旁路账册须留指纹"
    detail = seal_svc.get_jump(row["id"])
    assert detail is not None and detail["reason"] == row["reason"]


def test_a_jump_leaves_five_pages_untouched(f13):
    tables = ("intake_lot", "lane_zone", "handoff_survey", "release_cert", "route_seal")
    before = _snapshot_tables(tables)
    handoff_before = linkage.handoff_readiness(BOX)

    with pytest.raises(ValueError):
        seal_svc.create_item(
            {"seal_no": "SEAL-1006", "box_code": BOX, "route_seg": "仓D→站东", "status": "完好"},
            "dispatcher",
        )

    after = _snapshot_tables(tables)
    # 到件收货：只核对批次未动
    assert after["intake_lot"] == before["intake_lot"]
    # 廊道名册：占用/状态未被改写
    assert after["lane_zone"] == before["lane_zone"]
    # 交班贯验：不得借连续灯，记录不被改写
    assert after["handoff_survey"] == before["handoff_survey"]
    # 放行证：不得升格
    assert after["release_cert"] == before["release_cert"]
    # 路段铅封：岛冷托17 的上一枚封号仍是 SEAL-1003，跳号未入册
    assert after["route_seal"] == before["route_seal"]
    box_seals = [r for r in after["route_seal"] if r["box_code"] == BOX]
    assert max(box_seals, key=lambda r: r["id"])["seal_no"] == "SEAL-1003"
    assert linkage.handoff_readiness(BOX) == handoff_before

    # 到件收货页只核对批次；不得替铅封页判连续
    batch = intake_svc.batch_ref(BOX)
    assert batch["lot_no"] == "LOT-017"
    assert batch["qty"] == 30
    assert batch["lane_code"] == "L-D9"
    # 封号锁在拒写回滚后不得残留
    assert intake_svc.seal_lock_state(BOX)["locked"] is False
