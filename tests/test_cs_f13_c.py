# -*- coding: utf-8 -*-
"""F13-C 争用失败测：两路同时取号，不得打出跳号或重号。

预期（修复后）：
- 取号在单一事务内完成 seq 递增 + 正式写入；两路并发只落一枚或依次顺号；
- 正式册中无重号；旁路账册无“提交重号”写出；
- 缺失的分属三处红点（seal_svc / survey_svc / intake_svc）各修各的，禁止单点冒充齐套。
"""
from __future__ import annotations

import sys
import threading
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


def test_c_concurrent_take_seq_no_duplicate_no_jump(f13):
    results: list[dict] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker(actor: str) -> None:
        try:
            barrier.wait(timeout=5)
            item = seal_svc.take_next("BOX-岛冷托17" if actor == "a" else "BOX-海岚01", "仓D→站东", actor)
            results.append(item)
        except BaseException as exc:  # noqa: BLE001 - 收集竞态异常用于断言
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(a,)) for a in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert not errors, errors
    assert len(results) == 2

    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT seal_no FROM route_seal WHERE seal_no LIKE 'SEAL-%' ORDER BY id"
        ).fetchall()]
    nos = [r["seal_no"] for r in rows]
    assert len(nos) == len(set(nos)), f"正式册出现重号：{nos}"

    report = survey_svc.continuity_report()
    assert report["continuous"] is True, report
    assert report["duplicates"] == []
    assert report["gaps"] == []
    taken = sorted(int(n.split("-")[1]) for n in (x["seal_no"] for x in results))
    assert taken == [1004, 1005], taken


def test_c_concurrent_same_number_attempt_one_formal(f13):
    """两路同时提交同一号码：只能写入一枚，另一路必须拒（重号），拒因入旁路。"""
    results: list[dict] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker(actor: str) -> None:
        try:
            barrier.wait(timeout=5)
            results.append(
                seal_svc.create_item(
                    {"seal_no": "SEAL-1004", "box_code": BOX, "route_seg": "仓D→站东", "status": "完好"},
                    actor,
                )
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(a,)) for a in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert len(results) == 1, f"应只写一枚，实际 {len(results)}"
    assert len(errors) == 1 and isinstance(errors[0], ValueError), errors
    assert "重号" in str(errors[0])

    with db.connect() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM route_seal WHERE seal_no='SEAL-1004'").fetchone()["c"]
        dup = conn.execute(
            "SELECT COUNT(*) AS c FROM seal_jump_ledger WHERE attempted_seal_no='SEAL-1004' AND reason_code='重号'"
        ).fetchone()["c"]
    assert n == 1
    assert dup == 1, "被拒的那一路须在旁路账册留一行重号拒因"
    report = survey_svc.continuity_report()
    assert report["continuous"] is True
    assert report["duplicates"] == []
