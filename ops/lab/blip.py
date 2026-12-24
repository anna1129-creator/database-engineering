import socket
import threading
import time

import pymysql

from .db import NODES, connect, find_primary, one, own_ip, rows_of, writable
from .results import save_result, wait_signal
from .writers import ProxyWriter, count, error_summary, longest_gap


def io_running(nodes):
    out = {}
    for n in nodes:
        try:
            with connect(n, timeout=1, read_timeout=3) as c, c.cursor(pymysql.cursors.DictCursor) as cur:
                cur.execute("SHOW REPLICA STATUS")
                r = cur.fetchone()
                out[n] = r["Replica_IO_Running"] if r else "-"
        except pymysql.MySQLError:
            out[n] = "?"
    return out


def set_net_timeout(nodes, seconds, restart_io=True):
    for n in nodes:
        try:
            with connect(n) as c, c.cursor() as cur:
                cur.execute(f"SET GLOBAL replica_net_timeout = {int(seconds)}")
                if restart_io:
                    cur.execute("STOP REPLICA IO_THREAD")
                    cur.execute("START REPLICA IO_THREAD")
        except pymysql.MySQLError as e:
            print(f"{n}: replica_net_timeout={seconds} 적용 실패 ({str(e)[:60]})", flush=True)


def cmd_blip_test(a):
    old = find_primary()
    reps = [n for n in NODES if n != old]
    me = own_ip(socket.gethostbyname(old))

    before = {n: one(n, "SELECT @@GLOBAL.replica_net_timeout") for n in reps}
    if a.net_timeout is not None:
        set_net_timeout(reps, a.net_timeout)
        time.sleep(3)
    used = {n: one(n, "SELECT @@GLOBAL.replica_net_timeout") for n in reps}

    stop = threading.Event()
    writers = [ProxyWriter(a.run_id, i + 1, stop) for i in range(a.threads)]
    for w in writers:
        w.start()
    time.sleep(a.warm)

    print(f"SIDE-IP {me}", flush=True)
    print("PARTITION-NOW", flush=True)
    t_part = wait_signal(a.run_id, "partition-on", 60)
    print(f"{old}의 네트워크를 {a.seconds}초 동안 끊음 (replica_net_timeout {used})", flush=True)
    broken, became = {}, {}

    def watch(until):
        while time.time() < until:
            for n, io in io_running(reps).items():
                if io != "Yes" and n not in broken:
                    broken[n] = round(time.time() - t_part, 1)
            for n in reps:
                if n not in became and writable(n):
                    became[n] = round(time.time() - t_part, 1)
            time.sleep(0.5)

    watch(t_part + a.seconds)
    print("HEAL-NOW", flush=True)
    t_heal = wait_signal(a.run_id, "partition-off", 60)
    watch(t_heal + a.watch)

    writable_now = [n for n in NODES if writable(n)]
    new = next((n for n in writable_now if n != old), None)
    t_stonith = None
    if new:
        print(f"자동 전환이 일어남 → {new}. 기존 Primary({old})를 강제 종료(STONITH)", flush=True)
        print("STONITH-NOW", flush=True)
        t_stonith = wait_signal(a.run_id, "stonith", 60)
        time.sleep(2)
    stop.set()
    time.sleep(1.5)
    if a.net_timeout is not None:
        set_net_timeout([n for n in reps if n != new], before[reps[0]])
        if new:
            set_net_timeout([new], before[new], restart_io=False)
    gap = longest_gap(writers, t_part - 1)
    result = {
        "run_id": a.run_id,
        "label": a.label,
        "old_primary": old,
        "blip_s": a.seconds,
        "replica_net_timeout": used,
        "replica_io_not_yes_after_s": broken,
        "failover": bool(new),
        "new_primary": new,
        "new_writable_after_s": became.get(new) if new else None,
        "writable_after": writable_now,
        **count(writers, rows_of(new or old, a.run_id)),
        "write_stop_s": round(gap[0], 2),
        "client_errors": error_summary(writers, t_part - 1),
        "times": {"partition": t_part, "heal": t_heal, "stonith": t_stonith, "gap_start": gap[1], "gap_end": gap[2]},
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_result("blip", f"run-{a.run_id:04d}-{a.label}", result)
    print(f"SUMMARY {a.seconds}초 끊김, replica_net_timeout {used}: 복제 끊김 감지 {broken or '없음'}, "
          f"자동 전환 {'일어남 → ' + new if new else '안 일어남'}, 쓰기 중단 {result['write_stop_s']}초, "
          f"성공한 쓰기 {result['acked']}, 유실 {result['lost']}", flush=True)
