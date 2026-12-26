# mysql-ha-compose

MySQL 8.4 Primary 1대와 Secondary 2대를 Docker Compose로 띄우고, 복제, 외부 접속, 장애 전환, 유실 측정을 각각 명령 하나로 확인할 수 있게 만든 저장소입니다.

![ProxySQL로 쓰는 중에 Primary를 강제 종료 → Orchestrator 자동 전환 → 유실 0 확인 → 기존 Primary의 errant를 찾아 CLONE으로 다시 만듦 → verify PASS](docs/demo.gif)

*`./dbctl failover-test`를 실제로 실행한 화면입니다 (1.5배속, 기다리는 구간은 줄였습니다).*

**빠르게 확인하기** (저장소 폴더 안에서 실행합니다. 준비물은 [1. 준비물](#1-준비물)에 있습니다)

```bash
./dbctl up              # 띄우고 복제까지 확인 (RESULT PASS가 나오면 성공)
./dbctl failover-test   # 쓰는 중에 Primary 강제 종료 → 자동 전환 → 유실 확인
./dbctl down            # 컨테이너와 볼륨을 모두 지움
```

처음 실행할 때는 이미지(약 4GB)를 받느라 몇 분 더 걸립니다. 이 PC에서 이미지를 받아 둔 상태로는 `./dbctl up`이 2분 안팎, `./dbctl failover-test`가 1분 30초 안팎 걸렸습니다. 압축 파일로 받은 경우와 Windows에서 실행하는 방법은 [2. 빠른 시작](#2-빠른-시작)에 있습니다.

## 핵심 내용

**"semi-sync라서 유실이 없다"를 글로 설명하는 대신, 유실 건수를 먼저 계산하고 Primary를 실제로 강제 종료해 예측이 맞는지 확인했습니다.**

async 복제에서 Primary가 통째로 사라지면 잃는 커밋 수는 *초당 성공한 쓰기 λ × 커밋이 아직 전송되지 못하고 Primary에 머무는 시간 D*로 예측할 수 있습니다(리틀의 법칙, L = λW). 성공한 쓰기는 클라이언트가 OK를 받은 쓰기입니다. Primary에서 Secondary로 가는 경로에만 지연을 주입하고, 쓰기가 진행되는 중에 Primary의 네트워크를 끊고 프로세스를 강제 종료했습니다. 그다음 성공한 쓰기 중 가장 앞선 Secondary에 없는 건수를 셌습니다.

| 모드 | Primary → Secondary 지연 D | 초당 성공한 쓰기 λ | 예측 λ×D | 측정 유실 (3회) | 커밋 p50 |
|---|---|---|---|---|---|
| async | 0ms | 74.6 ~ 150.2 | 0 | **0, 0, 0** | 44 ~ 89ms |
| async | 300ms | 101.0 ~ 203.6 | 56.2, 61.1, 30.3 | **41, 57, 34** | 37 ~ 39ms |
| async | 1000ms | 52.2 ~ 238.4 | 238.4, 52.2, 104.0 | **264, 64, 70** | 32 ~ 148ms |
| semi-sync | 0, 300, 1000ms | 8.0 ~ 189.2 | 0 | **9회 모두 0** | 36 ~ 200ms, 약 350ms, 약 1,050ms |

- async 유실은 λ×D로 예측할 수 있었습니다 (측정/예측 비율 0.67 ~ 1.23, 1000ms 3회 합계는 예측 394.6건, 측정 398건).
- semi-sync는 유실이 없었고, 대신 주입한 지연만큼 커밋 지연이 늘었습니다.
- `Seconds_Behind_Source`는 async 9회에서 유실이 0건이든 264건이든 4 ~ 7초여서 유실 위험을 보여 주지 못했습니다.

**전환 시간(RTO)도 단계별로 나눠 측정했습니다.** 모든 컨테이너 로그의 시각을 한 줄로 맞춰 보니, 남은 Secondary가 없어진 Primary의 컨테이너 이름을 DNS로 조회하느라 한 번에 약 8초씩 멈추는 구간이 가장 길었습니다. MySQL 컨테이너에 DNS 옵션(`dns_opt`)을 넣어, 자동 전환의 쓰기 중단 시간을 14.75 ~ 26.2초(10회)에서 11.02 ~ 12.41초(3회)로 줄였습니다.

자세한 방법과 해석은 [docs/results.md](docs/results.md)에 있습니다.

## 구성

```mermaid
flowchart LR
  C["앱, mysql 클라이언트"] -->|"6033 쓰기 / 6034 읽기"| PX["ProxySQL"]
  PX --> M1[("mysql-1 Primary")]
  PX --> M2[("mysql-2 Secondary")]
  PX --> M3[("mysql-3 Secondary")]
  M1 ==>|"GTID, semi-sync"| M2
  M1 ==>|"GTID, semi-sync"| M3
  ORC["Orchestrator"] -.->|"상태 확인, 자동 전환"| M1
  MON["Prometheus, Grafana"] -.-> M1
```

| 요구사항 | 구현 |
|---|---|
| Primary + Secondary(N) | MySQL 8.4.13 컨테이너 3대 |
| Replication | GTID auto-position, semi-sync AFTER_SYNC (2대 중 1대 ack, timeout 24시간) |
| 외부 접근 | ProxySQL 6033(쓰기), 6034(읽기) |
| 장애 시 승격 절차와 유실 | `./dbctl failover`, [docs/runbook-failover.md](docs/runbook-failover.md), [docs/architecture.md](docs/architecture.md) 5장과 6장 |
| (추가) 자동 전환 | Orchestrator 4.32.1 |
| (추가) 읽기 부하분산 | ProxySQL reader 그룹, 복제 지연이 5초를 넘으면 제외 |
| (추가) 모니터링 | Prometheus, mysqld_exporter, Grafana, 알림 규칙 |

설계 이유와 설정별 설명은 [docs/architecture.md](docs/architecture.md)에 있습니다.

## 1. 준비물

| 항목 | 내용 |
|---|---|
| Docker | Docker Engine 또는 Docker Desktop, Compose v2 (`docker compose version`) |
| 메모리 | Docker에 4GB 이상 |
| CPU | amd64에서 실행해 확인했습니다. 사용하는 이미지 5종(MySQL, ProxySQL, Prometheus, mysqld_exporter, Grafana)은 arm64 이미지도 제공되고, Orchestrator는 CPU에 맞는 바이너리를 받아 빌드합니다 |
| 포트 | 외부: 6033, 6034 / 127.0.0.1: 6032, 13306~13308, 3000, 9090, 3001. 겹치면 `.env`에서 바꿉니다 |

`./dbctl doctor`로 Docker, 포트, 설정 파일 권한을 한 번에 점검할 수 있습니다.

## 2. 빠른 시작

압축 파일로 받은 경우:

```bash
unzip mysql-ha-compose.zip
cd mysql-ha-compose
./dbctl up
```

GitHub에서 받는 경우:

```bash
git clone https://github.com/anna1129-creator/database-engineering.git mysql-ha-compose
cd mysql-ha-compose
./dbctl up
```

- Windows에서는 WSL2 안의 리눅스 폴더(예: `~`)에서 풀고 실행합니다. 내려받은 파일은 `cp /mnt/c/Users/<사용자 이름>/Downloads/mysql-ha-compose.zip ~/`로 옮길 수 있고, `unzip`이 없으면 `sudo apt install unzip`으로 설치합니다. `C:` 드라이브 폴더에서는 모든 파일이 누구나 쓸 수 있는 권한(777)으로 보여 MySQL이 설정 파일을 무시하므로, `./dbctl up`이 시작하기 전에 멈춥니다.
- `Permission denied`가 나오면 `chmod +x dbctl ops/ops`를 실행합니다.
- 문서의 구성도(Mermaid)는 GitHub 화면에서 그림으로 보입니다.

`./dbctl up`이 하는 일:
1. `.env`가 없으면 `.env.example` 파일을 복사하고, 비어 있는 비밀번호를 무작위 32자로 채웁니다.
2. 설정 파일 권한을 확인하고, `.env`에 적힌 포트를 다른 프로그램이 쓰고 있지 않은지 확인합니다. 문제가 있으면 아무것도 띄우지 않고 멈춥니다. 이미 띄운 상태에서 다시 실행할 때는 포트 확인을 건너뜁니다.
3. 도구 이미지(`mysql-ha-tools:local`)를 빌드합니다.
4. MySQL 3대를 띄우고 복제, semi-sync, 계정을 구성합니다.
5. ProxySQL, Orchestrator, 모니터링을 띄우고 `verify`를 실행합니다.
6. 접속 주소와 다음에 실행해 볼 명령을 보여 줍니다.

처음에는 이미지(압축을 푼 크기 약 4GB, 그중 Grafana가 2GB)를 받느라 몇 분 더 걸립니다. 이 PC에서 이미지를 받아 둔 상태로 새 폴더에서 세 번 측정한 시간은 `./dbctl up` 93 ~ 143초였고, 이어서 Primary 강제 종료 → `failover --yes` → `verify` → `rejoin mysql-1` → `verify`까지 합계 2분 43초 ~ 3분 53초였습니다. `verify`가 아래처럼 `RESULT PASS`로 끝나면 성공이고, 그 아래에 접속 주소와 다음에 실행해 볼 명령이 나옵니다.

```
PASS Primary 1대 (read_only=0): mysql-1
PASS mysql-2 IO=Yes SQL=Yes source=mysql-1 lag=0s super_read_only=1
PASS mysql-3 IO=Yes SQL=Yes source=mysql-1 lag=0s super_read_only=1
PASS semi-sync status=ON clients=2 timeout=86400000ms
PASS mysql-1에 100행 쓰기 → 모든 Secondary에 100행
PASS mysql-2 errant GTID 없음
PASS mysql-3 errant GTID 없음
PASS gtid_executed 모든 노드 같음: …
PASS ProxySQL writer(HG10) = mysql-1
PASS ProxySQL reader(HG20) ONLINE = mysql-2,mysql-3
RESULT PASS
```

## 3. 복제 확인

```bash
./dbctl verify     # 위와 같은 PASS/FAIL 목록
./dbctl status     # 노드별 read_only, 복제 상태, GTID, ProxySQL 라우팅
```

## 4. 접속

앱 계정 비밀번호는 `.env`의 `APP_PASSWORD`입니다.

```bash
# 쓰기 (현재 Primary로 감)
mysql -h 127.0.0.1 -P 6033 -u app -p appdb -e "INSERT INTO demo (msg) VALUES ('hello'); SELECT @@hostname"

# 읽기 (Secondary 2대로 나뉘어 감, 복제 지연이 5초를 넘는 노드는 빠짐)
mysql -h 127.0.0.1 -P 6034 -u app -p appdb -e "SELECT @@hostname, COUNT(*) FROM demo"
```

PC에 mysql 클라이언트가 없으면 MySQL 이미지 안의 클라이언트로 같은 포트에 접속합니다.

```bash
docker run --rm -it --add-host=host.docker.internal:host-gateway mysql:8.4.13-oraclelinux9 \
  mysql -h host.docker.internal -P 6033 -u app -p appdb
```

다른 PC에서 접속할 때는 `127.0.0.1` 대신 이 PC의 주소를 씁니다(6033과 6034만 열려 있습니다). 노드에 관리자 계정으로 직접 들어가려면 `./dbctl sql mysql-1`을 씁니다.

## 5. 장애 전환

### 수동 전환

```bash
docker compose stop orchestrator   # 자동 전환을 끄고 수동 절차를 직접 봅니다
./dbctl kill mysql-1               # Primary 강제 종료
./dbctl failover                   # 0~5단계를 단계마다 확인하며 실행 (--yes를 주면 멈추지 않음)
./dbctl verify
```

### 기존 Primary 다시 붙이기 (rejoin)

```bash
./dbctl rejoin mysql-1
```

새 Primary에 없는 트랜잭션이 기존 Primary에 있으면 그대로 붙이지 않고 CLONE으로 재구축합니다.

### 자동 전환

```bash
docker compose start orchestrator
./dbctl kill <현재 Primary>        # Orchestrator가 감지 → 차단 → 승격 → read_only 끄기
./dbctl status
```

### 쓰는 중에 전환하고 유실 확인하기

```bash
./dbctl failover-test              # 자동 전환
./dbctl failover-test --manual     # 수동 전환
```

ProxySQL 6033으로 스레드 4개가 쓰는 중에 Primary를 강제 종료하고, 전환이 끝난 뒤 성공한 쓰기가 새 Primary에 모두 있는지 확인합니다. 끝나면 기존 Primary를 Secondary로 다시 붙이고 `verify`까지 실행합니다.

측정 결과 (이 PC, 18회):

| 방식 | DNS 옵션 | 횟수 | 유실 | 쓰기 중단 시간 |
|---|---|---|---|---|
| 자동 (Orchestrator) | 없음 | 10 | **모두 0** | 14.75 ~ 26.2초 |
| 자동 (Orchestrator) | 있음 | 3 | **모두 0** | 11.02 ~ 12.41초 |
| 수동 (`./dbctl failover-test --manual`) | 없음 | 4 | **모두 0** | 15.93 ~ 35.25초 |
| 수동 (`./dbctl failover-test --manual`) | 있음 | 1 | **0** | 13.8초 |

in-doubt는 클라이언트가 오류를 받아 커밋됐는지 알 수 없는 쓰기입니다. 회마다 4 ~ 12건이 생겼고, 그중 0 ~ 4건은 실제로 커밋되어 있었습니다. 18회 중 14회는 기존 Primary에 Secondary로 보내지 못한 트랜잭션(errant 1 ~ 4건)이 남았고, `rejoin`이 기록을 남긴 뒤 CLONE으로 다시 만들었습니다. 회차별 값과 DNS 옵션을 넣은 이유는 [docs/results.md](docs/results.md#2-장애-전환-시험-dbctl-failover-test)에 있습니다.

### 네트워크 분리, 짧은 끊김, ProxySQL 장애 시험

```bash
./dbctl partition-test                          # 쓰는 중에 Primary를 네트워크에서 분리 (semi-sync timeout 24시간)
./dbctl partition-test --semi-timeout-ms 1000   # timeout 1초와 비교
./dbctl blip-test --seconds 7                   # Primary 네트워크를 7초 동안 끊었다가 다시 연결
./dbctl blip-test --seconds 7 --net-timeout 5   # replica_net_timeout을 5초로 바꿔 비교 (끝나면 되돌림)
./dbctl proxysql-crash-test                     # ProxySQL을 강제 종료하고 재시작 정책으로 복구
```

- **분리**: timeout이 1초면 분리된 기존 Primary가 직접 접속한 앱의 쓰기를 계속 받아, OK를 받은 쓰기 중 7,267 ~ 9,613건(3회)이 새 Primary에 없었습니다. 24시간이면 0건(2회)이었고, 대신 멈춘 커밋 때문에 기존 Primary를 잠글 수 없어 강제 종료했습니다.
- **짧은 끊김**: `replica_net_timeout`을 5초로 줄이면 오래 끊긴 경우의 쓰기 중단 시간이 6.1초 줄었지만, 8초가 안 되는 끊김에도 자동 전환이 일어나서 10초로 두었습니다.
- **ProxySQL 장애**: 재시작 정책으로 쓰기 중단 시간 2.6 ~ 7.78초(3회), 유실 0건이었습니다. 차단(`OFFLINE_HARD`)은 ProxySQL이 재시작해도 남도록 디스크에도 저장합니다.

시험이 끝나면 필요할 때 기존 Primary를 다시 붙이고 `verify`까지 실행합니다. 자세한 내용은 [docs/results.md](docs/results.md) 3 ~ 5장에 있습니다.

## 6. 유실 예측 실험

```bash
./dbctl lab --quick    # 지연 300ms로 async, semi-sync 각 1회
./dbctl lab            # 지연 0, 300, 1000ms × 3회 × 2모드 = 18회
```

실험 중에는 Orchestrator를 중지합니다. 결과는 `results/lab/`에 JSON으로, 표는 `results/lab/table.md`에 남습니다. 위 표를 만든 이 PC의 원본은 [docs/data/](docs/data/)에 있습니다.

## 7. 모니터링

| 화면 | 주소 |
|---|---|
| Grafana | http://127.0.0.1:3001 (admin / `.env`의 `GRAFANA_ADMIN_PASSWORD`) |
| Prometheus 알림 | http://127.0.0.1:9090/alerts |
| Orchestrator | http://127.0.0.1:3000 |

Grafana 첫 화면에 `MySQL HA` 대시보드가 자동으로 열립니다. 노드 역할, read_only=0 노드 수, 복제 스레드, 지연, semi-sync, 쿼리, 연결 수, ProxySQL 서버 상태를 한 화면에서 볼 수 있습니다. 알림 기준은 [docs/architecture.md](docs/architecture.md) 9장에 있습니다.

알림이 실제로 뜨는지 확인하려면 Secondary 한 대의 복제를 멈춥니다. 이 PC에서는 37초 뒤 `ReplicaThreadStopped` 알림이 firing 상태가 되었고, 복제를 다시 시작하자 사라졌습니다.

```bash
./dbctl sql mysql-3 -e "STOP REPLICA"      # 30초 넘게 멈추면 firing
./dbctl sql mysql-3 -e "START REPLICA"
```

## 8. 정리

```bash
./dbctl down    # 컨테이너와 볼륨을 모두 지웁니다 (완전 초기화)
```

## 9. 문제 해결

| 증상 | 원인과 해결 |
|---|---|
| `이미 사용 중인 포트`로 멈춤, `port is already allocated` | 다른 프로그램이 포트를 쓰고 있습니다. 메시지에 나온 `.env` 항목의 포트를 다른 번호로 바꿉니다 |
| `설정 파일을 누구나 쓸 수 있어서`로 멈춤 | Windows 폴더(`C:` 드라이브 등)에 풀어 모든 파일이 777로 보이는 경우입니다. WSL 안의 리눅스 폴더(예: `~`)에 다시 풀어서 실행합니다. 리눅스나 macOS라면 `chmod o-w mysql/conf.d/*.cnf`로도 됩니다 |
| `Pool overlaps with other one on this address space` | 172.30.0.0/24가 VPN 등과 겹칩니다. `.env`의 `DB_SUBNET`, `DB_IP_RANGE`, `DB_GATEWAY`, `DB_ACCOUNT_HOST`를 함께 바꿉니다 |
| 설정을 바꿨는데 반영되지 않음 | MySQL 초기화는 빈 볼륨에서만 실행됩니다. `./dbctl down` 후 `./dbctl up` |
| `docker compose`가 없음 | Compose v2가 필요합니다 (`docker-compose` v1은 지원하지 않습니다) |
| 쓰기가 멈춤 | Secondary 2대가 모두 ack하지 못하면 semi-sync timeout(24시간) 동안 커밋이 기다립니다. `./dbctl status`로 Secondary를 확인합니다 |
| WSL에서 한동안 터미널을 모두 닫았더니 컨테이너가 모두 꺼짐 | WSL이 사용하지 않는 배포판을 멈추기 때문입니다. `./dbctl up`을 다시 실행하면 모든 노드가 read_only로 올라온 상태에서 복제 맨 위 노드의 read_only를 다시 끄고 `verify`까지 실행합니다. PC를 재시작한 뒤에도 같습니다 |
