"""WSL에서 소형 백업을 검사하고 전송 시험 또는 복원 시 6650H의 tmpfs로 보낸다."""
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import shlex
import stat
import subprocess
import sys
import tarfile


def check_archive(data):
    required = {"db.sqlite3", "tasks.sqlite3", "secretkey.txt"}
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for entry in archive:
            path = PurePosixPath(entry.name)
            if path.is_absolute() or ".." in path.parts or path in seen:
                sys.exit("Unsafe or duplicate tar path")
            seen.add(path)
            if entry.isdir():
                continue
            if (
                not entry.isfile()
                or entry.size < 0
                or entry.offset_data + entry.size > len(data)
            ):
                sys.exit("Invalid tar entry or incomplete file")
            if str(path) in required and entry.size > 0:
                required.remove(str(path))

    if required:
        sys.exit("Missing or empty: " + ", ".join(sorted(required)))
    print(f"RESTORE_ARCHIVE_OK entries={len(seen)} tar_bytes={len(data)}")
    digest = hashlib.sha256(data).hexdigest()
    print("tar_sha256=" + digest)
    return digest


def send_archive(data, digest, host, inbox):
    # 6650H에서 실행할 코드. SSH 표준입력은 tar 전용으로 비워 둔다.
    receiver = """
import hashlib, os, re, socket, stat, subprocess, sys, tempfile
if socket.gethostname().split('.')[0] != 'infra-build-01' or os.getuid() != 1000:
    sys.exit('Unexpected receiver')
if subprocess.check_output(['findmnt', '-n', '-T', '/dev/shm', '-o', 'FSTYPE']).strip() != b'tmpfs':
    sys.exit('Expected tmpfs')
path = sys.argv[1]
if path:
    if not re.fullmatch(r'/dev/shm/infralab-linkding-[A-Za-z0-9_-]+', path):
        sys.exit('Unexpected inbox path')
    tmp = os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW), 'r+b')
    info = os.fstat(tmp.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
        sys.exit('Expected a private empty inbox')
else:
    tmp = tempfile.TemporaryFile(dir='/dev/shm')
with tmp:
    tmp.write(sys.stdin.buffer.read())
    tmp.seek(0)
    received = tmp.read()
print(len(received), hashlib.sha256(received).hexdigest())
"""
    reply = subprocess.check_output([
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "ControlPath=none",
        "-o", "ConnectTimeout=5", "-i", str(Path.home() / ".ssh/infralab_ed25519"),
        f"infraadmin@{host}", shlex.join(["/usr/bin/python3", "-c", receiver, inbox]),
    ], input=data, timeout=30)
    if reply.strip() != f"{len(data)} {digest}".encode():
        sys.exit("6650H size or SHA-256 mismatch")
    print(f"RESTORE_TRANSFER_OK bytes={len(data)} sha256={digest}")


if __name__ == "__main__":
    key, ciphertext, mode, host, inbox = sys.argv[1:]
    if mode not in ("probe", "transfer", "restore") or bool(inbox) != (
        mode == "restore"
    ):
        sys.exit("Invalid transfer mode or inbox")
    try:
        info = Path(key).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            sys.exit("Expected a regular WSL identity owned by the current user with mode 0600")
        # age 종료 코드가 0일 때만 완성된 바이트를 검사한다.
        data = subprocess.check_output(["age", "-d", "-i", key, ciphertext], stdin=subprocess.DEVNULL)
        digest = check_archive(data)
        if mode != "probe":
            send_archive(data, digest, host, inbox)
    except subprocess.TimeoutExpired:
        sys.exit("SSH transfer timed out")
    except subprocess.CalledProcessError as error:
        sys.exit(f"{error.cmd[0]} failed (rc={error.returncode})")
    except tarfile.TarError:
        sys.exit("Cannot read decrypted tar archive")
    except OSError as error:
        sys.exit(f"WSL file or command error: {error.strerror}")
