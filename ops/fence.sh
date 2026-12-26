node=${1:?usage: fence <node>}
log "fence $node: 시작"

if pq "SAVE MYSQL SERVERS FROM RUNTIME;
       UPDATE mysql_servers SET status='OFFLINE_HARD' WHERE hostname='$node';
       LOAD MYSQL SERVERS TO RUNTIME;
       SAVE MYSQL SERVERS TO DISK;"; then
  log "fence $node: ProxySQL에서 OFFLINE_HARD로 바꿈 (이 노드로 가는 경로를 끊고, ProxySQL이 재시작돼도 남도록 디스크에도 저장)"
else
  log "fence $node: ProxySQL 관리 포트 접속 실패 — ProxySQL의 read_only 확인에 맡김"
fi

if alive "$node"; then
  q "$node" "SET GLOBAL super_read_only = ON" && log "fence $node: 접속됨 → super_read_only=ON"
else
  log "fence $node: 접속 안 됨 (죽었거나 분리됨)"
fi
