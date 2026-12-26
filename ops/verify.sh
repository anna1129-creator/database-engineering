FAILED=0
rows=${1:-100}
healthy=""

writers=$(writable_nodes)
count=$(echo "$writers" | grep -c . || true)
if [ "$count" = "1" ]; then
  primary=$writers
  pass "Primary 1대 (read_only=0): $primary"
else
  fail "read_only=0 노드가 ${count}대 (${writers//$'\n'/ }) — 정확히 1대여야 함"
  echo "RESULT FAIL"; exit 1
fi

for n in $NODES; do
  [ "$n" = "$primary" ] && continue
  if ! alive "$n"; then printf 'WARN %s\n' "$n 접속 불가 (꺼져 있음 → 다시 붙이려면 ./dbctl rejoin $n)"; continue; fi
  io=$(replica_field "$n" Replica_IO_Running)
  sql=$(replica_field "$n" Replica_SQL_Running)
  src=$(replica_field "$n" Source_Host)
  lag=$(replica_field "$n" Seconds_Behind_Source)
  sro=$(var "$n" super_read_only)
  if [ "$io" = "Yes" ] && [ "$sql" = "Yes" ] && [ "$src" = "$primary" ] && [ "$sro" = "1" ]; then
    pass "$n IO=$io SQL=$sql source=$src lag=${lag}s super_read_only=$sro"
    healthy="$healthy $n"
  else
    fail "$n IO=$io SQL=$sql source=$src lag=${lag}s super_read_only=$sro"
  fi
done

status=$(status_var "$primary" Rpl_semi_sync_source_status)
clients=$(status_var "$primary" Rpl_semi_sync_source_clients)
timeout=$(var "$primary" rpl_semi_sync_source_timeout)
if [ "$status" = "ON" ] && [ "${clients:-0}" -ge 1 ]; then
  pass "semi-sync status=$status clients=$clients timeout=${timeout}ms"
else
  fail "semi-sync status=$status clients=$clients timeout=${timeout}ms"
fi

tag="verify-$(date +%s%N)"
q "$primary" "INSERT INTO appdb.demo (msg, written_by) WITH RECURSIVE s(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM s WHERE i < $rows) SELECT '$tag', @@hostname FROM s"
target=$(gtid_executed "$primary")
ok=1
for n in $NODES; do
  [ "$n" = "$primary" ] && continue
  alive "$n" || continue
  if wait_gtid "$n" "$target" 30; then
    c=$(q "$n" "SELECT COUNT(*) FROM appdb.demo WHERE msg='$tag'")
    [ "$c" = "$rows" ] || { ok=0; fail "${n}에 ${c}행 (기대 $rows)"; }
  else
    ok=0; fail "$n: 30초 안에 ${primary}의 쓰기를 따라오지 못함"
  fi
done
[ "$ok" = "1" ] && pass "${primary}에 ${rows}행 쓰기 → 모든 Secondary에 ${rows}행"

for n in $NODES; do
  [ "$n" = "$primary" ] && continue
  alive "$n" || continue
  extra=$(gtid_subtract "$(gtid_executed "$n")" "$(gtid_executed "$primary")" "$primary")
  if [ -z "$extra" ]; then pass "$n errant GTID 없음"; else fail "${n}에만 있는 GTID: $extra"; fi
done

e1=$(gtid_executed "$primary")
same=1
for n in $NODES; do
  alive "$n" || continue
  en=$(gtid_executed "$n")
  [ "$(gtid_subset "$e1" "$en" "$primary")" = "1" ] && [ "$(gtid_subset "$en" "$e1" "$primary")" = "1" ] || same=0
done
if [ "$same" = "1" ]; then pass "gtid_executed 모든 노드 같음: $e1"; else fail "gtid_executed가 노드마다 다름"; fi

if pq "SELECT 1" >/dev/null; then
  w=$(pq "SELECT hostname FROM runtime_mysql_servers WHERE hostgroup_id=$WRITER_HG AND status='ONLINE'")
  if [ "$w" = "$primary" ]; then pass "ProxySQL writer(HG$WRITER_HG) = $w"; else fail "ProxySQL writer(HG$WRITER_HG) = '${w//$'\n'/ }' (기대 $primary)"; fi
  missing=""
  for i in $(seq 1 20); do
    r=$(pq "SELECT GROUP_CONCAT(hostname) FROM runtime_mysql_servers WHERE hostgroup_id=$READER_HG AND status='ONLINE'")
    missing=""
    for n in $healthy; do
      case ",$r," in *",$n,"*) ;; *) missing="$missing $n" ;; esac
    done
    [ -z "$missing" ] && break
    MYSQL_PWD="$APP_PASSWORD" mysql -h "$PROXYSQL_HOST" -P 6034 -u app --ssl-mode=DISABLED -N -e "SELECT 1" >/dev/null 2>&1 || true
    sleep 0.5
  done
  if [ -z "$missing" ]; then
    pass "ProxySQL reader(HG$READER_HG) ONLINE = $r"
  else
    fail "ProxySQL reader(HG$READER_HG) ONLINE = '$r', 복제는 정상인데 빠진 노드:$missing"
  fi
fi

if [ "$FAILED" = "0" ]; then echo "RESULT PASS"; else echo "RESULT FAIL"; exit 1; fi
