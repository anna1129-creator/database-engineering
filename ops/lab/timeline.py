import json
import os
import re
import sys
from datetime import datetime, timezone

LOG_RE = re.compile(r"^(\S+?)\s+\|\s+(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z\s?(.*)$")
ISO_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z$")
HOOK_RE = re.compile(r"^(\d\d):(\d\d):(\d\d(?:\.\d+)?) ")


def utc_ts(seconds_part, fraction):
    base = datetime.strptime(seconds_part, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return base.timestamp() + float(fraction or 0)


def hook_time(docker_t, msg):
    m = HOOK_RE.match(msg)
    if not m:
        return docker_t
    t = docker_t - docker_t % 86400 + int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return t - 86400 if t > docker_t + 60 else t


def parse_logs(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path, errors="replace") as f:
        for line in f:
            m = LOG_RE.match(line.rstrip("\n"))
            if m:
                msg = m.group(4)
                out.append((hook_time(utc_ts(m.group(2), m.group(3)), msg), m.group(1), msg))
    out.sort()
    return out


def iso_ts(s):
    m = ISO_RE.match(s)
    if not m or s.startswith("0001-"):
        return None
    return utc_ts(m.group(1), m.group(2))


def docker_times(path):
    if not os.path.exists(path):
        return None, None
    with open(path) as f:
        parts = f.read().split()
    return (iso_ts(parts[0]) if len(parts) > 0 else None, iso_ts(parts[1]) if len(parts) > 1 else None)


def first(events, since, service=None, pattern=None, not_service=None):
    rx = re.compile(pattern) if pattern else None
    for t, svc, msg in events:
        if t < since:
            continue
        if service and not svc.startswith(service):
            continue
        if not_service and svc.startswith(not_service):
            continue
        if rx and not rx.search(msg):
            continue
        return t
    return None


def proxysql_marks(r, ev, base):
    t0 = r["crash_t"]
    exited, started = docker_times(f"{base}-docker.txt")
    return t0, {
        "container_exit": exited if exited and exited >= t0 - 1 else None,
        "container_start": started if started and started > t0 else None,
        "proxysql_first_log": first(ev, t0, service="proxysql", pattern=r"Using OpenSSL version"),
        "proxysql_admin_module": first(ev, t0, service="proxysql", pattern=r"Standard ProxySQL Admin"),
        "first_ok_after": r["gap_end_t"] if r.get("write_stop_s") is not None else None,
    }


def failover_marks(r, ev, kind, base):
    if kind == "failover":
        t0, gap_end, saw = r["kill_t"], r["gap_end_t"], r.get("proxysql_saw_new_writer_t")
        exited, _ = docker_times(f"{base}-docker.txt")
        since = t0 - 1.5
    else:
        t0, gap_end, saw = r["times"]["partition"], r["times"]["gap_end"], None
        exited, since = None, t0 - 0.2
    marks = {
        "container_exit": exited if exited and t0 - 5 < exited < t0 + 1 else None,
        "replica_io_error": first(ev, since, service="mysql-", not_service=r["old_primary"],
                                  pattern=r"\[Repl\].*(error|Error|reconnect|lost|Lost)"),
        "orc_detect": first(ev, since, service="orchestrator", pattern=r"^\S+ detect "),
        "fence_start": first(ev, since, service="orchestrator", pattern=r"fence .*시작"),
        "fence_end": first(ev, since, service="orchestrator", pattern=r"fence .*(닿지 않음|닿음|접속 안 됨|접속됨)"),
        "promote_start": first(ev, since, service="orchestrator", pattern=r"promote .*복제 끊기"),
        "repoint_start": first(ev, since, service="orchestrator", pattern=r"promote .*Source"),
        "repoint_end": first(ev, since, service="orchestrator", pattern=r"promote .*다시 연결 끝"),
        "open_writes": first(ev, since, service="orchestrator", pattern=r"open-writes .*read_only=0"),
        "proxysql_saw_new_writer": saw,
        "first_ok_after": gap_end,
    }
    if marks["container_exit"]:
        marks["kill_command_returned"] = t0
        t0 = marks["container_exit"]
    return t0, marks


def cmd_timeline(a):
    base = f"/results/{a.kind}/run-{a.run_id:04d}"
    js = [f for f in os.listdir(f"/results/{a.kind}") if f.startswith(f"run-{a.run_id:04d}-") and f.endswith(".json")]
    if not js:
        sys.exit(f"{base}-*.json 없음")
    path = f"/results/{a.kind}/{js[0]}"
    with open(path) as f:
        r = json.load(f)
    ev = parse_logs(f"{base}-logs.txt")
    if a.kind == "proxysql":
        t0, marks = proxysql_marks(r, ev, base)
        zero = "강제 종료 = 0초"
    else:
        t0, marks = failover_marks(r, ev, a.kind, base)
        if a.kind == "partition":
            zero = "분리 시각 = 0초"
        elif marks.get("kill_command_returned"):
            zero = "컨테이너 종료 시각(Docker 기록) = 0초"
        else:
            zero = "kill 명령이 끝난 시각 = 0초"
    rel = {k: (round(v - t0, 2) if v else None) for k, v in marks.items()}
    r["timeline_s"] = rel
    r["timeline_zero"] = zero
    with open(path, "w") as f:
        json.dump(r, f, ensure_ascii=False, indent=2)
    print(f"run {a.run_id} ({a.kind}, {zero}): " + ", ".join(f"{k} {v}" for k, v in rel.items()))
