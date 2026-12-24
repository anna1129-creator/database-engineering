import json
import os
import statistics
import subprocess
import sys
import threading
import time

import pymysql

from .db import APP_PW, NODES, connect, find_primary, one, rows_of
from .results import save_result
from .writers import INSERT_SQL


class Writer(threading.Thread):
    def __init__(self, host, run_id, writer_id, stop):
        super().__init__(daemon=True)
        self.host, self.run_id, self.writer_id, self.stop = host, run_id, writer_id, stop
        self.acked = []
        self.unknown = []
        self.inflight = None

    def run(self):
        conn = connect(self.host, "app", APP_PW, timeout=2, read_timeout=10)
        cur = conn.cursor()
        seq = 0
        while not self.stop.is_set():
            seq += 1
            t0 = time.time()
            self.inflight = (seq, t0)
            try:
                cur.execute(INSERT_SQL, (self.run_id, self.writer_id, seq))
                self.acked.append((seq, t0, time.time()))
                self.inflight = None
            except pymysql.MySQLError:
                self.unknown.append((seq, t0, time.time()))
                self.inflight = None
                return


class Sampler(threading.Thread):
    SQL = """
    SELECT UNIX_TIMESTAMP(NOW(6)),
           UNIX_TIMESTAMP(LAST_QUEUED_TRANSACTION_ORIGINAL_COMMIT_TIMESTAMP),
           UNIX_TIMESTAMP(LAST_QUEUED_TRANSACTION_END_QUEUE_TIMESTAMP)
    FROM performance_schema.replication_connection_status
    """

    def __init__(self, host, stop, interval=0.2):
        super().__init__(daemon=True)
        self.host, self.stop, self.interval = host, stop, interval
        self.samples = []

    def run(self):
        conn = connect(self.host)
        cur = conn.cursor(pymysql.cursors.DictCursor)
        last_end = None
        while not self.stop.is_set():
            try:
                cur.execute(self.SQL)
                r = list(cur.fetchone().values())
                now, orig, end = (float(x) if x is not None else None for x in r)
                cur.execute("SHOW REPLICA STATUS")
                sbs = cur.fetchone()["Seconds_Behind_Source"]
                w = None
                if orig and end and end != last_end:
                    w = end - orig
                    last_end = end
                self.samples.append({"t": now, "w": w, "sbs": sbs})
            except pymysql.MySQLError:
                pass
            time.sleep(self.interval)


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def window_stats(sampler, start, end):
    smp = [x for x in sampler.samples if start <= x["t"] <= end]
    ws = [x["w"] for x in smp if x["w"] is not None]
    sbs = [x["sbs"] for x in smp if x["sbs"] is not None]
    return {
        "w_mean_ms": round(statistics.mean(ws) * 1000, 2) if ws else None,
        "w_p99_ms": round(pct(ws, 99) * 1000, 2) if ws else None,
        "sbs_max": max(sbs) if sbs else None,
        "samples": len(smp),
    }


