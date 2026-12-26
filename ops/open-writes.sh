node=${1:?usage: open-writes <node> [--allow-async]}
mode=${2:-}

for w in $(writable_nodes); do
  [ "$w" != "$node" ] && die "$w: 이미 read_only=0 → 두 번째 Primary를 만들지 않음 (split-brain 방지)"
done

q "$node" "SET GLOBAL rpl_semi_sync_source_enabled = ON"
clients=0
for i in $(seq 1 20); do
  clients=$(status_var "$node" Rpl_semi_sync_source_clients)
  [ "${clients:-0}" -ge 1 ] && break
  sleep 0.5
done

if [ "${clients:-0}" -lt 1 ]; then
  if [ "$mode" = "--allow-async" ]; then
    log "경고: ${node}에 붙은 semi-sync Secondary가 없음 → async인 채로 read_only를 끔 (유실 구간이 생김)"
    q "$node" "SET GLOBAL rpl_semi_sync_source_enabled = OFF"
  else
    die "$node: semi-sync Secondary 0대 → read_only를 끄지 않음 (그래도 끄려면 --allow-async)"
  fi
fi

q "$node" "SET GLOBAL super_read_only = OFF; SET GLOBAL read_only = OFF"
log "open-writes $node: read_only=0, semi-sync clients=$clients"
