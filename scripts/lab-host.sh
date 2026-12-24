quick=0
failure=host
for arg in "$@"; do
  case "$arg" in
    --quick) quick=1 ;;
    --kill-only) failure=process ;;
  esac
done

if [ "$quick" = "1" ]; then
  delays="300"; runs=1
else
  delays="0 300 1000"; runs=3
fi
modes="async semi"
CHAOS=mysql-ha-chaos

check_docker
mkdir -p results/lab

ip_of() {
  docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(docker compose ps -q "$1")"
}

chaos() {
  docker exec "$CHAOS" sh -c "$1"
}

chaos_start() {
  local pid=$1 delay=$2 cmd s
  shift 2
  docker rm -f "$CHAOS" >/dev/null 2>&1 || true
  rm -f results/chaos-go results/chaos-done
  docker run -d --rm --name "$CHAOS" --network "container:$pid" --cap-add NET_ADMIN \
    -v "$PWD/results:/results" --entrypoint sh mysql-ha-tools:local -c \
    'while [ ! -e /results/chaos-go ]; do sleep 0.01; done; tc qdisc replace dev eth0 root netem loss 100%; date +%s.%N > /results/chaos-done; sleep 600' >/dev/null
  chaos "tc qdisc del dev eth0 root 2>/dev/null; true"
  [ "$delay" -gt 0 ] || return 0
  cmd="tc qdisc add dev eth0 root handle 1: prio bands 4 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0"
  cmd="$cmd && tc qdisc add dev eth0 parent 1:4 handle 40: netem delay ${delay}ms limit 100000"
  for s in "$@"; do
    cmd="$cmd && tc filter add dev eth0 parent 1:0 protocol ip prio 1 u32 match ip dst ${s}/32 flowid 1:4"
  done
  chaos "$cmd"
}

fail_primary() {
  local i=0
  if [ "$failure" = "host" ]; then
    while [ ! -s results/chaos-done ] && [ "$i" -lt 60 ]; do sleep 0.05; i=$((i + 1)); done
  fi
  docker kill -s KILL "$1" >/dev/null
}

if [ "$failure" = "host" ]; then
  say "장애 방식: Primary의 네트워크를 끊어 대기열의 패킷을 버리고 곧바로 프로세스를 강제 종료 (호스트가 통째로 사라진 상황)"
else
  say "장애 방식: 프로세스만 강제 종료 (네트워크 대기열에 있던 패킷은 살아서 도착할 수 있음)"
fi
say "유실 예측 실험: 모드 [$modes] × 지연 [$delays]ms × ${runs}회"
say "실험 중에는 Orchestrator를 중지 (Primary를 강제 종료해도 자동 전환하지 않게)"
docker compose stop orchestrator >/dev/null 2>&1 || true

primary=$(tools primary)
[ -n "$primary" ] || die "Primary를 찾을 수 없음 (./dbctl verify를 먼저 실행)"

for mode in $modes; do
  for delay in $delays; do
    r=1
    while [ "$r" -le "$runs" ]; do
      id=$(tools lab next-id)
      pid=$(docker compose ps -q "$primary")
      sec_ips=""
      for n in $NODES; do [ "$n" != "$primary" ] && sec_ips="$sec_ips $(ip_of "$n")"; done
      chaos_start "$pid" "$delay" $sec_ips
      say "run $id: mode=$mode delay=${delay}ms ($r/$runs) — 쓰는 중 $primary 장애"
      tools lab run --mode "$mode" --delay-ms "$delay" --run-id "$id" --failure "$failure" | while IFS= read -r line; do
        case "$line" in
          KILL-NOW) fail_primary "$pid" ;;
          SUMMARY*) echo "    ${line#SUMMARY }" ;;
          *) echo "    $line" ;;
        esac
      done
      docker rm -f "$CHAOS" >/dev/null 2>&1 || true
      wait_healthy "$primary" >/dev/null 2>&1
      tools lab reset --primary "$primary" >/dev/null
      r=$((r + 1))
    done
  done
done

docker compose start orchestrator >/dev/null 2>&1 || true
say "결과 표 (results/lab/*.json)"
tools lab table | tee results/lab/table.md