def cmd_run(a):
    primary = find_primary()
    secondaries = [n for n in NODES if n != primary]
    one(primary, f"SET GLOBAL rpl_semi_sync_source_enabled = {'ON' if a.mode == 'semi' else 'OFF'}")

    stop_w, stop_s = threading.Event(), threading.Event()
    samplers = {s: Sampler(s, stop_s) for s in secondaries}
    for s in samplers.values():
        s.start()
    writers = [Writer(primary, a.run_id, i + 1, stop_w) for i in range(a.threads)]
    for w in writers:
        w.start()

    time.sleep(a.warm)
    kill_t = time.time()
    if a.failure == "host":
        open("/results/chaos-go", "w").close()
    print("KILL-NOW", flush=True)

    deadline = time.time() + 12
    while any(w.is_alive() for w in writers) and time.time() < deadline:
        time.sleep(0.1)
    stop_w.set()
    stop_s.set()
    time.sleep(0.3)

    best, best_all = None, None
    per_node = {}
    for s in secondaries:
        received = one(s, "SELECT IFNULL(MAX(RECEIVED_TRANSACTION_SET),'') FROM performance_schema.replication_connection_status")
        applied = one(s, f"SELECT WAIT_FOR_EXECUTED_GTID_SET('{received}', 30)") if received else 0
        executed = one(s, "SELECT @@GLOBAL.gtid_executed")
        per_node[s] = {"rows": rows_of(s, a.run_id), "applied_ok": applied == 0, "executed": executed.replace("\n", "")}
        if best is None or one(s, f"SELECT GTID_SUBSET('{best_all}', '{executed}')") == 1:
            best, best_all = s, executed

    acked = {(w.writer_id, seq) for w in writers for seq, _, _ in w.acked}
    unknown = {(w.writer_id, seq) for w in writers for seq, _, _ in w.unknown}
    unknown |= {(w.writer_id, w.inflight[0]) for w in writers if w.inflight}
    last_ack = max((t1 for w in writers for _, _, t1 in w.acked), default=kill_t)
    win0 = last_ack - a.window
    acked_win = [t1 for w in writers for _, _, t1 in w.acked if t1 >= win0]
    lam = len(acked_win) / a.window
    lat = [(t1 - t0) * 1000 for w in writers for _, t0, t1 in w.acked if t1 >= win0]

    nodes_out = {}
    for s in secondaries:
        rows = per_node[s]["rows"]
        nodes_out[s] = {
            "lost": len(acked - rows),
            "in_doubt_committed": len(unknown & rows),
            "applied_ok": per_node[s]["applied_ok"],
            **window_stats(samplers[s], win0, last_ack),
        }

    best_stats = nodes_out[best]
    w_best = (best_stats["w_mean_ms"] or 0) / 1000
    result = {
        "run_id": a.run_id,
        "mode": a.mode,
        "delay_ms": a.delay_ms,
        "failure": a.failure,
        "threads": a.threads,
        "primary": primary,
        "promoted_candidate": best,
        "acked": len(acked),
        "unknown": len(unknown),
        "lambda_per_s": round(lam, 1),
        "commit_p50_ms": round(pct(lat, 50), 2) if lat else None,
        "commit_p99_ms": round(pct(lat, 99), 2) if lat else None,
        "w_best_ms": best_stats["w_mean_ms"],
        "predicted_lost": round(lam * w_best, 1) if a.mode == "async" else 0,
        "predicted_lost_by_delay": round(lam * a.delay_ms / 1000, 1) if a.mode == "async" else 0,
        "lost": best_stats["lost"],
        "in_doubt_committed": best_stats["in_doubt_committed"],
        "sbs_max": best_stats["sbs_max"],
        "nodes": nodes_out,
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_result("lab", f"run-{a.run_id:04d}-{a.failure}-{a.mode}-{a.delay_ms}ms", result)
    print("SUMMARY 성공한 쓰기 {acked}, 초당 {lambda_per_s}, W {w_best_ms}ms, 예측 유실 λ×W {predicted_lost}, λ×D {predicted_lost_by_delay}, "
          "측정 유실 {lost}, in-doubt {in_doubt_committed}, SBS 최대 {sbs_max}, 커밋 p99 {commit_p99_ms}ms".format(**result),
          flush=True)


def cmd_reset(a):
    primary = a.primary
    for s in [n for n in NODES if n != primary]:
        one(s, "STOP REPLICA")
        one(s, "START REPLICA")
    target = one(primary, "SELECT @@GLOBAL.gtid_executed")
    for s in [n for n in NODES if n != primary]:
        ok = one(s, f"SELECT WAIT_FOR_EXECUTED_GTID_SET('{target}', 60)")
        if ok != 0:
            sys.exit(f"{s}: 60초 안에 {primary}의 GTID까지 적용하지 못함")
    subprocess.run(["/opt/mysql-ha/ops", "open-writes", primary], check=True)


def cmd_table(a):
    runs = []
    d = "/results/lab"
    for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if name.endswith(".json"):
            with open(os.path.join(d, name)) as fh:
                runs.append(json.load(fh))
    groups = {}
    for r in runs:
        if r.get("failure", "process") != a.failure:
            continue
        groups.setdefault((r["mode"], r["delay_ms"]), []).append(r)
    print("| 모드 | 주입한 지연 D | 횟수 | 초당 성공한 쓰기 λ | 커밋 p50/p99 | 측정한 전송 지연 W | 예측 λ×D | 예측 λ×W | 측정 유실 | in-doubt | SBS 최대 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for (mode, delay), rs in sorted(groups.items(), key=lambda kv: (kv[0][0] != "async", kv[0][1])):
        def col(key):
            return ", ".join("-" if r[key] is None else str(r[key]) for r in rs)
        latency = ", ".join("{}/{}".format(r["commit_p50_ms"], r["commit_p99_ms"]) for r in rs)
        print("| {} | {}ms | {} | {} | {}ms | {}ms | {} | {} | {} | {} | {} |".format(
            mode, delay, len(rs), col("lambda_per_s"), latency, col("w_best_ms"),
            col("predicted_lost_by_delay"), col("predicted_lost"), col("lost"), col("in_doubt_committed"), col("sbs_max")))
