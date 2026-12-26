import json
import socket
import sys
import threading
import time
import urllib.request

import pymysql

from .db import NODES, connect, find_primary, one, own_ip, rows_of, writable
from .proxysql import proxysql_servers, route_check, wait_proxysql
from .results import save_result, wait_signal
from .writers import DirectWriter, ProxyWriter, count, error_summary, longest_gap


def alert_firing(name):
    try:
        with urllib.request.urlopen("http://prometheus:9090/api/v1/alerts", timeout=3) as r:
            alerts = json.load(r)["data"]["alerts"]
    except Exception:
        return None
    return any(x["labels"].get("alertname") == name and x["state"] == "firing" for x in alerts)


def wait_alert(name, tries=90):
    for _ in range(tries):
        if alert_firing(name):
            return time.time()
        time.sleep(0.5)
    return None


def wait_new_primary(old, t_part, max_wait):
    deadline = t_part + max_wait
    while time.time() < deadline:
        w = [n for n in NODES if n != old and writable(n)]
        if len(w) == 1:
            return w[0], time.time()
        time.sleep(0.5)
    return None, None


def wait_write_gap(writers, since):
    gap = (0.0, None, None)
    deadline = time.time() + 90
    while time.time() < deadline:
        gap = longest_gap(writers, since)
        if gap[0] >= 1.0 and gap[2] and time.time() - gap[2] > 3:
            break
        time.sleep(0.5)
    return gap


def observe_after_heal(t_heal):
    obs = {
        "writable_after_heal": [n for n in NODES if writable(n)],
        "proxysql_after_heal": proxysql_servers(),
        "route_6033_after_heal": route_check(6033),
    }
    t_alert = wait_alert("WritableNodeCountNotOne")
    obs["alert_writable_not_one_after_heal_s"] = round(t_alert - t_heal, 1) if t_alert else None
    return obs


def lock_old_primary(old):
    t = time.time()
    try:
        with connect(old, read_timeout=30) as c, c.cursor() as cur:
            cur.execute("SET SESSION lock_wait_timeout = 5")
            cur.execute("SET GLOBAL super_read_only = ON")
        return f"ok ({time.time() - t:.1f}s)"
    except pymysql.MySQLError as e:
        return f"실패 ({time.time() - t:.1f}s): {str(e)[:90]}"


def summary(r):
    m, s, obs = r["main"], r["side"], r["observations"]
    return (f"SUMMARY {r['old_primary']} → {r['new_primary']} (timeout {r['semi_timeout_ms']}ms): "
            f"ProxySQL 쪽 성공한 쓰기 {m['acked']}, 유실 {m['lost']}, 쓰기 중단 {m['write_stop_s']}초 / "
            f"기존 Primary 쪽 앱: 분리 뒤 OK {s['acked_after_partition']}건 중 새 Primary에 없는 것 "
            f"{s['acked_after_partition_missing_on_new']}건, STONITH까지 멈춰 있던 요청 {s['hung_until_stonith_s']} / "
            f"분리가 풀린 뒤 read_only=0 노드 {obs['writable_after_heal']}, "
            f"ProxySQL 재시작 뒤 6033→{obs['route_6033_after_restart']}, "
            f"기존 Primary 쓰기 차단 {obs['super_read_only_on_old']}")


def cmd_partition_test(a):
    old = find_primary()
    old_ip = socket.gethostbyname(old)
    me = own_ip(old_ip)

    if a.semi_timeout_ms is not None:
        one(old, f"SET GLOBAL rpl_semi_sync_source_timeout = {a.semi_timeout_ms}")
    timeout_ms = one(old, "SELECT @@GLOBAL.rpl_semi_sync_source_timeout")

    stop_main, stop_side = threading.Event(), threading.Event()
    main = [ProxyWriter(a.run_id, i + 1, stop_main) for i in range(a.threads)]
    side = [DirectWriter(old_ip, a.run_id, 101 + i, stop_side) for i in range(a.side_threads)]
    for w in main + side:
        w.start()
    time.sleep(a.warm)

    print(f"SIDE-IP {me}", flush=True)
    print("PARTITION-NOW", flush=True)
    t_part = wait_signal(a.run_id, "partition-on", 60)
    print(f"분리됨: {old}에서 나가는 패킷 중 기존 Primary 쪽에 남은 앱({me})으로 가는 것만 통과", flush=True)

    new, t_new = wait_new_primary(old, t_part, a.max_wait)
    if new is None:
        print("HEAL-NOW", flush=True)
        wait_signal(a.run_id, "partition-off", 60)
        stop_main.set()
        stop_side.set()
        sys.exit(f"{a.max_wait}초 안에 새 Primary가 생기지 않음")
    print(f"새 Primary {new} ({t_new - t_part:.1f}초)", flush=True)

    wait_write_gap(main, t_part - 1)
    time.sleep(a.hold)

    obs = {}
    if a.release_hung:
        obs["released_hung_t"] = time.time()
        one(old, "SET GLOBAL rpl_semi_sync_source_enabled = OFF")
        time.sleep(2)
        print("기존 Primary의 semi-sync를 끔 (멈춰 있던 커밋을 풀어 봄)", flush=True)

    print("HEAL-NOW", flush=True)
    t_heal = wait_signal(a.run_id, "partition-off", 60)
    time.sleep(3)
    obs.update(observe_after_heal(t_heal))

    print("CRASH-PROXYSQL-NOW", flush=True)
    t_crash = wait_signal(a.run_id, "proxysql-crash", 120)
    time.sleep(0.3)
    t_back = wait_proxysql(60)
    time.sleep(4)
    obs["proxysql_back_s"] = round(t_back - t_crash, 2) if t_back else None
    obs["proxysql_after_restart"] = proxysql_servers()
    obs["route_6033_after_restart"] = route_check(6033, 20)
    obs["super_read_only_on_old"] = lock_old_primary(old)

    print("STONITH-NOW", flush=True)
    t_stonith = wait_signal(a.run_id, "stonith", 60)
    time.sleep(2)
    stop_side.set()
    stop_main.set()
    time.sleep(1.5)

    gap = longest_gap(main, t_part - 1, until=t_crash)
    resumed = any(t_new < t1 <= t_crash for w in main for _, _, t1 in w.acked)
    rows = rows_of(new, a.run_id)
    side_after = {(w.writer_id, s) for w in side for s, _, t1 in w.acked if t1 > t_part}
    hung = sorted(round(t1 - t0, 1) for w in side for _, t0, t1 in w.unknown if t0 < t_stonith <= t1 + 0.5)
    result = {
        "run_id": a.run_id,
        "label": a.label,
        "semi_timeout_ms": timeout_ms,
        "release_hung": a.release_hung,
        "old_primary": old,
        "new_primary": new,
        "side_client_ip": me,
        "new_writable_after_partition_s": round(t_new - t_part, 2),
        "main": {**count(main, rows), "write_stop_s": round(gap[0], 2) if resumed and gap[0] >= 1.0 else None,
                 "client_errors": error_summary(main, t_part - 1)},
        "side": {**count(side, rows), "acked_after_partition": len(side_after),
                 "acked_after_partition_missing_on_new": len(side_after - rows),
                 "hung_until_stonith_s": hung, "client_errors": error_summary(side, t_part - 1)},
        "observations": obs,
        "times": {"partition": t_part, "new_writable_seen": t_new, "gap_start": gap[1], "gap_end": gap[2],
                  "heal": t_heal, "proxysql_crash": t_crash, "proxysql_back": t_back, "stonith": t_stonith},
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_result("partition", f"run-{a.run_id:04d}-{a.label}", result)
    print(summary(result), flush=True)
