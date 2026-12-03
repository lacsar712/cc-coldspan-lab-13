# -*- coding: utf-8 -*-
"""F13-B 失败测乙：封号连续性对账把跳号涂成连贯 → 必须标空档。

预期（修复后）：
- 连续对账归 survey_svc；只认正式集合（route_seal）的连续链；
- 跳号/重号残影从旁路账册读，不得涂绿；
- 有跳号尝试时 gaps 非空、continuous 为 False；
- 重号残影与正式空档分别标出；交班贯验不得借连续灯。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import seed  # noqa: E402
from services import seal_svc, survey_svc  # noqa: E402

BOX = "BOX-岛冷托17"


@pytest.fixture()
def f13(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "coldspan.sqlite3")
    db.ensure_db()
    seed.seed_data()
    ts = db.now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO route_seal(seal_no, box_code, route_seg, status, sealed_at, broken_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            ("SEAL-1003", BOX, "仓D→站东", "完好", ts, None, "fixture", ts, ts),
        )
        conn.commit()
    return db


def _insert_formal(seal_no: str, box: str = "BOX-海岚01") -> None:
    ts = db.now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO route_seal(seal_no, box_code, route_seg, status, sealed_at, broken_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (seal_no, box, "仓A→站北", "完好", ts, None, "fixture", ts, ts),
        )
        conn.commit()


def test_b_skipped_number_is_not_painted_continuous(f13):
    report = survey_svc.continuity_report()
    assert report["continuous"] is True
    assert report["gaps"] == []
    assert report["duplicates"] == []
    assert report["shadow"]["orphans"] == []

    with pytest.raises(ValueError):
        seal_svc.create_item(
            {"seal_no": "SEAL-1005", "box_code": BOX, "route_seg": "仓D→站东", "status": "完好"},
            "dispatcher",
        )

    report = survey_svc.continuity_report()
    assert report["continuous"] is False, "有跳号录入尝试，对账不得仍显示连贯"
    assert report["gaps"], "连续详情必须列出空档"
    assert any(g["missing"] == ["SEAL-1004"] for g in report["gaps"]), report["gaps"]
    assert any(j["attempted_seal_no"] == "SEAL-1005" for j in report["attempted_jumps"])

    # 交班贯验不借连续灯
    gate = survey_svc.handoff_seal_gate(BOX)
    assert gate["uses_continuity_light"] is False
    assert "连续" in gate["note"]


def test_b_formal_duplicate_marked_not_green(f13):
    # 正式表有 UNIQUE(seal_no)，重号残影只能从旁路双写轨读：
    # 同一封号留下两条不同路段的入册指纹 → 重号，且不得涂绿。
    with db.connect() as conn:
        for seg in ("仓A→站北", "仓A→站南"):
            conn.execute(
                "INSERT INTO seal_jump_ledger(attempted_seal_no, box_code, route_seg, reason_code, reason, fingerprint, actor, created_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                ("SEAL-1002", "BOX-海岚01", seg, "入册", "连续封号写入正式铅封册",
                 f"fp-{seg}", "fixture", db.now_iso()),
            )
        conn.commit()
    report = survey_svc.continuity_report()
    assert report["duplicates"], "重号必须在对账中标出"
    assert any(1002 in d["numbers"] for d in report["duplicates"])
    assert report["continuous"] is False
    assert survey_svc.continuity_light()["light"] == "重号"


def test_b_formal_range_with_gap_listed(f13):
    _insert_formal("SEAL-1005")
    report = survey_svc.continuity_report()
    assert report["continuous"] is False
    assert any(g["missing"] == ["SEAL-1004"] for g in report["gaps"])
    # 正式集合自身照样能读出区间
    assert report["range"]["min"] == 1001
    assert report["range"]["max"] == 1005
    # 列表标空档而不是涂绿
    assert survey_svc.continuity_light()["light"] == "空档"


def test_b_shadow_reconcile_flags_orphan_ledger(f13):
    # 旁路账册里有“入册”指纹但没有正式行 → 影子对账须报孤影
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO seal_jump_ledger(attempted_seal_no, box_code, route_seg, reason_code, reason, fingerprint, actor, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ("SEAL-1099", BOX, "仓D→站东", "入册", "连续封号入正式册", "deadbeef", "fixture", db.now_iso()),
        )
        conn.commit()
    shadow = survey_svc.shadow_reconcile()
    assert any(o["seal_no"] == "SEAL-1099" for o in shadow["orphans"])
    assert shadow["ok"] is False
