sed "s|@ORC_PASSWORD@|${ORC_PASSWORD}|g" "$OPS_DIR/orchestrator.conf.json.tmpl" > /tmp/orchestrator.conf.json
touch /tmp/recovery.log

(
  for i in $(seq 1 60); do
    curl -fsS http://127.0.0.1:3000/api/status >/dev/null 2>&1 && break
    sleep 1
  done
  for n in $NODES; do
    curl -fsS "http://127.0.0.1:3000/api/discover/$n/3306" >/dev/null 2>&1 || true
  done
  log "orchestrator: $NODES 등록 요청" >> /tmp/recovery.log
) &

tail -F /tmp/recovery.log &

cd /usr/local/orchestrator
exec ./orchestrator --config=/tmp/orchestrator.conf.json http
