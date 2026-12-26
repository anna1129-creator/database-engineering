# Primary 장애 대응 절차 (runbook)

`./dbctl failover`는 아래 0~5단계를 순서대로 실행하고, 단계마다 Enter를 기다립니다(`--yes`를 주면 멈추지 않음). 스크립트는 [`ops/failover.sh`](../ops/failover.sh)입니다. 아래 SQL은 스크립트가 실제로 보내는 문장이고, 수동으로 같은 작업을 할 때도 이 순서를 따릅니다.

예시: 기존 Primary = `mysql-1`, 후보 = `mysql-2`, 나머지 = `mysql-3`.

> 자동 전환(Orchestrator)이 켜져 있으면 Primary에 장애가 났을 때 Orchestrator가 이 절차를 먼저 실행합니다. 수동 절차를 직접 보려면 먼저 `docker compose stop orchestrator`를 실행합니다.

## 왜 이 순서인가

- **차단(0단계)을 승격보다 먼저** 합니다. 새 Primary의 read_only를 끄기 전에 기존 Primary로 가는 경로가 끊겨 있어야, 두 노드가 동시에 쓰기를 받는 구간이 생기지 않습니다.
- **semi-sync source를 켠 뒤(3단계), 나머지 Secondary를 붙이고(4단계), 그다음 read_only를 끕니다(5단계).** semi-sync timeout이 24시간이라, ack할 Secondary가 없는 상태에서 read_only를 끄면 첫 커밋부터 멈추기 때문입니다.

## 0단계: 장애 확인과 기존 Primary 차단

```sql
-- mysql-2, mysql-3: Primary를 못 보고 있는지 확인 (한 곳만 보고 판단하지 않음)
SHOW REPLICA STATUS\G      -- Replica_IO_Running: Connecting, Last_IO_Error: … mysql-1 …

-- ProxySQL 관리 포트(6032): 기존 Primary로 가는 경로를 끊음
SAVE MYSQL SERVERS FROM RUNTIME;
UPDATE mysql_servers SET status = 'OFFLINE_HARD' WHERE hostname = 'mysql-1';
LOAD MYSQL SERVERS TO RUNTIME;
SAVE MYSQL SERVERS TO DISK;        -- ProxySQL이 재시작돼도 차단이 남도록 디스크에도 저장

-- mysql-1에 접속되면 (반쯤 살아 있는 경우)
SET GLOBAL super_read_only = ON;
```

mysql-1에 접속되지 않는데 컨테이너는 살아 있거나(네트워크 분리), 접속은 되지만 `SET GLOBAL super_read_only = ON`이 잠금을 기다리다 1205 오류로 실패하면 mysql-1을 강제 종료합니다(STONITH). 스크립트는 Docker 권한이 없어 이 단계를 하지 않으므로 직접 실행합니다.

```bash
./dbctl kill mysql-1
```

semi-sync timeout이 24시간이라, 분리된 mysql-1의 커밋은 ack를 기다리며 멈춰 있습니다. 이 커밋이 잠금을 잡고 있어서 `super_read_only` 설정이 실패합니다. 이때 semi-sync를 꺼서 멈춘 커밋을 풀면 그 커밋과 뒤따르는 쓰기가 mysql-1에서만 확정되므로, semi-sync는 끄지 않습니다 ([results.md](results.md) 3장).

**다음으로 넘어가는 조건**: ProxySQL `runtime_mysql_servers`에서 mysql-1이 ONLINE이 아님. mysql-1에 접속되면 `@@super_read_only = 1`, 잠그지 못했으면 mysql-1 컨테이너가 멈춰 있음.

## 1단계: 가장 앞선 Secondary 고르기

```sql
-- mysql-2, mysql-3 각각
SELECT @@GLOBAL.gtid_executed;                                              -- 적용한 것
SELECT RECEIVED_TRANSACTION_SET FROM performance_schema.replication_connection_status;  -- 받은 것
```

노드마다 `all = executed ∪ received`를 만들고, 다른 노드의 `all`을 모두 포함하는 노드를 고릅니다.

```sql
SELECT GTID_SUBSET('<mysql-3의 all>', '<mysql-2의 all>');   -- 1이면 mysql-2가 같거나 앞섬
```

`executed`만 비교하면 relay log에만 있는 커밋을 놓쳐 유실이 생깁니다. 두 노드가 서로 다른 트랜잭션을 가지면(양쪽 모두 0) 멈추고 분석합니다.

**다음으로 넘어가는 조건**: 후보가 정해짐.

## 2단계: 후보의 남은 relay log 적용

```sql
-- mysql-2
SELECT WAIT_FOR_EXECUTED_GTID_SET('<mysql-2의 received>', 20);   -- 0 = 모두 적용
```

