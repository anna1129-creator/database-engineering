node=${1:?usage: rejoin <node> [--after-clone]}
after_clone=${2:-}

primary=$(current_primary) || true
[ -n "$primary" ] || die "Primary(read_only=0)가 정확히 1대가 아님 → failover를 먼저 실행"
[ "$primary" != "$node" ] || die "$node: 지금 Primary임"
alive "$node" || die "$node 접속 불가"

if [ "$after_clone" = "--after-clone" ]; then
  q "$node" "SET PERSIST super_read_only = ON"
  log "CLONE 뒤: super_read_only 다시 PERSIST"
fi

ro=$(var "$node" read_only); sro=$(var "$node" super_read_only)
if [ "$ro" != "1" ] || [ "$sro" != "1" ]; then
  q "$node" "SET GLOBAL super_read_only = ON"
  die "$node: read_only가 꺼진 채 올라옴(read_only=$ro super_read_only=$sro) → 즉시 잠그고 중단"
fi
log "$node read_only=1 super_read_only=1"

errant=$(gtid_subtract "$(gtid_executed "$node")" "$(gtid_executed "$primary")" "$primary")

if [ -n "$errant" ]; then
  log "${node}에만 있는 트랜잭션(errant): $errant"
  mkdir -p /results
  f="/results/errant-$node-$(date +%Y%m%d-%H%M%S).txt"
  {
    echo "node=$node primary=$primary errant=$errant"
    q "$node" "SHOW BINARY LOGS"
  } > "$f" 2>&1 || true
  log "기록: ${f#/}  → 그대로 붙이면 이 트랜잭션이 퍼지거나 복제가 멈춤 → CLONE으로 ${primary}의 데이터를 통째로 복사"
  q "$node" "SET GLOBAL super_read_only = OFF; SET GLOBAL clone_valid_donor_list = '$primary:3306'"
  set +e
  out=$(q "$node" "CLONE INSTANCE FROM 'clone'@'$primary':3306 IDENTIFIED BY '$CLONE_PASSWORD' REQUIRE SSL" 2>&1)
  set -e
  case "$out" in
    ""|*"ERROR 3707"*)
      log "CLONE 끝 → $node 데이터 교체 완료. mysqld를 다시 띄워 줄 프로세스가 없어 mysqld가 스스로 내려감 (ERROR 3707, 정상)"
      exit 10
      ;;
    *)
      q_try "$node" "SET GLOBAL super_read_only = ON" || true
      die "CLONE 실패: $out"
      ;;
  esac
fi

log "errant 없음 → ${primary}에 Secondary로 연결"
change_source "$node" "$primary"
wait_replica_running "$node" || die "$node 복제가 안 뜸 — $(replica_field "$node" Last_IO_Error)"
wait_gtid "$node" "$(gtid_executed "$primary")" 60 || die "$node: 60초 안에 따라오지 못함"

pq "SAVE MYSQL SERVERS FROM RUNTIME;
    DELETE FROM mysql_servers WHERE hostname='$node';
    INSERT INTO mysql_servers (hostgroup_id, hostname, port, max_replication_lag, use_ssl, comment)
      VALUES ($READER_HG, '$node', 3306, 5, 1, 'db');
    LOAD MYSQL SERVERS TO RUNTIME;
    SAVE MYSQL SERVERS TO DISK;" || true

st=""
for i in $(seq 1 30); do
  st=$(pq "SELECT status FROM runtime_mysql_servers WHERE hostname='$node' AND hostgroup_id=$READER_HG")
  [ "$st" = "ONLINE" ] && break
  MYSQL_PWD="$APP_PASSWORD" mysql -h "$PROXYSQL_HOST" -P 6034 -u app --ssl-mode=DISABLED -N -e "SELECT 1" >/dev/null 2>&1 || true
  sleep 0.5
done
log "rejoin 끝: $node → ${primary}의 Secondary, ProxySQL reader 상태=$st"
