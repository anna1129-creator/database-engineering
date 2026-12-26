import os
import socket
import sys

import pymysql

ADMIN_PW = os.environ["ADMIN_PASSWORD"]
APP_PW = os.environ["APP_PASSWORD"]
NODES = os.environ.get("NODES", "mysql-1 mysql-2 mysql-3").split()


def connect(host, user="admin", password=None, timeout=2, read_timeout=60):
    return pymysql.connect(
        host=host,
        user=user,
        password=password or ADMIN_PW,
        connect_timeout=timeout,
        read_timeout=read_timeout,
        write_timeout=read_timeout,
        autocommit=True,
        ssl={"ssl": {}},
    )


def one(host, sql):
    with connect(host) as c, c.cursor() as cur:
        cur.execute(sql)
        row = cur.fetchone()
        return row[0] if row else None


def writable(host):
    try:
        return one(host, "SELECT @@GLOBAL.read_only") == 0
    except pymysql.MySQLError:
        return False


def find_primary():
    w = [n for n in NODES if writable(n)]
    if len(w) != 1:
        sys.exit(f"read_only=0 노드가 {len(w)}대: {w}")
    return w[0]


def rows_of(host, run_id):
    with connect(host) as c, c.cursor() as cur:
        cur.execute("SELECT writer, seq FROM appdb.loss_test WHERE run_id = %s", (run_id,))
        return set(cur.fetchall())


def own_ip(target):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target, 3306))
        return s.getsockname()[0]
    finally:
        s.close()
