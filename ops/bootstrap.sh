PRIMARY=${1:-mysql-1}

for n in $NODES; do
  for i in $(seq 1 60); do alive "$n" && break; sleep 1; done
  alive "$n" || die "$n: admin 계정으로 접속 불가 (dbctl up이 admin을 먼저 만듦)"
done

configured=0
for n in $NODES; do
  if [ -n "$(q "$n" "SHOW REPLICA STATUS")" ] || [ "$(var "$n" read_only)" = "0" ]; then
    configured=1
    break
  fi
done

if [ "$configured" = "1" ]; then
  w=$(writable_nodes)
  if [ -n "$w" ]; then
    log "이미 구성됨 (Primary $w) → bootstrap 건너뜀"
    exit 0
  fi
  roots=""
  for n in $NODES; do
    [ -z "$(replica_field "$n" Source_Host)" ] && roots="$roots $n"
  done
  set -- $roots
  [ "$#" = "1" ] || die "모든 노드가 read_only인데 복제 맨 위(Source 없음) 노드가 $#대:$roots → 어느 노드의 read_only를 끌지 정할 수 없음 (아직 다시 붙이지 않은 기존 Primary가 있는지 확인)"
  root=$1
  for n in $(others "$root"); do
    src=$(replica_field "$n" Source_Host)
    [ "$src" = "$root" ] || die "${n}의 Source가 '$src' (기대 $root) → read_only를 자동으로 끄지 않음"
    extra=$(gtid_subtract "$(gtid_executed "$n")" "$(gtid_executed "$root")" "$root")
    [ -z "$extra" ] || die "${n}에 ${root}에 없는 트랜잭션이 있음: $extra → read_only를 자동으로 끄지 않음"
  done
  log "이미 구성됨, read_only=0 노드 0대 (전체 재시작 뒤 모두 read_only로 올라옴) → 복제 맨 위 노드 ${root}의 read_only를 다시 끔 (나머지 노드는 모두 이 노드를 따라가고, 이 노드에 없는 트랜잭션도 없음)"
  . "$OPS_DIR/open-writes.sh" "$root"
  exit 0
fi

log "0/5 모든 노드: 초기화 때 생긴 binlog와 GTID 비우기 (노드마다 다른 GTID가 errant로 남지 않게)"
for n in $NODES; do q "$n" "RESET BINARY LOGS AND GTIDS"; done

log "1/5 $PRIMARY: 계정과 스키마 생성"
q "$PRIMARY" "
CREATE USER IF NOT EXISTS 'repl'@'$DB_ACCOUNT_HOST' IDENTIFIED BY '$REPL_PASSWORD';
GRANT REPLICATION SLAVE ON *.* TO 'repl'@'$DB_ACCOUNT_HOST';

CREATE DATABASE IF NOT EXISTS appdb;
CREATE TABLE IF NOT EXISTS appdb.demo (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  msg VARCHAR(200) NOT NULL,
  written_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  written_by VARCHAR(64) NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS appdb.loss_test (
  run_id INT NOT NULL,
  writer INT NOT NULL,
  seq BIGINT NOT NULL,
  written_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (run_id, writer, seq)
);
CREATE USER IF NOT EXISTS 'app'@'$DB_ACCOUNT_HOST' IDENTIFIED BY '$APP_PASSWORD';
GRANT SELECT, INSERT, UPDATE, DELETE ON appdb.* TO 'app'@'$DB_ACCOUNT_HOST';

CREATE USER IF NOT EXISTS 'monitor'@'$DB_ACCOUNT_HOST' IDENTIFIED BY '$MONITOR_PASSWORD' WITH MAX_USER_CONNECTIONS 10;
GRANT PROCESS, REPLICATION CLIENT, SELECT ON *.* TO 'monitor'@'$DB_ACCOUNT_HOST';

CREATE USER IF NOT EXISTS 'orc'@'$DB_ACCOUNT_HOST' IDENTIFIED BY '$ORC_PASSWORD';
GRANT SUPER, PROCESS, REPLICATION SLAVE, REPLICATION CLIENT, RELOAD ON *.* TO 'orc'@'$DB_ACCOUNT_HOST';
GRANT SELECT ON mysql.slave_master_info TO 'orc'@'$DB_ACCOUNT_HOST';

CREATE USER IF NOT EXISTS 'clone'@'$DB_ACCOUNT_HOST' IDENTIFIED BY '$CLONE_PASSWORD';
GRANT BACKUP_ADMIN ON *.* TO 'clone'@'$DB_ACCOUNT_HOST';
"

log "2/5 모든 노드: super_read_only를 PERSIST로 설정 (재시작해도 유지)"
for n in $NODES; do q "$n" "SET PERSIST super_read_only = ON"; done

log "3/5 Secondary를 ${PRIMARY}에 연결 (GTID auto-position, SSL)"
for n in $(others "$PRIMARY"); do
  change_source "$n" "$PRIMARY"
  wait_replica_running "$n" || die "$n: 복제 스레드가 안 뜸 — $(replica_field "$n" Last_IO_Error)"
  log "    $n: IO=Yes SQL=Yes"
done

log "4/5 Secondary가 계정과 스키마까지 따라왔는지 확인"
target=$(gtid_executed "$PRIMARY")
for n in $(others "$PRIMARY"); do
  wait_gtid "$n" "$target" 60 || die "$n: ${PRIMARY}의 GTID를 60초 안에 따라오지 못함"
done

log "5/5 $PRIMARY read_only 끄기 (semi-sync 확인 뒤)"
. "$OPS_DIR/open-writes.sh" "$PRIMARY"
log "bootstrap OK (Primary=$PRIMARY)"
