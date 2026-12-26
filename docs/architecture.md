# 아키텍처 설명서

이 문서는 저장소의 구성이 **왜 이렇게 되어 있는지**를 설명합니다. 실행 방법은 [README](../README.md), 장애 대응 순서는 [runbook-failover.md](runbook-failover.md), 측정 결과는 [results.md](results.md)에 있습니다.

## 1. 요구사항과 구현

| 요구사항 | 구현 | 확인 방법 |
|---|---|---|
| Primary + Secondary(N) | MySQL 8.4.13 컨테이너 3대 (Primary 1대, Secondary 2대) | `./dbctl status` |
| Replication | GTID auto-position + semi-sync (AFTER_SYNC, 1대 ack) | `./dbctl verify` |
| 외부 접근 | ProxySQL 6033(쓰기, 쓴 직후 읽기) / 6034(읽기) | README 4장 |
| Primary 장애 시 Secondary 승격 절차 | `./dbctl failover` (0~5단계), [runbook](runbook-failover.md) | `docker compose stop orchestrator` → `./dbctl kill mysql-1` → `./dbctl failover` |
| 데이터 유실 최소화와 남는 유실 | 5장과 6장, 유실 예측 실험 | `./dbctl lab --quick` |
| (추가) 자동 전환 | Orchestrator 4.32.1 + hook | `./dbctl kill <Primary>` 후 관찰 |
| (추가) 읽기 부하분산 | ProxySQL reader hostgroup, 지연이 5초를 넘으면 제외 | README 4장 |
| (추가) 모니터링 | Prometheus + mysqld_exporter + Grafana, 알림 규칙 | README 7장 |

## 2. 구성도

```mermaid
flowchart LR
  C["앱, mysql 클라이언트"]
  subgraph NET["docker network dbnet 172.30.0.0/24"]
    PX["ProxySQL 3.1.14<br/>6033 쓰기, 6034 읽기, 6032 관리"]
    M1[("mysql-1<br/>Primary")]
    M2[("mysql-2<br/>Secondary")]
    M3[("mysql-3<br/>Secondary")]
    ORC["Orchestrator<br/>상태 확인, 자동 전환"]
    MON["mysqld_exporter ×3 → Prometheus → Grafana"]
  end
  C -->|"6033 / 6034"| PX
  PX -->|"HG10 writer"| M1
  PX -->|"HG20 reader"| M2
  PX -->|"HG20 reader"| M3
  M1 ==>|"binlog → relay log"| M2
  M1 ==>|"binlog → relay log"| M3
  M2 -.->|"semi-sync ACK"| M1
  M3 -.->|"semi-sync ACK"| M1
  ORC --> M1
  ORC --> M2
  ORC --> M3
  MON --> M1
  MON --> M2
  MON --> M3
```

| 컨테이너 | 이미지 | 메모리 상한 | 역할 |
|---|---|---|---|
| mysql-1, 2, 3 | `mysql:8.4.13-oraclelinux9` | 768MiB | DB. 세 대 모두 같은 설정 파일을 쓰고, 역할은 실행 중에 정합니다 |
| proxysql | `proxysql/proxysql:3.1.14` | 384MiB | 외부 접속 입구, Primary 추적, 읽기 분산 |
| orchestrator | `mysql-ha-tools:local` (직접 빌드) | 192MiB | Primary 장애 감지와 자동 전환 |
| exporter-1, 2, 3 | `prom/mysqld-exporter:v0.21.0` | 각 64MiB | MySQL 지표 수집 |
| prometheus | `prom/prometheus:v3.17.0` | 256MiB | 지표 저장, 알림 규칙 평가 |
| grafana | `grafana/grafana:13.4.0` | 512MiB | 대시보드 |
| tools (필요할 때만) | `mysql-ha-tools:local` | 256MiB | 운영 스크립트(`ops/`) 실행, 유실 측정 |

