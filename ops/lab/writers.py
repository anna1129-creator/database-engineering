import re
import threading
import time

import pymysql

from .db import APP_PW

INSERT_SQL = "INSERT INTO appdb.loss_test (run_id, writer, seq) VALUES (%s, %s, %s)"


class ProxyWriter(threading.Thread):
    def __init__(self, run_id, writer_id, stop):
        super().__init__(daemon=True)
        self.run_id, self.writer_id, self.stop = run_id, writer_id, stop
        self.acked, self.unknown, self.errors = [], [], []

    def _connect(self):
        return pymysql.connect(host="proxysql", port=6033, user="app", password=APP_PW,
                               connect_timeout=2, read_timeout=10, write_timeout=10, autocommit=True)

    def run(self):
        conn, seq = None, 0
        while not self.stop.is_set():
            if conn is None:
                try:
                    conn = self._connect()
                except pymysql.MySQLError:
                    time.sleep(0.2)
                    continue
            seq += 1
            t0 = time.time()
            try:
                with conn.cursor() as cur:
                    cur.execute(INSERT_SQL, (self.run_id, self.writer_id, seq))
                self.acked.append((seq, t0, time.time()))
            except pymysql.MySQLError as e:
                self.unknown.append((seq, t0, time.time()))
                self.errors.append((time.time(), str(e)[:80]))
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
                time.sleep(0.2)


class DirectWriter(threading.Thread):
    def __init__(self, host, run_id, writer_id, stop, read_timeout=900):
        super().__init__(daemon=True)
        self.host, self.run_id, self.writer_id, self.stop = host, run_id, writer_id, stop
        self.read_timeout = read_timeout
        self.acked, self.unknown, self.errors = [], [], []

    def run(self):
        conn, seq = None, 0
        while not self.stop.is_set():
            if conn is None:
                try:
                    conn = pymysql.connect(host=self.host, port=3306, user="app", password=APP_PW,
                                           connect_timeout=2, read_timeout=self.read_timeout,
                                           write_timeout=self.read_timeout, autocommit=True, ssl={"ssl": {}})
                except pymysql.MySQLError as e:
                    self.errors.append((time.time(), "connect " + str(e)[:60]))
                    time.sleep(0.5)
                    continue
            seq += 1
            t0 = time.time()
            try:
                with conn.cursor() as cur:
                    cur.execute(INSERT_SQL, (self.run_id, self.writer_id, seq))
                self.acked.append((seq, t0, time.time()))
            except pymysql.MySQLError as e:
                self.unknown.append((seq, t0, time.time()))
                self.errors.append((time.time(), str(e)[:80]))
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
                time.sleep(0.5)


def longest_gap(writers, since, until=None):
    times = sorted(t1 for w in writers for _, _, t1 in list(w.acked)
                   if t1 >= since and (until is None or t1 <= until))
    best = (0.0, None, None)
    for t_prev, t_next in zip(times, times[1:]):
        if t_next - t_prev > best[0]:
            best = (t_next - t_prev, t_prev, t_next)
    return best


def error_summary(writers, since):
    out = {}
    for w in writers:
        for t, msg in w.errors:
            if t >= since:
                key = re.sub(r"\d+(\.\d+)?ms", "Nms", msg)[:70]
                out[key] = out.get(key, 0) + 1
    return out


def count(writers, rows):
    acked = {(w.writer_id, s) for w in writers for s, _, _ in w.acked}
    unknown = {(w.writer_id, s) for w in writers for s, _, _ in w.unknown}
    return {"acked": len(acked), "lost": len(acked - rows), "unknown": len(unknown),
            "in_doubt_committed": len(unknown & rows)}
