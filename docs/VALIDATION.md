# InfraLab 기술 검증 보고서

2026년 12월 14~15일 물리 서버 3대에서 수행한 구성 관리, 장애 주입, 독립 복원 결과입니다. 시각은 한국 표준시(KST)로 통일했습니다. 아래의 첫 성공은 보존된 로그에서 확인한 첫 응답입니다.

## 배포 재적용

| 검증 구간 | 확인한 결과 |
|---|---|
| 로컬 검사 | 예제 인벤토리 그래프, 플레이북 13개 구문 검사, YAML 40개 엄격 검사 통과 |
| 12월 15일 실환경 일괄 실행 | SSH부터 백업 전송 검사까지 13단계 통과, 2분 18초. 장애 주입과 실제 볼륨 복원은 별도 실행 |
| 기본 구성·Docker | 3대 모두 재적용 시 변경 0건 |
| 앱·관측 구성 | 첫 적용에서 Linkding 1건, Prometheus 4건, Grafana 3건 변경. 같은 배포를 반복했을 때 N4020과 N150 모두 변경·실패·연결 불가 0건 |

이 결과는 해당 입력과 기존 환경에서 확인했습니다. 새 장비에서 전체 설치를 반복한 시간은 측정하지 않았습니다.

<a id="incident"></a>

## HTTP 장애 주입과 복구

N4020의 Nginx를 실행한 채 Linkding 컨테이너만 중지한 뒤 같은 컨테이너를 재기동했습니다. 첫 훈련에서는 중단 전 로컬 HTTP 200과 Docker `healthy`를 확인하고 180초 뒤 기동할 예비 타이머를 예약했습니다. 타이머가 직접 복구했는지는 확인되지 않았습니다.

로컬 curl은 루프백 8080, N150의 Blackbox는 LAN 8081에서 같은 `/linkding/health`를 요청했습니다. [HTTP 모듈](../ansible/roles/blackbox_exporter/files/blackbox.yml)은 리다이렉트를 따라가지 않고 200만 성공으로 판정합니다.

![수집은 성공했지만 HTTP 502와 probe_success 0을 기록한 Prometheus 화면](images/01-http-502.png)

**첫 훈련** · Prometheus가 Blackbox 결과를 수집했으므로 `up=1`이지만 실제 요청은 502로 실패해 `probe_success=0`입니다. [경보 규칙](../ansible/roles/prometheus/files/alerts.yml)은 같은 대상에서 이 조건이 1분 이상 지속되면 `HttpProbeFailed`를 발동합니다. 수집 자체가 실패하면 `BlackboxScrapeFailed`로 구분합니다. 시계열이 사라진 경우에는 `up == 0`만으로 검출을 보장하지 않습니다.

| 관측 항목 | 12월 14일 첫 훈련 | 12월 15일 재시험 |
|---|---|---|
| 중단 요청 | 20:59:04 | 19:20:17 |
| 이름 해석 실패와 502 | 20:59:05 | 19:20:19 |
| 재기동 요청 기준 시각 | 21:01:20 | 19:22:34 |
| 로컬 첫 200 | 21:01:29 (+9초) | 19:22:43 (+9초) |
| N150 첫 200 | 21:01:33 (+13초) | 19:22:56 (+22초) |
| 로컬 200과 Docker healthy 동시 확인 | 21:01:52 (+32초) | 19:23:06 (+32초) |

- **원인 구분** · Nginx 오류 로그에서 앱 중지 중에는 대상 이름 해석이 실패했습니다. 재기동 직후에는 주소를 찾았지만 TCP 연결이 거부됐습니다. 두 경우 모두 502였습니다.
- **관측 주기** · 첫 훈련에서 N150의 두 번째 200은 21:01:48이었습니다. 재시험에서는 재기동 7초 뒤 502, 22초 뒤 200을 받았습니다. 원격 관측에는 15초 검사 주기가 반영됩니다. 이 수치를 평균 복구 시간이나 성능 변화로 해석하지 않습니다.
- **경보 해제** · [응답 복귀 화면](images/06-http-200.png)에는 200과 firing이 함께 보입니다. 두 조회가 동시에 실행됐다는 근거는 없습니다. 이후 [규칙 비활성](images/07-inactive.png)과 [ntfy 발동·해제](images/09-notifications.png)를 확인했습니다. 웹은 분 단위로 표시되며 단말 수신 시각과 재시험의 알림 수신 여부는 미확인입니다.

<a id="restore"></a>

## 암호화 백업과 독립 복원

SQLite 파일과 변경 로그를 같은 시점에 보존하기 위해 앱을 정상 종료하고 전체 볼륨을 백업했습니다. **33초**는 12월 15일 첫 백업 중 운영 앱 중단 요청(01:55:42)부터 로컬 200과 healthy 확인(01:56:15)까지의 로그 간격입니다. 실제 외부 요청 실패 시간은 측정하지 않았습니다.

| 검사 | 결과 |
|---|---|
| age 암호문 | 338,200바이트. N4020·N150·WSL의 SHA-256 일치 |
| 복호화한 tar | 9개 항목, 337,920바이트. WSL과 6650H의 송수신 해시 일치 |
| 기동 전 DB 사본 | SQLite 2개 무결성 검사 통과, 선언된 외래키 위반 0건 |
| 첫 복원 후 조회 | 운영과 같은 Linkding 1.47.0 이미지 확인, 프록시 HTTP 200, SSH 터널에서 북마크 3/3 일치 |

첫 DB 검사 시 SSH 공개 키 인증이 실패해 검사를 시작하지 못했습니다. 재실행과 기동 직전 검사는 통과했으나 최초 인증 실패 원인은 미확정입니다. 앱 기동 시 DB가 변경될 수 있어 사본을 먼저 검사했습니다.

