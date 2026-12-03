# -*- coding: utf-8 -*-
"""测试环境兜底。

db.DB_PATH 在 import 时取值，单靠 monkeypatch.setenv 不生效；
这里把每个用例的库重绑到自己的 tmp_path，避免用例之间串库。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("COLDSPAN_DATA", tempfile.mkdtemp(prefix="coldspan-tests-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import db  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path, raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "coldspan.sqlite3", raising=False)
    db.ensure_db()