운영 스크립트는 호스트가 아니라 `tools` 컨테이너 안에서 실행됩니다. 채점 환경(Linux, macOS)마다 bash, sed, date 버전이 달라 생기는 문제를 피하고, Orchestrator의 hook도 같은 스크립트를 쓰게 하기 위해서입니다. 호스트의 `dbctl`은 `.env` 준비, 시작 전 검사(설정 파일 권한, 포트), `docker` 명령 실행만 합니다.

## 3. 결정과 트레이드오프

| 결정 | 선택 | 이유 | 트레이드오프 |
|---|---|---|---|
| DB | MySQL 8.4 LTS | 과제의 추가 요건이 MySQL 모니터링을 요구하고, 2032년까지 지원되는 LTS입니다 | 8.4에서 `SHOW SLAVE STATUS` 같은 예전 문법이 없어져 도구 버전을 가려야 했습니다 |
| 이미지 | `8.4.13-oraclelinux9` 태그로 고정 | 채점자와 같은 이미지를 쓰고, amd64와 arm64를 모두 제공합니다 | 패치가 나오면 직접 올려야 합니다 |
| 구성 도구 | Docker Compose | 채점자 준비물이 Docker 하나이고, 장애 재현(`docker kill`)이 쉽습니다 | 호스트가 1대라 장애 도메인이 하나입니다 (6장) |
| Secondary 수 | 2대 | 1대가 고장 나도 남은 1대가 ack해서 semi-sync 보호가 이어지는 최소 수입니다 | 메모리 |
| semi-sync timeout | 24시간 (`86400000`ms) | ack 응답을 받지 못했을 때 async로 떨어져 유실 구간이 생기는 것을 막습니다 | Secondary 2대가 동시에 응답하지 않으면 쓰기가 멈춥니다 (알림으로 확인) |
| 프록시 | ProxySQL | `read_only`를 1초마다 확인해 Primary를 스스로 따라가고, 복제 지연이 큰 Secondary를 읽기에서 뺍니다 | 설정 항목이 많습니다 |
| 자동 전환 | Orchestrator (2026년부터 ProxySQL이 유지보수) | 토폴로지 인식, relay log 적용 전 승격 금지, hook | 1대로 운영하면 Orchestrator 자체가 단일 장애점입니다. 꺼져도 DB와 복제는 영향이 없습니다 |
| ProxySQL 장애 대비 | 1대 + 재시작 정책 `restart: on-failure` | 외부 접속의 유일한 입구라, 프로세스가 죽으면 Docker가 바로 다시 띄우게 했습니다. 강제 종료 시험에서 쓰기 중단 시간은 2.6 ~ 7.78초, 유실은 0건이었습니다 | 다시 뜨는 동안 쓰기와 읽기가 모두 멈춥니다. 운영에서는 여러 대를 두고 앞에 로드밸런서를 둡니다 |
| MySQL 재시작 정책 | 두지 않음 | 장애가 난 노드가 저절로 다시 뜨지 않게 해서, `rejoin`이 errant를 확인한 뒤에만 다시 붙입니다. 전환 중에 후보 Secondary가 재시작되면 `relay_log_recovery`가 아직 적용하지 않은 relay log를 버리는데, 그런 재시작도 생기지 않습니다 | 프로세스가 죽은 Secondary도 사람이 다시 띄워야 합니다 |
| DNS 조회 시간 | MySQL, Orchestrator, 운영 스크립트 컨테이너에 `dns_opt: ["timeout:1", "attempts:1"]` | 없어진 컨테이너 이름을 DNS로 조회하면 16.0초 뒤에 실패했고, 그동안 Secondary의 `STOP REPLICA`가 끝나지 않아 전환이 기다렸습니다. 2.0초로 줄이자 자동 전환의 쓰기 중단 시간이 14.75 ~ 26.2초(10회)에서 11.02 ~ 12.41초(3회)가 되었습니다 | DNS가 1초 안에 답하지 않으면 다시 묻지 않고 실패합니다. 이때 복제는 5초 뒤에 다시 접속합니다 |
| 메모리 상한 | 컨테이너마다 `mem_limit` | 한 컨테이너가 다른 컨테이너의 몫까지 쓰지 못하게 합니다. Grafana는 256MiB에서 상한에 걸려 swap을 쓰며 CPU를 245% 써서 512MiB로 올렸습니다 | 상한 합계(3,840MiB)가 WSL 메모리(3,816MiB)보다 조금 커서, 모든 컨테이너가 동시에 상한까지 쓰는 경우는 막지 못합니다 |

