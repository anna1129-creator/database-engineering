import threading
import time

from .db import find_primary, rows_of
from .proxysql import proxysql_servers, route_check, wait_proxysql
from .results import save_result, wait_signal
from .writers import ProxyWriter, count, error_summary, longest_gap


def wait_writes_resume(writers, t_crash, a):
    gap = (0.0, None, None)
    deadline = t_crash + a.max_wait
    while time.time() < deadline:
        time.sleep(0.5)
        gap = longest_gap(writers, t_crash - 1)
        if gap[0] >= 0.5 and gap[2] and gap[2] > t_crash and time.time() - gap[2] > a.after:
            break
    return gap


def cmd_proxysql_crash_test(a):
    primary = find_primary()
    stop = threading.Event()
    writers = [ProxyWriter(a.run_id, i + 1, stop) for i in range(a.threads)]
    for w in writers:
        w.start()
    time.sleep(a.warm)
    before = proxysql_servers()
    print("CRASH-NOW", flush=True)
    t_crash = wait_signal(a.run_id, "proxysql-crash", 120)
    time.sleep(0.3)
    t_back = wait_proxysql(a.max_wait)
    gap = wait_writes_resume(writers, t_crash, a)
    stop.set()
    time.sleep(1)
    after = proxysql_servers()
    result = {
        "run_id": a.run_id,
        "label": a.label,
        "primary": primary,
        "proxysql_back_s": round(t_back - t_crash, 2) if t_back else None,
        "write_stop_s": round(gap[0], 2) if gap[2] and gap[2] > t_crash else None,
        **count(writers, rows_of(primary, a.run_id)),
        "servers_before": before,
        "servers_after": after,
        "route_6033": route_check(6033) if t_back else None,
        "route_6034": route_check(6034) if t_back else None,
        "crash_t": t_crash,
        "gap_start_t": gap[1],
        "gap_end_t": gap[2],
        "client_errors": error_summary(writers, t_crash - 1),
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    save_result("proxysql", f"run-{a.run_id:04d}-{a.label}", result)
    print("SUMMARY ProxySQL이 다시 응답하기까지 {proxysql_back_s}초, 쓰기 중단 {write_stop_s}초, 성공한 쓰기 {acked}, "
          "유실 {lost}, in-doubt {unknown} (그중 실제 커밋 {in_doubt_committed}), 6033→{route_6033}, 6034→{route_6034}".format(**result),
          flush=True)
