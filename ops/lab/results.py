import json
import os
import re
import sys
import time

from .db import find_primary, one

RESULT_DIRS = ("lab", "lab-old", "failover", "partition", "proxysql", "blip")


def save_result(kind, name, result):
    os.makedirs(f"/results/{kind}", exist_ok=True)
    with open(f"/results/{kind}/{name}.json", "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)


def wait_file(path, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path):
            with open(path) as f:
                v = f.read().strip().splitlines()
            if v:
                try:
                    return float(v[-1])
                except ValueError:
                    return time.time()
        time.sleep(0.05)
    sys.exit(f"{path}: {timeout}초 안에 생기지 않음 (호스트 쪽 dbctl 확인)")


def wait_signal(run_id, name, timeout):
    return wait_file(f"/results/sig-{run_id}-{name}", timeout)


def cmd_next_id(a):
    n = one(find_primary(), "SELECT IFNULL(MAX(run_id), 0) FROM appdb.loss_test")
    for d in RESULT_DIRS:
        path = os.path.join("/results", d)
        for f in os.listdir(path) if os.path.isdir(path) else []:
            m = re.match(r"run-(\d+)", f)
            if m:
                n = max(n, int(m.group(1)))
    print(n + 1)
