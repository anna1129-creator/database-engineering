import sys
import threading
import time

from .db import NODES, find_primary, rows_of, writable
from .proxysql import first_ro0, ro_log
from .results import save_result, wait_signal
from .writers import ProxyWriter, count, error_summary, longest_gap


def wait_new_primary(old, since, max_wait):
    deadline = since + max_wait
    while time.time() < deadline:
        w = [n for n in NODES if n != old and writable(n)]
        if len(w) == 1:
            return w[0], time.time()
        time.sleep(0.5)
    return None, None


def wait_writes_after(writers, t, settle, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if any(t1 > t for w in writers for _, _, t1 in list(w.acked)):
            time.sleep(settle)
            return True
        time.sleep(0.2)
    return False


def cmd_failover_test(a):
    old = find_primary()
    stop = threading.Event()
    writers = [ProxyWriter(a.run_id, i + 1, stop) for i in range(a.threads)]
    for w in writers:
        w.start()
    time.sleep(a.warm)
    t_print = time.time()
    print("KILL-NOW", flush=True)
    kill_t = wait_signal(a.run_id, "kill", 120)

    new, t_new = wait_new_primary(old, kill_t, a.max_wait)
    resumed = new is not None and wait_writes_after(writers, t_new, a.after, 30)
    stop.set()
    time.sleep(1)
    if new is None:
        sys.exit(f"{a.max_wait:.0f}초 안에 새 Primary를 찾지 못함 (전환이 끝나지 않음)")

    gap = longest_gap(writers, t_print - 1)
    result = {
        "run_id": a.run_id,
        "failover": a.failover,
        "old_primary": old,
        "new_primary": new,
        **count(writers, rows_of(new, a.run_id)),
        "write_stop_s": round(gap[0], 2) if resumed and gap[0] >= 1.0 else None,
        "last_ok_before_s": round(gap[1] - kill_t, 2) if gap[1] else None,
        "kill_requested_t": t_print,
        "kill_t": kill_t,
        "new_writable_seen_s": round(t_new - kill_t, 2),
        "gap_start_t": gap[1],
        "gap_end_t": gap[2],
        "proxysql_saw_new_writer_t": first_ro0(ro_log(kill_t - 2), new, kill_t),
        "client_errors": error_summary(writers, t_print - 1),
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_result("failover", f"run-{a.run_id:04d}-{a.failover}", result)
    print("SUMMARY {old_primary} → {new_primary}: 성공한 쓰기 {acked}, 유실 {lost}, "
          "in-doubt {unknown} (그중 실제 커밋 {in_doubt_committed}), 쓰기 중단 {write_stop_s}초".format(**result), flush=True)
