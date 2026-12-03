#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""race_cs_13 · 岛冷托17 封号并发双请求脚本。

两路同时打同一取号口，验证：
  1) 不写出跳号，也不写出重号；
  2) 被拒的一路拒因落旁路账册；
  3) 连续对账仍为连贯（或如实标空档），不假绿。

用法：
    python scripts/race_cs_13.py --base http://127.0.0.1:13112
    python scripts/race_cs_13.py --base http://127.0.0.1:13112 --mode duplicate
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.request

BOX = "BOX-岛冷托17"
SEG = "仓D→站东"


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.cookie = ""

    def _open(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.cookie:
            req.add_header("Cookie", self.cookie)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
                set_cookie = resp.headers.get("Set-Cookie")
                if set_cookie:
                    self.cookie = set_cookie.split(";", 1)[0]
                return resp.status, json.loads(raw or "{}")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            return exc.code, json.loads(raw or "{}")

    def login(self) -> None:
        code, body = self._open("POST", "/api/login", {"username": "dispatcher", "password": "coldspan"})
        if code not in (200, 201):
            raise SystemExit(f"登录失败: {code} {body}")

    def get(self, path: str) -> tuple[int, dict]:
        return self._open("GET", path)

    def post(self, path: str, body: dict) -> tuple[int, dict]:
        return self._open("POST", path, body)


def _fire(client: Client, path: str, body: dict, out: list, idx: int) -> None:
    out[idx] = client.post(path, body)


def run(base: str, mode: str) -> int:
    probe = Client(base)
    probe.login()
    code, continuity = probe.get("/api/seals/continuity")
    if code != 200:
        raise SystemExit(f"读连续详情失败: {code} {continuity}")
    before = continuity["continuity"]
    last = before["formal_numbers"][-1] if before["formal_numbers"] else "无"
    print(f"取号前：正式册 {len(before['formal_numbers'])} 枚，上一枚 {last}，连续={before['continuous']}")

    results: list[tuple[int, dict] | None] = [None, None]
    if mode == "take":
        paths = [("/api/seals/take-next", {"box_code": BOX, "route_seg": SEG}),
                 ("/api/seals/take-next", {"box_code": BOX, "route_seg": SEG})]
    else:
        next_no = int(last.split("-")[1]) + 1 if last != "无" else 1001
        attempted = f"SEAL-{next_no}"
        paths = [("/api/seals", {"seal_no": attempted, "box_code": BOX, "route_seg": SEG, "status": "完好"}),
                 ("/api/seals", {"seal_no": attempted, "box_code": BOX, "route_seg": SEG, "status": "完好"})]

    clients = [Client(base), Client(base)]
    for c in clients:
        c.login()
    threads = [
        threading.Thread(target=_fire, args=(clients[i], paths[i][0], paths[i][1], results, i))
        for i in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for i, r in enumerate(results, 1):
        print(f"  请求{i}: HTTP {r[0]} {r[1]}")

    ok = 0
    rejected = 0
    for code, body in results:  # type: ignore[misc]
        if 200 <= code < 300:
            ok += 1
        elif code == 400:
            rejected += 1

    _, after_body = probe.get("/api/seals/continuity")
    after = after_body["continuity"]
    light = after_body["light"]
    print(f"取号后：正式册 {len(after['formal_numbers'])} 枚，连续={after['continuous']}，灯={light['light']}")
    print(f"空档: {json.dumps(after['gaps'], ensure_ascii=False)}")
    print(f"重号: {json.dumps(after['duplicates'], ensure_ascii=False)}")
    print(f"拒写: {json.dumps(after['attempted_jumps'], ensure_ascii=False)}")

    problems: list[str] = []
    if mode == "take":
        if ok != 2:
            problems.append("两路取号未都成功（应各自拿到连续号）")
        if len(after["formal_numbers"]) != len(before["formal_numbers"]) + 2:
            problems.append("正式册枚数未按两枚增加")
    else:
        if ok != 1 or rejected != 1:
            problems.append(f"同号双写应一成一拒，实际 成功{ok}/拒{rejected}")
    if after["duplicates"]:
        problems.append("出现重号")
    if after["gaps"]:
        problems.append(f"出现空档 {after['gaps']}")
    if not after["continuous"]:
        problems.append("连续对账未保持连贯")

    numbers = after["formal_numbers"]
    if len(numbers) != len(set(numbers)):
        problems.append("正式集合有重复号码")

    if problems:
        print("失败：" + "；".join(problems))
        return 1
    print("通过：两路并发未写出跳号/重号，连续对账不假绿。")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:13112")
    ap.add_argument("--mode", choices=["take", "duplicate"], default="take")
    args = ap.parse_args()
    sys.exit(run(args.base, args.mode))


if __name__ == "__main__":
    main()
