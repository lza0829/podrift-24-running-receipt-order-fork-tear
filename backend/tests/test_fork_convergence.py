"""假运行分叉收口后的四面对账夹具（认领臂 A：运行态列为唯一真源）。

题面四个复现场景逐条固化，并对四个面做同口径核验：
- 舱体运行态列：GET /api/舱体
- 启停完成灯：  GET /api/启停单
- 对读屏角色格：GET /api/对读
- 事件旁读：    GET /api/事件（审计时序）

收口铁律：
1. 任一响应都不得再出现 surface_ok / panel_run24 / run24 / veil 等造假表面字段；
2. 运行宣称必须能由 列∪灯∪角色格∪事件 重放互证，对不上就当场标漂移或整笔退回；
3. 读接口永不偷改数据：旁读事件/对读屏前后，库里行内容必须逐字节一致。
"""
from __future__ import annotations

import json

import pytest

from app.db import db

FAKE_KEYS = ("surface_ok", "panel_run24", "surfaceTag_run24", "panelTag", "ledger", "veil")


def _walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _assert_no_fake_surface(payload) -> None:
    for node in _walk(payload):
        for k in node:
            assert k not in FAKE_KEYS, f"造假表面字段回流: {k}={node[k]!r}"
            assert "run24" not in str(k), f"run24 残留字段: {k}"


def _db_fingerprint() -> str:
    with db() as conn:
        pods = conn.execute("SELECT id,run_state,run_state_rev,quota_held FROM pods ORDER BY id").fetchall()
        orders = conn.execute("SELECT id,status,prev_state,result_state,state_rev FROM start_orders ORDER BY id").fetchall()
        quota = conn.execute("SELECT cpu_used,mem_used_mb FROM quotas WHERE id=1").fetchone()
    return json.dumps([[dict(r) for r in pods], [dict(r) for r in orders], dict(quota)], ensure_ascii=False, sort_keys=True)


@pytest.fixture(autouse=True)
def _claim_column_arm(client, helper):
    """全站口径钉死臂 A（种子默认即此，显式再认领一次防回归）。"""
    helper.arm(client, "列")
    yield


# ------------------------------------------------- 场景一：列亮灯未成

def test_场景一_失败单不得亮运行中_四面对账(client, helper):
    """镜像未就绪的启动：灯停留「失败」，列/角色格都不得亮运行中。"""
    out = helper.order(client, 2, "启动").json()
    assert out["status"] == "失败" and out["灯"] == "失败"
    _assert_no_fake_surface(out)

    pods = helper.pods(client)
    assert pods["worker-b"]["run_state"] == "已停止"          # 舱体页列不亮
    assert pods["worker-b"]["灯"] == "失败"

    rows, align = helper.align(client)
    assert rows["worker-b"]["运行"] == "已停止"                # 对读屏角色格不亮
    assert rows["worker-b"]["灯"] == "失败"
    assert rows["worker-b"]["漂移"] is False
    _assert_no_fake_surface(align)

    orders = helper.orders_of(client, 2)
    assert orders[0]["status"] == "失败" and orders[0]["灯"] == "失败"
    assert orders[0]["result_state"] == "已停止"

    events = client.get("/api/事件").json()
    _assert_no_fake_surface(events)
    latest = next(e for e in events if e["kind"] == "启停单")
    assert "启动 已停止→已停止 [失败]" in latest["detail"]
    assert "真源=运行态列" in latest["detail"]

    # 已停舱再停止：未生效，不许骗成已完成灯。
    again = helper.order(client, 2, "停止").json()
    assert again["status"] == "未生效" and again["灯"] == "未生效"
    assert helper.pods(client)["worker-b"]["run_state"] == "已停止"


# ------------------------------------------------- 场景二：灯成列灰

def test_场景二_灯成列灰只标漂移不粉刷(client, helper):
    """真启动后旁路把列改灰：臂A跟列，旧灯保留为附件并当场标「灯附件过期」。"""
    assert helper.order(client, 1, "启动").json()["status"] == "已完成"
    with db(write=True) as conn:  # 旁路改脏，不落单不翻灯
        conn.execute("UPDATE pods SET run_state='已停止' WHERE id=1")

    pods = helper.pods(client)
    assert pods["web-a"]["run_state"] == "已停止"              # 运行格听列
    assert pods["web-a"]["列"] == "已停止"
    assert pods["web-a"]["灯"] == "已完成"                     # 附件灯仍是历史真相
    assert pods["web-a"]["漂移"] is True
    assert pods["web-a"]["漂移类型"] == "灯附件过期"
    _assert_no_fake_surface(pods)

    rows, align = helper.align(client)
    assert rows["web-a"]["运行"] == "已停止"
    assert rows["web-a"]["漂移类型"] == "灯附件过期"
    assert "启停单灯" in rows["web-a"]["漂移说明"]

    # 再推启动单必须真的从列态翻转，而不是被旧灯当作已在运行而吞掉。
    out = helper.order(client, 1, "启动").json()
    assert out["status"] == "已完成" and out["前运行态"] == "已停止"
    assert helper.pods(client)["web-a"]["run_state"] == "运行中"
    assert helper.pods(client)["web-a"]["漂移"] is False       # 推进后双账收束