```text
db.sqlite3     integrity=ok foreign_keys=ok
tasks.sqlite3  integrity=ok foreign_keys=ok
RESTORE_SQLITE_OK
```

[검사 코드](../runbooks/verify-linkding-db.py)는 SQLite의 `integrity_check` 결과가 ok인지, `foreign_key_check`가 위반 행을 반환하는지 검사합니다. 별도로 북마크와 태그 연결을 SQL로 읽어 대조했습니다. 다음은 웹 본문과도 일치한 훈련용 데이터입니다.

| 제목 | URL | 태그 |
|---|---|---|
| InfraLab Backup Test 01 | https://www.kernel.org | linux |
| InfraLab Backup Test 02 | https://www.docker.com | docker |
| InfraLab Backup Test 03 | https://prometheus.io | monitoring |

[운영 목록](images/12-before.png)과 [복원 목록](images/13-restored.png)은 제목과 태그를 보여줍니다. URL은 SQL과 웹 본문에서 별도로 확인했습니다.

**격리 범위** · 첫 훈련에서 복원 앱의 기본 IPv4 경로가 없었고 운영·관리 주소 및 문서용 주소에 대한 UDP 경로 선택이 실패했습니다. 데이터그램은 전송하지 않았습니다. WSL에서 복원 서버의 LAN 포트 18080 연결은 거부됐고 SSH 터널로는 조회했습니다. IPv6와 모든 외부 경로는 검사하지 않았습니다. 복원 후 운영 서버와 관리 서버에서 확인한 HTTP 200은 개별 점검 시점의 결과입니다.

### 새 볼륨 재시험

기존 백업의 전송을 먼저 확인하고 이전 훈련 환경을 정리했습니다. 최초 명령은 인자 해석 단계에서 중단됐습니다. 수정 후 새 볼륨으로 복원해 SQL 북마크 3/3, Nginx 경유 HTTP 200과 최종 `ok=28 changed=11 failed=0 unreachable=0 ignored=0`을 확인했습니다.

**44초**는 성공한 복원 명령 시작부터 종료까지이며 sudo 비밀번호 입력을 포함합니다. 사전 검사·이전 환경 정리·오류 수정·웹 로그인·운영 전환은 제외했습니다. 새 백업 생성, 웹 목록 대조, 외부 통신 차단 시험은 반복하지 않았습니다. 첫 백업의 33초와 합산하지 않으며 전체 복구 시간이나 RTO·RPO 달성을 의미하지 않습니다.

[볼륨 복원 스크립트](../runbooks/restore-linkding-volume.sh)는 기존 볼륨을 거부합니다. 새 볼륨에 추출하고 필수 파일을 확인한 뒤에만 볼륨 밖에 UUID에 대응하는 완료 디렉터리를 만듭니다. [기동 전 DB 검사](../runbooks/verify-linkding-db.py)는 볼륨의 UUID와 완료 표시, 소유자와 권한을 대조합니다. 이전 실행의 볼륨을 새 복원 결과로 오인하는 일을 줄이기 위한 절차입니다.

실환경에서는 정상 복원과 양쪽 임시 파일 정리를 확인했습니다. 완료 표시 위조·누락, 한쪽 정리 실패 및 통신 단절은 실제 서버에서 재현하지 않았습니다.

## 첫 훈련 화면 색인

주소 등은 회청색으로 가렸습니다. 번호는 식별자이며 시간 순서를 나타내지 않습니다.

| 공개 사본 | 관측한 내용 | 해석 범위 |
|---|---|---|
| [01 · HTTP 502](images/01-http-502.png) | 세 up=1, HTTP 502, probe_success=0, pending=1 | 수집 성공과 요청 실패가 동시에 보임 |
| [02 · PENDING](images/02-pending.png) | HttpProbeFailed 대기 1건, Active Since 54.088s | 최초 대기 시각은 미확정 |
| [03 · Alertmanager](images/03-routing.png) | ntfy 수신 그룹에 n4020·linkding 경보 1건 | 웹 수신은 09에서 확인 |
| [04 · Targets](images/04-targets.png) | 네 수집 대상 그룹이 각각 1/1 UP | 한 시점의 수집 상태 |
| [05 · FIRING](images/05-firing.png) | HTTP 경보 1건 발동, 다른 규칙 2건 비활성 | 1분 지속 조건 표시 |
| [06 · HTTP 200](images/06-http-200.png) | HTTP 200, probe_success=1, firing=1 | 응답 성공과 규칙 해제 사이의 관측 |
| [07 · INACTIVE](images/07-inactive.png) | 세 규칙 모두 비활성 | 규칙 해제 확인 |
| [08 · Alertmanager 해제 후](images/08-clear.png) | 전체 수신자 조회에서 표시된 그룹 없음 | 단말 수신 여부는 알 수 없음 |
| [09 · ntfy 발동과 해제](images/09-notifications.png) | 같은 경보의 FIRING 21:00, RESOLVED 21:02 | 웹 표시가 분 단위이며 위쪽이 최신 |
| [10 · ntfy 발동](images/10-notification.png) | 해제 전 단독 발동 메시지 | 09와 같은 사건 |
| [11 · Grafana](images/11-grafana.png) | Exporter UP, CPU 1.7%, 메모리 13.2%, 루트 디스크 13.1% | 마지막 눈금 20:55로 장애 중 추세 판정 불가 |
| [12 · 백업 전](images/12-before.png) | 로컬 19999에서 제목과 태그 3쌍 확인 | 운영 기준 목록 |
| [13 · 복원 후](images/13-restored.png) | 로컬 18080에서 같은 제목과 태그 및 Edit 확인 | 인증 과정·URL·DB 상태는 화면만으로 판정 불가 |
