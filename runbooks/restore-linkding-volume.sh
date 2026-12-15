#!/usr/bin/env bash
# 6650H에서 Ansible become으로 호출한다. 기존 볼륨은 수정하거나 삭제하지 않는다.
set -euo pipefail
umask 077
fail() { echo "$*" >&2; exit 1; }
inbox=${1:?missing inbox}
volume=infralab-restore_linkding_data
image=sha256:e35cb50e0581178f245125ffaa909c565416c94c9f22ace305a7d234a4345522
tar_bytes=337920
expected=6e5124dc415d6eaedb1dcf6ff59e63a66f3ab23792ef7550bf161122b35f75c5

[[ $EUID == 0 && $(hostname -s) == infra-build-01 && ${2:-} == RESTORE_LINKDING ]] ||
  fail 'Wrong host, user or approval'
[[ $inbox =~ ^/dev/shm/infralab-linkding-[a-zA-Z0-9_-]+$ && -f $inbox && ! -L $inbox ]] ||
  fail 'Invalid inbox'
[[ $(findmnt -n -T /dev/shm -o FSTYPE) == tmpfs ]] || fail 'Expected tmpfs'
exec 9>/run/lock/infralab-linkding-restore.lock
flock -n 9 || fail 'Restore already running'
volumes=$(docker volume ls -q)
if grep -Fxq "$volume" <<<"$volumes"; then
  fail "Existing volume: $volume"
fi
docker run --rm --pull=never --network none --read-only --no-healthcheck \
  --entrypoint /bin/bash "$image" -euc 'command -v stat >/dev/null; tar --version | grep -q "GNU tar"' </dev/null

# 일반 사용자 권한으로 읽고 root 전용 사본의 해시를 확인한 뒤 그 사본만 사용한다.
archive=$(mktemp /dev/shm/infralab-root-XXXXXXXX)
trap 'rm -f -- "$archive"' EXIT
timeout 10 runuser -u infraadmin -- head -c "$((tar_bytes + 1))" -- "$inbox" >"$archive"
[[ $(stat -c %s "$archive") == "$tar_bytes" ]] || fail 'Wrong tar size'
printf '%s  %s\n' "$expected" "$archive" | sha256sum --check --status || fail 'Wrong tar SHA-256'

# 같은 이름의 볼륨이 검사 직후 생겼더라도 이번 실행의 라벨이 없으면 중단한다.
token=$(cat /proc/sys/kernel/random/uuid)
docker volume create --label "infralab.restore=$token" "$volume" >/dev/null
owned=$(docker volume ls -q --filter "label=infralab.restore=$token")
[[ $owned == "$volume" ]] || fail 'Volume ownership mismatch'
users=$(docker ps -aq --filter "volume=$volume")
[[ -z $users ]] || fail 'Volume already attached'

docker run --rm -i --pull=never --network none --read-only --no-healthcheck \
  --mount "type=volume,src=$volume,dst=/restore,volume-nocopy" \
  --entrypoint /bin/bash "$image" -euc '
    cd /restore
    shopt -s nullglob dotglob
    files=(*)
    [[ -z ${files[0]+present} ]] || { echo "Nonempty volume" >&2; exit 1; }
    tar --numeric-owner --keep-old-files -xpf -
    for file in db.sqlite3 tasks.sqlite3 secretkey.txt; do
      [[ -f $file && ! -L $file && -s $file ]] || exit 1
      stat -c "%n bytes=%s uid=%u gid=%g mode=%a" "$file"
    done
  ' <"$archive"
# tar와 필수 파일 검사가 모두 성공한 뒤에만 볼륨 밖에 완료 증거를 남긴다.
mkdir -m 0700 -- "/var/lib/infralab-linkding-restore-$token.complete"
printf 'RESTORE_VOLUME_OK volume=%s\n' "$volume"
