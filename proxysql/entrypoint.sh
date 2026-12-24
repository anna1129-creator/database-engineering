#!/bin/sh
set -eu
sed -e "s|@APP_PASSWORD@|${APP_PASSWORD}|g" \
    -e "s|@MONITOR_PASSWORD@|${MONITOR_PASSWORD}|g" \
    -e "s|@PROXYSQL_ADMIN_PASSWORD@|${PROXYSQL_ADMIN_PASSWORD}|g" \
    /etc/proxysql-template/proxysql.cnf.tmpl > /etc/proxysql.cnf
exec proxysql -f --idle-threads -D /var/lib/proxysql -c /etc/proxysql.cnf
