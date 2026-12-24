NODES=${NODES:-"mysql-1 mysql-2 mysql-3"}
PROXYSQL_HOST=${PROXYSQL_HOST:-proxysql}
WRITER_HG=10
READER_HG=20

log()  { printf '%s %s\n' "$(date +%H:%M:%S.%3N)" "$*"; }
pass() { printf 'PASS %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*"; FAILED=1; }
die()  { printf 'ERROR %s\n' "$*" >&2; exit 1; }

q() {
  local host=$1; shift
  MYSQL_PWD="$ADMIN_PASSWORD" mysql -h "$host" -u admin --connect-timeout=2 -N -B -e "$*"
}

q_try() {
  q "$@" 2>/dev/null
}

pq() {
  MYSQL_PWD="$PROXYSQL_ADMIN_PASSWORD" mysql -h "$PROXYSQL_HOST" -P 6032 -u radmin \
    --ssl-mode=DISABLED --connect-timeout=2 -N -B -e "$*" 2>/dev/null
}

alive() {
  q_try "$1" "SELECT 1" >/dev/null
}

var() {
  q "$1" "SELECT @@GLOBAL.$2"
}

status_var() {
  q "$1" "SHOW GLOBAL STATUS LIKE '$2'" | awk '{print $2}'
}

replica_field() {
  MYSQL_PWD="$ADMIN_PASSWORD" mysql -h "$1" -u admin --connect-timeout=2 -B -e "SHOW REPLICA STATUS\G" 2>/dev/null \
    | awk -F': ' -v k="$2" '$1 ~ "^ *"k"$" {print $2}'
}

gtid_executed() {
  q "$1" "SELECT REPLACE(@@GLOBAL.gtid_executed, '\n', '')"
}

gtid_received() {
  q "$1" "SELECT REPLACE(IFNULL(MAX(RECEIVED_TRANSACTION_SET), ''), '\n', '') FROM performance_schema.replication_connection_status"
}

gtid_all() {
  local e r
  e=$(gtid_executed "$1")
  r=$(gtid_received "$1")
  q "$1" "SELECT GTID_SUBTRACT(CONCAT_WS(',', NULLIF('$e',''), NULLIF('$r','')), '')"
}

gtid_subset() {
  q "$3" "SELECT GTID_SUBSET('$1', '$2')"
}

gtid_subtract() {
  q "$3" "SELECT GTID_SUBTRACT('$1', '$2')"
}

writable_nodes() {
  local n
  for n in $NODES; do
    if alive "$n" && [ "$(var "$n" read_only)" = "0" ]; then echo "$n"; fi
  done
}

current_primary() {
  local w
  w=$(writable_nodes)
  [ "$(echo "$w" | grep -c .)" = "1" ] && echo "$w"
}

others() {
  local n
  for n in $NODES; do [ "$n" != "$1" ] && echo "$n"; done
}

change_source() {
  local node=$1 source=$2
  q "$node" "STOP REPLICA; CHANGE REPLICATION SOURCE TO
    SOURCE_HOST='$source', SOURCE_PORT=3306,
    SOURCE_USER='repl', SOURCE_PASSWORD='$REPL_PASSWORD',
    SOURCE_AUTO_POSITION=1, SOURCE_SSL=1,
    SOURCE_CONNECT_RETRY=5, SOURCE_RETRY_COUNT=8640,
    SOURCE_HEARTBEAT_PERIOD=2;
    START REPLICA;"
}

wait_replica_running() {
  local node=$1 i
  for i in $(seq 1 30); do
    if [ "$(replica_field "$node" Replica_IO_Running)" = "Yes" ] &&
       [ "$(replica_field "$node" Replica_SQL_Running)" = "Yes" ]; then
      return 0
    fi
    sleep 1
  done
  return 1
}

wait_gtid() {
  local node=$1 set=$2 timeout=${3:-60}
  [ -z "$set" ] && return 0
  [ "$(q "$node" "SELECT WAIT_FOR_EXECUTED_GTID_SET('$set', $timeout)")" = "0" ]
}