## 4. 복제 설정과 이유

모든 노드가 같은 [`mysql/conf.d/replication.cnf`](../mysql/conf.d/replication.cnf)를 씁니다. 노드마다 다른 값은 `server_id`와 `report_host`뿐이고, compose의 `command`로 넘깁니다.

| 설정 | 값 | 이 값이 막는 장애 |
|---|---|---|
| `gtid_mode`, `enforce_gtid_consistency` | ON | 전환 때 "어디부터 받을지"를 binlog 파일과 위치 대신 GTID 집합으로 정합니다. 위치 계산 실수로 생기는 중복이나 누락이 없고, 한 노드에만 있는 트랜잭션(errant)을 `GTID_SUBTRACT`로 찾을 수 있습니다 |
| `log_bin`, `log_replica_updates` | ON | Secondary도 받은 변경을 자기 binlog에 씁니다. 승격되면 남은 Secondary가 그 binlog에서 이어서 받습니다 |
| `sync_binlog`, `innodb_flush_log_at_trx_commit` | 1, 1 | 커밋마다 binlog와 redo log를 디스크에 씁니다. 프로세스가 죽어도 OK를 준 커밋은 남고, 재기동 때 InnoDB와 binlog가 일치합니다 |
| `relay_log_recovery` | ON | Secondary가 비정상 종료되면 반쯤 쓰인 relay log를 버리고 Primary에서 다시 받습니다. 단, Primary가 없는 상태에서 후보 Secondary를 재시작하면 아직 적용하지 않은 relay log도 버리므로, 전환 중에는 후보를 재시작하지 않습니다 |
| `replica_preserve_commit_order`, `replica_parallel_workers` | ON, 4 | 병렬로 적용해도 Primary의 커밋 순서를 지킵니다. 전환 시점의 Secondary 상태가 Primary의 어느 과거 시점과 정확히 같습니다 |
| `replica_net_timeout` + `SOURCE_HEARTBEAT_PERIOD` | 10초 + 2초 | 네트워크만 끊겨 종료 신호가 오지 않아도 10초 안에 Primary 상실을 알아챕니다 (기본 60초). 5초로 줄이면 오래 끊긴 경우의 쓰기 중단 시간은 6.1초 줄었지만, 8초가 안 되는 끊김에도 자동 전환이 일어났습니다 ([results.md](results.md) 4장) |
| `read_only` (설정 파일) | ON | **어느 노드든 재시작하면 read_only=ON으로 올라옵니다.** 재시작한 기존 Primary가 쓰기를 받는 split-brain을 막습니다 |
| `super_read_only` (`SET PERSIST`) | ON | 관리자 계정의 실수 쓰기까지 막아 Secondary에 errant GTID가 생기지 않게 합니다. 설정 파일이 아니라 PERSIST로 둔 이유는 이미지의 첫 초기화 단계에서 계정을 만들어야 하기 때문입니다 |
| read_only 끄기 | `SET GLOBAL read_only=OFF` (PERSIST 아님) | 현재 Primary 한 대만, `ops/open-writes.sh` 한 곳에서만 끕니다. semi-sync Secondary가 0대면 끄지 않습니다 |
| `rpl_semi_sync_source_wait_point` | AFTER_SYNC | binlog를 디스크에 쓴 뒤, 엔진 커밋 전에 ack 응답을 기다립니다. OK를 받은 커밋은 반드시 Secondary 1대 이상의 relay log에 있고, ack 전에는 다른 세션도 그 데이터를 보지 못합니다 |
| `rpl_semi_sync_source_wait_for_replica_count` | 1 | 2대 중 1대만 ack하면 됩니다. 1대가 죽어도 쓰기가 계속됩니다 |
| `rpl_semi_sync_source_timeout` | 86400000 (24시간) | 기본값 10초면 Secondary가 잠깐 늦을 때 async로 떨어져 유실 구간이 생깁니다 |
| `CHANGE REPLICATION SOURCE TO … SOURCE_SSL=1` | 1 | 8.4 기본 인증(`caching_sha2_password`)을 통과하고 복제 데이터를 암호화합니다 |
| `SOURCE_AUTO_POSITION` | 1 | 전환 뒤 다시 연결할 때 빠진 GTID만 받습니다 |

