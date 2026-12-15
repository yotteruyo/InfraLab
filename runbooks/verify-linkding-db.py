"""6650H 전용. 기동 전 복원 볼륨의 SQLite 사본만 검사한다."""
from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import stat
import socket
import sqlite3
import subprocess
import tempfile

VOLUME = "infralab-restore_linkding_data"
EXPECTED = [
    ("InfraLab Backup Test 01", "https://www.kernel.org", "linux"),
    ("InfraLab Backup Test 02", "https://www.docker.com", "docker"),
    ("InfraLab Backup Test 03", "https://prometheus.io", "monitoring"),
]


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def check_bookmarks(db):
    count, owners = db.execute(
        "SELECT COUNT(*), COUNT(DISTINCT owner_id) FROM bookmarks_bookmark"
    ).fetchone()
    if count != len(EXPECTED) or owners != 1:
        raise SystemExit(f"Unexpected bookmark count={count} or owners={owners}")

    # 태그가 없는 행도 보존하고, 다른 사용자의 태그로는 통과시키지 않는다.
    rows = db.execute("""
        SELECT b.title, b.url, t.name
        FROM bookmarks_bookmark AS b
        LEFT JOIN bookmarks_bookmark_tags AS bt ON bt.bookmark_id = b.id
        LEFT JOIN bookmarks_tag AS t ON t.id = bt.tag_id AND t.owner_id = b.owner_id
        ORDER BY b.title
    """).fetchall()
    if len(rows) != len(EXPECTED):
        raise SystemExit(f"Unexpected joined row count={len(rows)}")
    for number, (actual, expected) in enumerate(zip(rows, EXPECTED), 1):
        for field, value, baseline in zip(("title", "url", "tag"), actual, expected):
            if value != baseline:
                raise SystemExit(f"Mismatch at sorted row {number}: {field}")


def copy_database(src, target, name):
    """주 파일과 존재하는 복구용 보조 파일만 검사 사본에 넣는다."""
    for suffix in ("", "-wal", "-journal"):
        f = src / (name + suffix)
        if suffix and not f.exists() and not f.is_symlink():
            continue
        if f.is_symlink() or not f.is_file() or (not suffix and not f.stat().st_size):
            raise SystemExit(f"Invalid file: {f.name}")
        shutil.copyfile(f, target / f.name)


def require_completion(info):
    token = (info.get("Labels") or {}).get("infralab.restore", "")
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", token):
        raise SystemExit("Invalid restore label")
    marker = Path(f"/var/lib/infralab-linkding-restore-{token}.complete")
    try:
        meta = marker.lstat()
    except OSError:
        raise SystemExit("Restore completion not confirmed") from None
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or stat.S_IMODE(meta.st_mode) != 0o700:
        raise SystemExit("Invalid restore completion marker")


def verify():
    if socket.gethostname().split(".")[0] != "infra-build-01":
        raise SystemExit("Wrong host")
    info = json.loads(run("docker", "volume", "inspect", VOLUME))[0]
    require_completion(info)
    if run("docker", "ps", "-aq", "--filter", "volume=" + VOLUME):
        raise SystemExit("Volume already attached")
    if run("findmnt", "-n", "-T", "/dev/shm", "-o", "FSTYPE") != "tmpfs":
        raise SystemExit("Expected tmpfs")

    src = Path(info["Mountpoint"])
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        for name in ("tasks.sqlite3", "db.sqlite3"):
            copy_database(src, Path(tmp), name)
            with closing(sqlite3.connect(Path(tmp) / name)) as db:
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise SystemExit(f"{name} integrity failed")
                if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise SystemExit(f"{name} foreign key violation")
                print(name, "integrity=ok foreign_keys=ok")
                if name == "db.sqlite3":
                    check_bookmarks(db)
    print("RESTORE_SQLITE_OK")
    print("RESTORE_BOOKMARKS_OK matched=3/3")


if __name__ == "__main__":
    verify()
