import argparse

from .blip import cmd_blip_test
from .failover_test import cmd_failover_test
from .loss_predict import cmd_reset, cmd_run, cmd_table
from .partition import cmd_partition_test
from .proxysql_crash import cmd_proxysql_crash_test
from .results import cmd_next_id
from .timeline import cmd_timeline

COMMANDS = {
    "run": cmd_run,
    "reset": cmd_reset,
    "table": cmd_table,
    "next-id": cmd_next_id,
    "failover-test": cmd_failover_test,
    "proxysql-crash-test": cmd_proxysql_crash_test,
    "partition-test": cmd_partition_test,
    "blip-test": cmd_blip_test,
    "timeline": cmd_timeline,
}


def parse_args():
    p = argparse.ArgumentParser(prog="lab")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run")
    r.add_argument("--mode", choices=["async", "semi"], required=True)
    r.add_argument("--delay-ms", type=int, default=0)
    r.add_argument("--run-id", type=int, required=True)
    r.add_argument("--threads", type=int, default=8)
    r.add_argument("--warm", type=float, default=8.0)
    r.add_argument("--window", type=float, default=5.0)
    r.add_argument("--failure", choices=["host", "process"], default="host")

    s = sub.add_parser("reset")
    s.add_argument("--primary", required=True)

    t = sub.add_parser("table")
    t.add_argument("--failure", choices=["host", "process"], default="host")

    sub.add_parser("next-id")

    ft = sub.add_parser("failover-test")
    ft.add_argument("--run-id", type=int, required=True)
    ft.add_argument("--failover", choices=["auto", "manual"], default="auto")
    ft.add_argument("--threads", type=int, default=4)
    ft.add_argument("--warm", type=float, default=5.0)
    ft.add_argument("--after", type=float, default=3.0)
    ft.add_argument("--max-wait", type=float, default=120.0)

    pc = sub.add_parser("proxysql-crash-test")
    pc.add_argument("--run-id", type=int, required=True)
    pc.add_argument("--label", default="crash")
    pc.add_argument("--threads", type=int, default=4)
    pc.add_argument("--warm", type=float, default=5.0)
    pc.add_argument("--after", type=float, default=3.0)
    pc.add_argument("--max-wait", type=float, default=60.0)

    pt = sub.add_parser("partition-test")
    pt.add_argument("--run-id", type=int, required=True)
    pt.add_argument("--label", default="partition")
    pt.add_argument("--semi-timeout-ms", type=int)
    pt.add_argument("--release-hung", action="store_true")
    pt.add_argument("--threads", type=int, default=4)
    pt.add_argument("--side-threads", type=int, default=2)
    pt.add_argument("--warm", type=float, default=5.0)
    pt.add_argument("--hold", type=float, default=15.0)
    pt.add_argument("--max-wait", type=float, default=90.0)

    bt = sub.add_parser("blip-test")
    bt.add_argument("--run-id", type=int, required=True)
    bt.add_argument("--label", default="blip")
    bt.add_argument("--seconds", type=float, default=7.0)
    bt.add_argument("--net-timeout", type=int)
    bt.add_argument("--threads", type=int, default=4)
    bt.add_argument("--warm", type=float, default=5.0)
    bt.add_argument("--watch", type=float, default=25.0)

    tl = sub.add_parser("timeline")
    tl.add_argument("--run-id", type=int, required=True)
    tl.add_argument("--kind", choices=["failover", "partition", "proxysql"], default="failover")

    return p.parse_args()


def main():
    a = parse_args()
    COMMANDS[a.cmd](a)


if __name__ == "__main__":
    main()