## 5. 커밋 한 건의 여정과 장애 시점

```mermaid
sequenceDiagram
  participant C as 클라이언트
  participant P as Primary
  participant S as Secondary (2대)
  C->>P: COMMIT
  Note over P: ① redo log prepare (fsync)
  Note over P: ② binlog 쓰기 + fsync, GTID 부여
  P->>S: ③ binlog 이벤트 전송
  Note over S: ④ relay log 기록
  S-->>P: ⑤ ACK (1대면 충분)
  Note over P: ⑥ InnoDB commit → 다른 세션에 보임
  P-->>C: ⑦ OK
  Note over S: ⑧ SQL 스레드가 적용
```

| 장애 시점 | 새 Primary에 | 클라이언트가 받은 것 | 결과 |
|---|---|---|---|
| ② 전 | 없음 | 오류 | 롤백. 유실이 아니라 재시도 대상입니다 |
| ②~④ | 없음 | 오류 | 기존 Primary 디스크에만 남습니다 (errant). 기존 Primary를 그대로 다시 붙이면 안 되고, `rejoin`이 찾아서 CLONE으로 재구축합니다 |
| ④~⑦ | 있음 | 오류 또는 응답 없음 | **데이터는 있는데 클라이언트는 실패로 압니다 (in-doubt).** 재시도할 때 중복이 생기지 않도록 고유 키로 멱등하게 재시도해야 합니다 |
| ⑦ 뒤 | 있음 | OK | 유실 없음. 단, relay log를 기준으로 **가장 앞선 Secondary를 고르고, 남은 relay log를 다 적용한 뒤 승격**해야 합니다 (failover 1, 2단계) |

## 6. 유실을 줄인 설계와, 그래도 유실이 생기는 경우

