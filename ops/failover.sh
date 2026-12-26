yes=0
[ "${1:-}" = "--yes" ] && yes=1

t0=$(date +%s.%N)
elapsed() { awk -v a="$t0" -v b="$(date +%s.%N)" 'BEGIN{printf "%.2f", b-a}'; }
confirm() {
  log "$*"
  if [ "$yes" = "0" ]; then
    read -r -p "    계속하려면 Enter (중단: Ctrl+C) " _
  fi
}

if w=$(current_primary) && [ -n "$w" ]; then
  die "$w: 살아 있고 read_only=0 → 장애 전환 상황이 아님 (계획된 교체라면 Primary를 먼저 내리세요)"
fi

old=""
for n in $NODES; do
  alive "$n" || continue
  s=$(replica_field "$n" Source_Host)
  [ -n "$s" ] && old=$s && break
done
[ -n "$old" ] || die "기존 Primary를 찾을 수 없음 (살아 있는 Secondary의 Source_Host가 비어 있음)"

confirm "0단계: 장애 확인과 기존 Primary($old) 차단"
for n in $(others "$old"); do
  alive "$n" || continue
  log "    $n: IO=$(replica_field "$n" Replica_IO_Running) Last_IO_Error=$(replica_field "$n" Last_IO_Error | cut -c1-80)"
done
. "$OPS_DIR/fence.sh" "$old"

confirm "1단계: 가장 앞선 Secondary 고르기 (executed ∪ received 비교)"
candidates=""
for n in $(others "$old"); do alive "$n" && candidates="$candidates $n"; done
[ -n "$candidates" ] || die "살아 있는 Secondary가 없음"
best=""; best_all=""
for n in $candidates; do
  all=$(gtid_all "$n")
  log "    $n all=$all"
  if [ -z "$best" ]; then best=$n; best_all=$all; continue; fi
  if [ "$(gtid_subset "$best_all" "$all" "$n")" = "1" ] && [ "$(gtid_subset "$all" "$best_all" "$n")" = "0" ]; then
    best=$n; best_all=$all
  elif [ "$(gtid_subset "$all" "$best_all" "$n")" = "0" ]; then
    die "$best, $n: 서로 다른 트랜잭션을 가짐 → 자동으로 고를 수 없음, 수동 분석 필요"
  fi
done
log "    후보 = $best"

confirm "2단계: ${best}의 relay log 모두 적용 (이 동안 재시작 금지)"
received=$(gtid_received "$best")
if wait_gtid "$best" "$received" 20; then
  log "    received 전부 적용됨"
else
  state=$(replica_field "$best" Replica_SQL_Running_State)
  log "    20초 안에 다 적용하지 못함 (SQL 상태: $state) — 마지막 트랜잭션을 다 받지 못한 경우일 수 있음"
  case "$state" in *"read all relay log"*) ;; *) die "relay log 적용이 끝나지 않음" ;; esac
fi

confirm "3단계: $best 승격 (read_only는 아직 켠 채)"
q "$best" "STOP REPLICA; RESET REPLICA ALL; SET GLOBAL rpl_semi_sync_source_enabled = ON"
log "    super_read_only=$(var "$best" super_read_only), 복제 설정 삭제"

confirm "4단계: 나머지 Secondary를 ${best}에 붙이기"
for n in $candidates; do
  [ "$n" = "$best" ] && continue
  change_source "$n" "$best"
  wait_replica_running "$n" || die "$n: 새 Primary로 복제가 시작되지 않음 — $(replica_field "$n" Last_IO_Error)"
  extra=$(gtid_subtract "$(gtid_executed "$n")" "$(gtid_executed "$best")" "$best")
  [ -z "$extra" ] || die "${n}에만 있는 트랜잭션: $extra"
  log "    $n → $best IO=Yes SQL=Yes, errant 없음"
done

confirm "5단계: $best read_only 끄기 (ProxySQL은 read_only를 보고 자동으로 따라감)"
. "$OPS_DIR/open-writes.sh" "$best"
for i in $(seq 1 10); do
  w=$(pq "SELECT hostname FROM runtime_mysql_servers WHERE hostgroup_id=$WRITER_HG AND status='ONLINE'")
  [ "$w" = "$best" ] && break
  sleep 0.5
done
log "    ProxySQL writer = ${w:-?}"
log "failover 끝: $old → $best ($(elapsed)초). 기존 Primary를 다시 붙이려면: ./dbctl rejoin $old"
