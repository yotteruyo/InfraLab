#!/usr/bin/env bash
# N4020 전용. 표준 출력은 시험 암호문 또는 완성된 파일 경로만 전달한다.
set -euo pipefail
umask 077
export TZ=Asia/Seoul
mode=${1:-probe}
recipient=${2:?missing age recipient}
expected=${3:?missing image ID}
approval=${4:-}
app=infralab-linkding-linkding-1
vol=infralab-linkding_linkding_data
unit=infralab-linkding-backup-rescue
url=http://127.0.0.1:8080/linkding/health

# 타이머보다 먼저 백업 판정을 끝내고 기동 요청 시간을 확보한다.
rescue_seconds=180
archive_deadline=120
archive_seconds=45
kill_grace=5
recovery_started=0

fail() { echo "$*" >&2; exit 1; }
log() { printf '%s %s\n' "$(date '+%F %T %Z')" "$*" >&2 || :; }
bounded() { timeout -k 2 6 "$@"; }
inspect() { bounded docker inspect -f "$1" "$id"; }
users() { bounded docker ps --no-trunc --filter "volume=$vol" --format '{{.ID}}'; }
state_of_app() { inspect '{{.State.Status}}:{{.State.ExitCode}}:{{.State.FinishedAt}}'; }

ready() {
  local health code
  health=$(inspect '{{.State.Health.Status}}') || return 1
  [[ $health == healthy ]] || return 1
  code=$(curl --noproxy '*' -sS --max-time 4 -o /dev/null -w '%{http_code}' "$url") || return 1
  [[ $code == 200 ]]
}

# 자식의 마운트 네임스페이스에서만 /mnt를 덮는다. 자식 종료 시 마운트도 사라진다.
read_volume() {
  timeout -k "$kill_grace" "$archive_seconds" unshare --mount --propagation private \
    bash -euo pipefail -c '
      mount -o bind,ro "$1" /mnt
      options=$(findmnt -n -M /mnt -o VFS-OPTIONS)
      [[ ,$options, == *,ro,* ]] || exit 1
      for file in db.sqlite3 tasks.sqlite3 secretkey.txt; do
        path=/mnt/$file
        [[ -f $path && ! -L $path && -s $path ]] || {
          echo "Invalid data file: $file" >&2
          exit 1
        }
      done
      if [[ $3 == archive ]]; then
        tar -C /mnt -cf - . | age -r "$2"
      fi
    ' volume-reader "$src" "$recipient" "$1"
}

preflight() {
  local image mount_info active
  [[ $mode == probe || $mode == cold ]] || fail 'Unknown mode'
  [[ $mode != cold || $approval == STOP_LINKDING ]] || fail 'Missing stop approval'
  [[ $(hostname -s) == infra-prod-01 && $EUID == 0 ]] || fail 'Wrong host or user'
  [[ $recipient =~ ^age1[a-z0-9]{58}$ ]] || fail 'Invalid recipient'
  exec 9>/run/lock/infralab-linkding-backup.lock
  flock -n 9 || fail 'Backup already running'
  id=$(bounded docker inspect -f '{{.Id}}' "$app")
  image=$(inspect '{{.Image}}')
  [[ $image == "$expected" ]] || fail 'Image differs from baseline'
  mount_info=$(inspect '{{range .Mounts}}{{if eq .Destination "/etc/linkding/data"}}{{.Type}}:{{.Name}}{{end}}{{end}}')
  active=$(users)
  [[ $mount_info == "volume:$vol" && $active == "$id" ]] || fail 'Unexpected volume or users'
  src=$(bounded docker volume inspect -f '{{.Mountpoint}}' "$vol")
  [[ $src == "/var/lib/docker/volumes/$vol/_data" ]] || fail 'Review Docker data root'
  read_volume check
  ready || fail 'Baseline check failed'
}

recover() {
  local until_time
  recovery_started=1
  log START_REQUEST
  timeout -k 2 15 docker start "$id" >/dev/null || return 1
  until_time=$((SECONDS + 60))
  while (( SECONDS < until_time )); do
    if ready; then
      log RECOVERED
      bounded systemctl stop "$unit.timer" || { log TIMER_STOP_FAILED; return 1; }
      log TIMER_STOPPED
      return 0
    fi
    sleep 2
  done
  return 1
}

on_failure() {
  trap - EXIT
  trap ':' HUP INT TERM
  log "Backup aborted: $dir"
  # 정상 경로에서 이미 복구를 시도했다면 같은 대기 루프를 반복하지 않는다.
  if (( recovery_started )); then
    log 'Check Linkding and rescue timer now'
  else
    recover || log 'RECOVERY NOT VERIFIED: inspect Linkding and timer now'
  fi
  exit 1
}

cold_backup() {
  local started state after active
  dir=$(mktemp -d /var/backups/linkding-XXXXXXXX)
  partial=$dir/data.partial
  started=$SECONDS
  bounded systemd-run --unit="$unit" --on-active="${rescue_seconds}s" --timer-property=AccuracySec=1s \
    /usr/bin/docker start "$id" >&2
  if ! bounded systemctl is-active --quiet "$unit.timer" || (( SECONDS - started >= 20 )); then
    bounded systemctl stop "$unit.timer" || log TIMER_STOP_FAILED
    fail 'Timer inactive or delayed: check rescue timer before retry'
  fi
  trap on_failure EXIT
  trap 'exit 1' HUP INT TERM
  log STOP_REQUEST
  timeout -k 2 30 docker stop --timeout 20 "$id" >/dev/null
  state=$(state_of_app)
  [[ $state == exited:0:* ]] || fail 'Unclean shutdown'
  active=$(users)
  [[ -z $active ]] || fail 'Volume in use'

  # 암호화 45초 + 종료 유예 5초 + 사후 조회 두 번(각 6+2초)을 남긴다.
  (( SECONDS - started + archive_seconds + kill_grace + 16 < archive_deadline )) ||
    fail 'Insufficient archive time'
  log ARCHIVE_START
  read_volume archive >"$partial"
  [[ -s $partial ]] || fail 'Empty archive'
  active=$(users)
  after=$(state_of_app)
  [[ -z $active && $after == "$state" ]] || fail 'Container or volume state changed'
  (( SECONDS - started < archive_deadline )) || fail 'Archive deadline exceeded'
  log ARCHIVE_END
  recover || fail 'Check service and rescue timer'
  trap - EXIT HUP INT TERM
  mv "$partial" "$dir/data.tar.age"
  printf '%s\n' "$dir/data.tar.age"
}

main() {
  preflight
  if [[ $mode == probe ]]; then
    printf '%s' infralab-n4020-probe | bounded age -a -r "$recipient"
    return 0
  fi
  cold_backup
}

main