| 상황 | 유실 | 이유 | 이 저장소에서 줄인 방법 |
|---|---|---|---|
| Primary에만 장애 (semi-sync 정상) | **없음** (OK를 받은 커밋 기준) | ⑦ 전에 Secondary relay log 도착이 보장됩니다 | AFTER_SYNC, 가장 앞선 Secondary 선택, relay log 적용 뒤 승격. 쓰는 중 전환 18회와 유실 실험 semi-sync 9회 모두 유실 0건 ([results.md](results.md)) |
| semi-sync가 async로 떨어진 뒤 Primary 장애 | **있음** | timeout 뒤에는 Primary 혼자 커밋을 확정합니다 | timeout 24시간, Secondary 2대, `Rpl_semi_sync_source_status`와 `no_tx` 알림 |
| async로 운영 중 Primary 호스트 장애 | **있음** (대략 *초당 성공한 쓰기 × 커밋이 아직 Primary에 머무는 시간*) | Secondary에 도착하기 전의 커밋이 사라집니다 | semi-sync 사용. 유실 예측 실험에서 지연 1000ms일 때 64 ~ 264건을 잃었고, 측정값이 예측(λ×D)의 0.67 ~ 1.23배 안에 들었습니다 |
| Primary와 ack한 Secondary가 같이 디스크를 잃음 | **있음** | ack한 Secondary에만 있던 커밋이 사라집니다 | 이 저장소는 PC 한 대라 막지 못합니다. 운영에서는 장애 도메인(호스트, 랙, AZ) 분리, binlog 원격 보관, `wait_for_replica_count=2`로 줄입니다 |
| 네트워크 분리로 기존 Primary가 계속 쓰기를 받음 | timeout이 짧으면 **있음** (split-brain) | 기존 Primary 쪽에서 확정된 커밋이 새 Primary 쪽에 없습니다 | 승격보다 차단을 먼저 (ProxySQL `OFFLINE_HARD`, 접속되면 `super_read_only`), 24시간 timeout으로 기존 Primary 쪽 커밋이 ack 대기에서 멈춤, DB 포트는 127.0.0.1에만 열기. 분리 시험에서 timeout 1초는 기존 Primary에 직접 접속한 앱의 쓰기 7,267 ~ 9,613건을 잃었고(3회), 24시간은 0건이었습니다(2회) |
| 멈춘 기존 Primary의 semi-sync를 꺼서 커밋을 풂 | **있음** | 멈춰 있던 커밋과 그 뒤의 쓰기가 기존 Primary에서만 확정됩니다 (분리 시험에서 1,301건) | 풀지 않고 강제 종료(STONITH)합니다 ([runbook](runbook-failover.md) 0단계) |
| ProxySQL 재시작으로 차단이 풀림 | **있음** | 차단을 메모리에만 적용하면, 재시작한 ProxySQL이 디스크의 설정을 읽어 기존 Primary를 다시 writer로 씁니다 (분리 시험 57회에서 327건) | `ops/fence.sh`가 `SAVE MYSQL SERVERS TO DISK`까지 실행합니다. 고친 뒤 5회는 재시작한 뒤에도 쓰기가 모두 새 Primary로 갔습니다 |
| 잘못된 DELETE가 그대로 복제됨 | **있음** | 복제는 백업이 아닙니다 | 이 저장소 범위 밖입니다. 백업 + binlog 시점 복구, 지연 Secondary로 대응합니다 |
| 덜 앞선 Secondary를 승격 | **있음** | relay log에만 있는 커밋을 놓칩니다 | `executed ∪ received`로 비교 (failover 1단계), Orchestrator `DelayMasterPromotionIfSQLThreadNotUpToDate` |

## 7. 전환과 쓰기 차단