이 단계 동안 후보를 재시작하지 않습니다. `relay_log_recovery=ON`이라 재시작하면 아직 적용하지 않은 relay log를 버립니다.

**다음으로 넘어가는 조건**: 0 반환. 시간이 초과되면 SQL 스레드 상태가 `Replica has read all relay log`인지 확인합니다 (마지막 트랜잭션을 다 받지 못한 경우).

## 3단계: 승격 (read_only는 아직 켠 채)

```sql
-- mysql-2
STOP REPLICA;
RESET REPLICA ALL;                                 -- 기존 Primary 접속 정보 삭제 → 재시작해도 mysql-1에 붙지 않음
SET GLOBAL rpl_semi_sync_source_enabled = ON;      -- read_only라 기다릴 커밋이 아직 없음
```

**다음으로 넘어가는 조건**: `SHOW REPLICA STATUS`가 빈 결과, `@@super_read_only = 1`.

## 4단계: 나머지 Secondary를 새 Primary에 붙이기

```sql
-- mysql-3
STOP REPLICA;
CHANGE REPLICATION SOURCE TO
  SOURCE_HOST = 'mysql-2', SOURCE_PORT = 3306,
  SOURCE_USER = 'repl', SOURCE_PASSWORD = '…',
  SOURCE_AUTO_POSITION = 1, SOURCE_SSL = 1,
  SOURCE_CONNECT_RETRY = 5, SOURCE_RETRY_COUNT = 8640,
  SOURCE_HEARTBEAT_PERIOD = 2;
START REPLICA;
```

**다음으로 넘어가는 조건**
- mysql-3: `Replica_IO_Running = Yes`, `Replica_SQL_Running = Yes`
- mysql-3에만 있는 트랜잭션 없음: `SELECT GTID_SUBTRACT('<mysql-3 executed>', '<mysql-2 executed>')` = 빈 값

## 5단계: read_only 끄기와 경로 전환

```sql
-- mysql-2 (ops/open-writes.sh)
SHOW GLOBAL STATUS LIKE 'Rpl_semi_sync_source_clients';   -- 1 이상일 때만 진행
SET GLOBAL super_read_only = OFF;
SET GLOBAL read_only = OFF;
```

ProxySQL은 1초마다 `read_only`를 확인해 mysql-2를 쓰기 그룹(HG10)으로 옮깁니다. 따로 바꿀 것은 없습니다.

**완료 확인**: `./dbctl verify` → `RESULT PASS`, `ProxySQL writer(HG10) = mysql-2`.

## 6단계: 기존 Primary 다시 붙이기 (`./dbctl rejoin mysql-1`)

1. `mysql-1`을 기동합니다. 설정 파일의 `read_only=ON`과 PERSIST로 설정한 `super_read_only=ON` 때문에 읽기 전용으로 올라옵니다. 둘 중 하나라도 0이면 즉시 잠그고 멈춥니다.
2. 새 Primary에 없는 트랜잭션을 찾습니다.
   ```sql
   SELECT GTID_SUBTRACT('<mysql-1 executed>', '<mysql-2 executed>');
   ```
3. 빈 값이면 4단계와 같은 `CHANGE REPLICATION SOURCE TO … SOURCE_HOST='mysql-2'`로 붙이고, ProxySQL에 reader로 되돌립니다. 이 변경도 디스크에 저장합니다.
4. 값이 있으면([architecture.md](architecture.md) 5장 표의 ②~④ 구간에서 죽은 경우) 그대로 붙이지 않습니다. GTID를 `results/errant-*.txt`에 남기고, CLONE으로 새 Primary를 통째로 복사합니다.
   ```sql
   SET GLOBAL super_read_only = OFF;
   SET GLOBAL clone_valid_donor_list = 'mysql-2:3306';
   CLONE INSTANCE FROM 'clone'@'mysql-2':3306 IDENTIFIED BY '…' REQUIRE SSL;
   ```
   `super_read_only`가 켜져 있으면 CLONE이 `ERROR 1290`으로 거부되므로 GLOBAL로만 끕니다. PERSIST로 저장한 값은 ON으로 남아 있어 다시 기동하면 `super_read_only=1`로 올라옵니다.

   CLONE이 끝나면 mysqld가 스스로 내려갑니다(컨테이너 안에 mysqld를 다시 띄워 줄 프로세스가 없음). `dbctl`이 컨테이너가 멈추기를 기다렸다가 다시 띄우고, 아래 문장을 실행한 뒤 3번을 이어서 진행합니다.
   ```sql
   SET PERSIST super_read_only = ON;
   ```
   MySQL 8.4.13에서는 CLONE 뒤에도 PERSIST 값(`mysqld-auto.cnf`)이 남아 있어 이미 `super_read_only=1`로 올라왔습니다. 이 문장은 그 값이 없어졌을 때를 대비해 다시 저장합니다.
