# InfraLab | 물리 서버 3대로 구축한 온프레미스 운영 환경

Ubuntu 설치부터 북마크 서비스 **Linkding** 배포, 장애 탐지, 별도 서버 복원까지 직접 구축하고 운영한 개인 프로젝트입니다. 서비스에 문제가 생겼을 때 어디에서 요청이 실패했는지, 복원한 데이터가 사용자에게도 보이는지 확인했습니다.

| 실험 | 직접 확인한 결과 |
|---|---|
| 구성 관리 | 리팩토링 후 물리 서버 3대의 기본 구성과 Docker 적용에서 `changed=0`. 변경이 있었던 앱과 모니터링 구성도 두 번째 적용에서 `changed=0` |
| 장애 주입 | Linkding만 중지해 HTTP 502를 재현했습니다. 두 훈련 모두 재기동 요청 후 9초에 로컬 200, 32초에 200과 Docker `healthy`를 함께 확인했습니다. |
| 독립 복원 | 기존 암호화 백업으로 별도 서버의 새 볼륨에 복원했습니다. SQLite 2개 검사, 북마크 3/3 대조, Nginx 경유 HTTP 200까지 재실행에 **44초**가 걸렸습니다. |

[Notion 포트폴리오](https://broadleaf-warlock-b8d.notion.site/InfraLab-437be0f6cc3a818ebd43f1f7cc6a247d) · [실환경 검증 보고서](docs/VALIDATION.md) · [장애 대응](docs/VALIDATION.md#incident) · [격리 복원](docs/VALIDATION.md#restore)

## 시스템 아키텍처

![사용자 요청, 관리 서버의 HTTP 검사, 별도 서버 복원 경로](docs/images/architecture.png)

운영 서버 N4020은 SSH 터널을 통한 사용자 요청과 N150의 상태 검사 요청을 구분합니다. N150은 모니터링과 암호화 백업 보관을 담당합니다. 복원 훈련에는 운영 볼륨을 공유하지 않는 6650H를 사용합니다.

## 기술 스택과 배포 순서

| 역할 | 사용 기술 |
|---|---|
| 설치·구성 관리 | WSL2, Python, Jinja2, Ubuntu Server 24.04 Autoinstall, Ansible |
| 서비스 운영 | Docker Compose, Nginx, Linkding, SQLite |
| 관측·알림 | Prometheus, Node Exporter, Blackbox Exporter, Grafana, Alertmanager, ntfy |
| 백업·복원 | Bash, tar, age, SHA-256, SSH, Python sqlite3 |

반복 설치에서 장비가 뒤바뀌는 실수를 줄이기 위해 [예제 인벤토리](ansible/inventory/hosts.example.yml)와 같은 구조를 설치와 구성 관리에 함께 사용했습니다.

1. **WSL2**에서 [Python·Jinja2 렌더러](provisioning/autoinstall/render.py)가 호스트명과 유선 MAC 중복을 검사합니다. 선택한 설정이 모두 스키마와 정책 검사를 통과해야 Ubuntu Autoinstall 파일을 씁니다.
2. USB로 Ubuntu Server 24.04를 설치합니다. 유선 장치는 MAC으로 선택하고 주소는 DHCP 예약으로 받습니다. [Ansible 기본 구성](ansible/site.yml)은 한 대씩 OS·호스트명·MAC·IP를 대조한 후 적용합니다.
3. 세 서버에 [Docker](ansible/docker.yml)를 설치합니다. **N4020**에서 [Nginx](ansible/nginx.yml)를 먼저 준비하고 같은 네트워크에 [Linkding](ansible/linkding.yml)을 연결합니다. Compose 프로젝트를 분리해 앱만 중지해도 프록시 응답을 관측할 수 있습니다. [사용자 경로](ansible/compose/nginx/default.conf.j2)는 루프백과 SSH 터널을 사용하고 N150에는 별도 상태 검사 경로를 허용했습니다.
4. N4020에 [Node Exporter](ansible/node_exporter.yml)를 배포하고 N150에서 [Prometheus](ansible/prometheus.yml)로 모니터링 네트워크를 먼저 만듭니다. 최초 구성에서는 `--skip-tags blackbox_verify,alertmanager_verify`로 아직 설치하지 않은 두 서비스의 검증을 건너뜁니다.
5. 같은 네트워크에 [Blackbox Exporter](ansible/blackbox_exporter.yml)와 [Alertmanager](ansible/alertmanager.yml)를 배포합니다. Prometheus 플레이북을 태그 생략 없이 다시 실행해 HTTP 검사와 알림 대상 등록·수집을 확인하고 [Grafana](ansible/grafana.yml)에서 지표를 조회합니다.

[설치·배포 흐름도](docs/images/provisioning.png)

## 모니터링과 복원 절차

- **장애 판단** · [경보 규칙](ansible/roles/prometheus/files/alerts.yml)은 Blackbox 수집 성공과 HTTP 검사 실패가 1분간 이어지면 경보를 발동합니다. [Alertmanager](ansible/roles/alertmanager/templates/alertmanager.yml.j2)가 ntfy로 발동과 해제를 보냅니다. [수집과 알림 흐름도](docs/images/monitoring.png)
- **백업** · [백업 플레이북](ansible/linkding-backup.yml)의 기본 모드는 서비스 중지 없이 점검합니다. 중지 백업은 별도 승인이 필요합니다. [백업 스크립트](runbooks/linkding-backup.sh)가 복구 타이머를 준비하고 Linkding을 중지한 뒤 볼륨을 묶어 age로 암호화합니다.
- **격리 복원** · [복호화 및 전송](ansible/linkding-restore.yml) → [기동 전 검증](ansible/linkding-verify.yml) → [격리 서비스 기동](ansible/linkding-start-restore.yml) 순서입니다. 개인키는 WSL에 두고 6650H의 새 볼륨에 복원합니다. [복원 흐름도](docs/images/recovery.png)

## 로컬 실행 방법

Linux 또는 WSL의 격리된 Python 환경을 사용합니다. 검토 환경은 Python 3.12입니다. 아래 준비 명령은 패키지 저장소 접근이 필요합니다. 이미 준비된 환경에서는 설치 단계를 생략할 수 있습니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r ansible/requirements.txt -r provisioning/autoinstall/requirements.txt yamllint
ansible-galaxy collection install -r ansible/collections/requirements.yml
```

저장소 루트에서 예제 대상과 구문을 확인합니다. 이 명령들은 서버에 접속하지 않습니다.

```bash
ansible-inventory -i ansible/inventory/hosts.example.yml --graph
ansible-playbook -i ansible/inventory/hosts.example.yml ansible/site.yml --limit n4020 --syntax-check
git ls-files -z -- '*.yml' '*.yaml' | xargs -0 yamllint -s -c .yamllint
python provisioning/autoinstall/render.py --help
```

[예제 인벤토리](ansible/inventory/hosts.example.yml)의 주소와 MAC은 문서용입니다. 실제 인벤토리와 인증정보는 저장소 밖에서 관리합니다. Alertmanager는 제어 노드의 비공개 ntfy JSON 입력이 필요합니다. 설치 설정 검사에는 별도의 호환 Subiquity 스키마가 필요합니다. 설치 템플릿은 가장 큰 SSD를 선택하므로 실제 설치 전 대상 디스크를 따로 확인해야 합니다.

## 실행 시 주의사항

- **배포 대상** · Ansible의 `--limit`으로 실행 대상을 좁혀도 위임 태스크는 다른 호스트에서 실행될 수 있습니다. 배포 전에 인벤토리의 호스트 별칭, 위임 대상과 기존 Docker 네트워크를 확인합니다.
- **백업과 복원** · 운영자가 중지 백업과 격리 복원을 각각 승인합니다. 제어 노드에는 `age`와 `age-keygen`, 운영 서버에는 `age`가 필요합니다.
- **복원 기준값** · 복원 절차는 훈련에 사용한 백업을 지정합니다. 다른 백업을 사용할 때는 암호문과 아카이브의 해시·크기, Linkding 이미지 ID, 북마크 대조 기준을 해당 백업에 맞춰야 합니다.

## 향후 개선 방향

- **자동 장애조치** · 대기 서버로 트래픽을 전환할 조건과 원래 서버로 복귀할 절차를 정하고 장애 훈련으로 검증합니다.
- **모니터링 이중화** · N150과 독립된 위치에서 서비스와 관리 서버를 함께 감시해 관리 서버 장애 시에도 알림을 받을 수 있도록 합니다.
- **복구 목표 수립** · 허용 가능한 서비스 중단 시간(RTO)과 데이터 손실 허용 시간(RPO)을 정하고, 장애 발생부터 사용자 요청이 성공할 때까지 걸린 시간과 복원된 데이터의 최신 시점을 각각 대조합니다.