- 수동: [runbook-failover.md](runbook-failover.md). 0단계 차단 → 1단계 후보 선택 → 2단계 relay log 적용 → 3단계 승격 → 4단계 나머지 Secondary 재연결 → 5단계 read_only 끄기 순서입니다.
- 자동: Orchestrator가 장애를 감지하면 `PreFailoverProcesses`로 `ops fence`(0단계)를 실행합니다. 후보 선택과 relay log 대기는 Orchestrator가 직접 하고, 그다음 `PostMasterFailoverProcesses`로 `ops promote`(3~5단계)를 실행합니다. `ApplyMySQLPromotionAfterMasterFailover=false`로 두어, read_only는 semi-sync 연결을 확인한 스크립트만 끕니다.
- 강제 종료(STONITH): 자동 전환의 차단은 ProxySQL 경로와 `super_read_only`까지입니다. 컨테이너를 강제 종료하려면 Docker 권한이 필요한데, 이 권한을 Orchestrator 컨테이너에 주지 않았습니다. 그래서 분리가 풀린 뒤 기존 Primary가 read_only=0인 채로 남으면(분리 시험 6회 모두) `WritableNodeCountNotOne` 알림을 보고 사람이 `./dbctl kill`로 강제 종료합니다.
- 측정: 쓰는 중에 Primary를 강제 종료했을 때 쓰기 중단 시간은 자동 전환이 DNS 옵션을 넣기 전 14.75 ~ 26.2초(10회), 넣은 뒤 11.02 ~ 12.41초(3회)였습니다. 수동 전환은 넣기 전 15.93 ~ 35.25초(4회), 넣은 뒤 13.8초(1회)였습니다 ([results.md](results.md#2-장애-전환-시험-dbctl-failover-test)).
- 다시 붙이기: `./dbctl rejoin <노드>`는 노드가 `read_only`로 올라온 것을 확인합니다. 그다음 `GTID_SUBTRACT(기존 노드, 새 Primary)`가 비어 있으면 그대로 Secondary로 붙이고, 아니면 CLONE으로 새 Primary를 통째로 복사합니다.

## 8. 보안

| 항목 | 설정 |
|---|---|
| 외부에 여는 포트 | ProxySQL 6033, 6034만 (`PUBLIC_BIND`). DB와 관리 화면은 127.0.0.1 |
| root | `root@localhost`만 존재 (`MYSQL_ROOT_HOST=localhost`). 원격 root 없음 |
| 계정 | `admin`(운영 스크립트), `repl`(복제), `app`(앱, appdb DML만), `monitor`(조회), `orc`(Orchestrator), `clone`(BACKUP_ADMIN). 모두 컨테이너 대역 `172.30.0.128/25`에서만 접속할 수 있어서, 호스트의 공개 포트(게이트웨이 .1에서 들어옴)로는 로그인할 수 없습니다 |
| 비밀번호 | `.env` (git에 올리지 않음). `./dbctl up`이 비어 있는 비밀번호를 무작위 32자로 채웁니다. 스크립트는 비밀번호를 명령행 인자가 아니라 `MYSQL_PWD` 환경변수로 넘깁니다 |

## 9. 모니터링과 알림 기준

Prometheus가 mysqld_exporter 3대(노드마다 1대)와 ProxySQL 내장 exporter(6070)를 5초마다 수집합니다. 알림 규칙은 [`monitoring/alerts.yml`](../monitoring/alerts.yml)에 있고, Grafana에는 대시보드 하나가 자동으로 등록됩니다.

| 알림 | 조건 | 지속 | 등급 | 이유 |
|---|---|---|---|---|
| MySQLDown | `mysql_up == 0` | 15초 | critical | 노드 상실 |
| WritableNodeCountNotOne | `read_only == 0`인 노드 수 ≠ 1 | 10초 | critical | 0대면 쓰기 불가, 2대 이상이면 split-brain 위험입니다. 분리 시험에서는 분리를 풀고 10.6 ~ 15.5초 뒤 firing 상태가 되었습니다 |
| ReplicaThreadStopped | Secondary의 IO 또는 SQL 스레드 멈춤 | 30초 | critical | 복제가 멈추면 그 노드는 전환 후보도 못 되고, 유실도 막지 못합니다 |
| ReplicationLagHigh | `Seconds_Behind_Source > 5` | 1분 | warning | ProxySQL이 읽기에서 빼는 기준과 같은 값입니다 |
| ReplicationLagCritical | `Seconds_Behind_Source > 30` | 2분 | critical | 전환할 때 relay log 적용 시간(RTO)이 길어집니다 |
| SemiSyncOff | Primary의 semi-sync 상태 OFF | 즉시 | critical | async로 떨어지면 유실 구간이 생깁니다 |
| SemiSyncNoClients | Primary에 붙은 semi-sync Secondary 0대 | 10초 | critical | timeout이 24시간이라 다음 커밋부터 멈춥니다 |
| SemiSyncNoAckCommits | 5분 동안 `Rpl_semi_sync_source_no_tx` 증가 | 즉시 | warning | ack 없이 확정된 커밋이 생겼습니다 |
| ConnectionsHigh | 연결 수 / `max_connections` > 0.8 | 5분 | warning | 연결이 고갈되기 전에 경고합니다 |