# ------------------------------------------------- 场景三：旁读偷改

def test_场景三_事件旁读与任何读接口都不得偷改列(client, helper):
    """复刻旧 veil 之祸：读后把列刷成运行中、把单退回启动中。读侧必须零副作用。"""
    failed = helper.order(client, 2, "启动").json()
    assert failed["status"] == "失败"
    before = _db_fingerprint()

    for _ in range(3):  # 事件旁读、对读屏、舱体页、启停单反复读
        client.get("/api/事件")
        client.get("/api/对读")
        client.get("/api/舱体")
        client.get("/api/启停单")
        client.get("/api/舱规")

    assert _db_fingerprint() == before, "只读接口改写了库数据"

    orders = helper.orders_of(client, 2)
    assert orders[0]["status"] == "失败"                       # 没有被偷退回「启动中」
    pod = helper.pods(client)["worker-b"]
    assert pod["run_state"] == "已停止"                        # 列没有被偷刷成运行中
    for payload in (client.get("/api/事件").json(),
                    client.get("/api/对读").json(),
                    client.get("/api/舱体").json(),
                    client.get("/api/启停单").json()):
        _assert_no_fake_surface(payload)


# ------------------------------------------------- 场景四：手改列与完成推进交错

def test_场景四_手改列与完成推进交错_每步四面对账(client, helper):
    # 1) 手改列置运行中：权威改写，配额回补，落附件单与事件痕。
    r1 = helper.hand_edit(client, 1, "运行中", note="人工置运行中")
    assert r1.status_code == 200
    assert r1.json()["status"] == "已完成" and r1.json()["灯"] == "已完成"
    assert helper.pods(client)["web-a"]["run_state"] == "运行中"
    assert helper.quota(client)["cpu_used"] == pytest.approx(1.7)

    # 2) 停止单推进：真翻转点已完成灯，版本号前移。
    stop = helper.order(client, 1, "停止").json()
    assert stop["status"] == "已完成" and stop["灯"] == "已完成"
    assert stop["后运行态"] == "已停止"
    assert helper.pods(client)["web-a"]["列版本"] == 2
    assert helper.quota(client)["cpu_used"] == pytest.approx(1.2)

    # 3) 陈旧版本手改：整笔退回，列/灯/配额/事件均不动。
    stale = helper.hand_edit(client, 1, "运行中", expect_rev=0)
    assert stale.status_code == 409
    assert helper.pods(client)["web-a"]["run_state"] == "已停止"
    assert helper.pods(client)["web-a"]["列版本"] == 2
    assert helper.quota(client)["cpu_used"] == pytest.approx(1.2)

    # 4) 正确版本手改成功；此后停止单为未生效，不补第二条已完成灯。
    ok = helper.hand_edit(client, 1, "运行中", expect_rev=2, note="再次人工置位")
    assert ok.status_code == 200 and ok.json()["status"] == "已完成"
    noop = helper.order(client, 1, "启动").json()
    assert noop["status"] == "未生效" and noop["灯"] == "未生效"

    # 5) 终局四面对账：列、角色格、最近生效灯、事件痕说同一件事。
    pod = helper.pods(client)["web-a"]
    rows, align = helper.align(client)
    orders = helper.orders_of(client, 1)
    events = client.get("/api/事件").json()
    assert pod["run_state"] == rows["web-a"]["运行"] == "运行中"
    effective = [o for o in orders if o["生效"]]
    assert effective[0]["result_state"] == "运行中"
    assert effective[0]["灯"] == "已完成"
    # 行灯跟最近一张单（未生效启动单），但未生效灯不构成漂移，运行格仍与生效单互证。
    assert rows["web-a"]["灯"] == orders[0]["灯"] == "未生效"
    assert rows["web-a"]["灯态"] is None
    assert rows["web-a"]["漂移"] is False
    hand_events = [e for e in events if e["kind"] == "手改运行态"]
    assert len(hand_events) == 2                               # 409 那笔不得留痕
    for e in hand_events:
        assert "rev=" in e["detail"] and "真源=运行态列" in e["detail"]

    # 6) 审计时序：事件 id 单调，时间戳不回退。
    ats = [e["at"] for e in reversed(events)]
    assert ats == sorted(ats)
