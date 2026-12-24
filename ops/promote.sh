node=${1:?usage: promote <node>}

log "promote $node: 복제 끊기 (RESET REPLICA ALL)"
q "$node" "STOP REPLICA; RESET REPLICA ALL"

for n in $(others "$node"); do
  alive "$n" || continue
  src=$(replica_field "$n" Source_Host)
  if [ -n "$src" ] && [ "$src" != "$node" ]; then
    log "promote $node: ${n}의 Source를 다시 연결 ($src → $node)"
    change_source "$n" "$node"
    log "promote $node: ${n} 다시 연결 끝"
  fi
done

. "$OPS_DIR/open-writes.sh" "$node"
