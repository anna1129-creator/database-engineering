import os
import subprocess
import time

import pymysql

from .db import APP_PW

PROXYSQL_ADMIN_PW = os.environ.get("PROXYSQL_ADMIN_PASSWORD", "")


def pq(sql):
    out = subprocess.run(
        ["mysql", "-h", "proxysql", "-P", "6032", "-u", "radmin", "--ssl-mode=DISABLED",
         "--connect-timeout=2", "-N", "-B", "-e", sql],
        env={**os.environ, "MYSQL_PWD": PROXYSQL_ADMIN_PW}, capture_output=True, text=True)
    if out.returncode != 0:
        return None
    return [line.split("\t") for line in out.stdout.splitlines() if line]


def proxysql_servers():
    rows = pq("SELECT hostgroup_id, hostname, status FROM runtime_mysql_servers ORDER BY hostgroup_id, hostname")
    return None if rows is None else [":".join(r) for r in rows]


def wait_proxysql(timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pq("SELECT 1"):
            return time.time()
        time.sleep(0.1)
    return None


def route_check(port, n=10):
    seen = {}
    for _ in range(n):
        try:
            c = pymysql.connect(host="proxysql", port=port, user="app", password=APP_PW,
                                connect_timeout=2, read_timeout=5, autocommit=True)
            with c, c.cursor() as cur:
                cur.execute("SELECT @@hostname")
                h = cur.fetchone()[0]
        except pymysql.MySQLError as e:
            h = "error " + str(e.args[0] if e.args else e)
        seen[h] = seen.get(h, 0) + 1
    return seen


def ro_log(since):
    rows = pq("SELECT hostname, time_start_us, read_only, IFNULL(error, '') FROM monitor.mysql_server_read_only_log "
              f"WHERE time_start_us >= {int(since * 1e6)} ORDER BY time_start_us") or []
    return [(h, int(t) / 1e6, ro, e) for h, t, ro, e in rows]


def first_ro0(log, host, since):
    return next((t for h, t, ro, e in log if h == host and ro == "0" and t >= since), None)
