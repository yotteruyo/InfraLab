"""Render reviewed host profiles, or validate all profiles without writing media."""
import argparse
import base64
import getpass
import json
import os
import re
import stat
import subprocess
import warnings
from pathlib import Path

import jsonschema
import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HOSTS = ("n4020", "n150", "6650h")
GROUPS = ("production", "management", "build")
SHA512_CRYPT = re.compile(r"\$6\$(?:rounds=[0-9]+\$)?([./A-Za-z0-9]{1,16})\$[./A-Za-z0-9]{86}")


def private_path(path, expected_mode):
    attributes = path.lstat()
    return (attributes.st_uid == os.getuid() and not stat.S_ISLNK(attributes.st_mode)
            and stat.S_IMODE(attributes.st_mode) == expected_mode)


def prompt_password_hashes(parser, username, hosts):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass(f"Shared {username} password: ").encode("utf-8")
            confirmation = getpass.getpass("Confirm password: ").encode("utf-8")
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning, UnicodeError):
        parser.error("Password entry requires an interactive terminal with echo disabled")
    if password != confirmation:
        parser.error("Passwords do not match; no profiles written")
    # OpenSSL의 줄 단위 입력이 256바이트를 넘으면 조용히 잘리는 문제를 막는다.
    if not 1 <= len(password) <= 256 or any(char in password for char in (b"\0", b"\r", b"\n")):
        parser.error("Password must be 1 to 256 UTF-8 bytes without NUL or line breaks")
    del confirmation

    hashes = {}
    salts = set()
    for host in hosts:
        try:
            hashed = subprocess.run(
                ["openssl", "passwd", "-6", "-stdin"], input=password + b"\n",
                capture_output=True, check=True,
            ).stdout.decode("ascii").strip()
        except (OSError, subprocess.CalledProcessError, UnicodeError):
            parser.error("Could not generate a SHA-512 crypt hash with OpenSSL")
        match = SHA512_CRYPT.fullmatch(hashed)
        if not match or match[1] in salts:
            parser.error("Expected a valid SHA-512 crypt hash with a distinct salt per host")
        salts.add(match[1])
        hashes[host] = hashed
    return hashes


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--schema", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--host", action="append", choices=HOSTS,
                      help="Repeat for each host that should use the shared password")
    parser.add_argument("--public-key", type=Path)
    parser.add_argument("--password-hash-file", type=Path,
                        help="Use an existing SHA-512 crypt hash for a single host")
    parser.add_argument("--output-root", type=Path, default=ROOT / ".local" / "generated")
    args = parser.parse_args()
    if args.host and len(set(args.host)) != len(args.host):
        parser.error("Each --host may be specified only once")
    if args.password_hash_file and (not args.host or len(args.host) != 1):
        parser.error("--password-hash-file requires exactly one --host")
    return parser, args


def load_profiles(parser, path):
    """주 역할 그룹만 순회해 중복 호스트와 잘못된 설치 대상을 거부한다."""
    try:
        inventory = yaml.safe_load(path.read_text(encoding="utf-8"))["all"]
        username = inventory["vars"]["ansible_user"]
        groups = inventory["children"]
        hosts = {}
        for group in GROUPS:
            for name, profile in groups[group]["hosts"].items():
                if name in hosts:
                    parser.error("Duplicate host in primary role groups")
                hosts[name] = profile
        hostnames = [profile["hostname"] for profile in hosts.values()]
        addresses = [profile["wired_mac"].lower() for profile in hosts.values()]
    except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        parser.error("Cannot read the inventory or required host fields")
    if set(hosts) != set(HOSTS):
        parser.error("Expected exactly three InfraLab host profiles")
    if not isinstance(username, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", username):
        parser.error("Invalid installer account name")
    if not all(isinstance(name, str) for name in hostnames):
        parser.error("Expected hostnames to be strings")
    if len(set(hostnames)) != len(HOSTS) or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name) for name in hostnames
    ):
        parser.error("Expected three unique, valid hostnames")
    if len(set(addresses)) != len(HOSTS) or any(
        not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", address)
        or int(address[:2], 16) & 1 or address == "00:00:00:00:00:00" for address in addresses
    ):
        parser.error("Expected three unique, valid unicast MAC addresses")
    return username, hosts


def read_public_key(parser, path):
    """OpenSSH 형식과 ED25519 바이너리 구조를 모두 확인한다."""
    try:
        fields = path.read_text(encoding="utf-8").strip().split()
        if len(fields) < 2 or fields[0] != "ssh-ed25519":
            parser.error("Expected an OpenSSH ED25519 public key")
        blob = base64.b64decode(fields[1], validate=True)
    except (OSError, ValueError):
        parser.error("Cannot read the ED25519 public key or decode its base64 data")
    prefix = bytes.fromhex("0000000b") + b"ssh-ed25519" + bytes.fromhex("00000020")
    if len(blob) != 51 or not blob.startswith(prefix):
        parser.error("Invalid ED25519 key encoding")
    return " ".join(fields[:2])


def credentials(parser, args, username, selected_hosts):
    # 검증 전용 값은 메모리에만 두고 설치 파일로 쓰지 않는다.
    password_hashes = dict.fromkeys(selected_hosts, "!")
    public_key = "ssh-ed25519 VALIDATION_ONLY"
    if args.host:
        if not args.public_key:
            parser.error("--host requires an ED25519 public key file")
        public_key = read_public_key(parser, args.public_key)
        if args.password_hash_file:
            if not args.password_hash_file.is_file() or not private_path(args.password_hash_file, 0o600):
                parser.error("Hash file must be owned by the current user with mode 0600")
            password_hash = args.password_hash_file.read_text(encoding="utf-8").strip()
            if not SHA512_CRYPT.fullmatch(password_hash):
                parser.error("Expected a SHA-512 crypt hash")
            password_hashes[args.host[0]] = password_hash
        else:
            password_hashes = prompt_password_hashes(parser, username, args.host)
    return password_hashes, public_key


def render_profiles(parser, hosts, username, password_hashes, public_key, template, validator):
    """선택한 모든 설정이 검증된 뒤에만 쓰기 단계로 넘긴다."""
    rendered_profiles = {}
    for name in password_hashes:
        profile = hosts[name]
        rendered = template.render(
            **profile,
            username=username,
            password_hash=password_hashes[name],
            public_key=public_key,
        )
        document = yaml.safe_load(rendered)
        config = document["autoinstall"]
        if set(document) != {"autoinstall"}:
            parser.error("Unexpected top-level keys")
        storage = {"layout": {"name": "lvm", "match": {"ssd": True, "size": "largest"}}}
        if (config.get("storage") != storage or config.get("interactive-sections")
                or config.get("early-commands")):
            parser.error("Expected automatic LVM layout for the largest SSD")
        if config["ssh"]["allow-pw"] is not False or config["shutdown"] != "poweroff":
            parser.error("Expected SSH public-key authentication and poweroff")
        if next(validator.iter_errors(config), None):
            parser.error(f"{name}: Canonical schema validation failed")
        rendered_profiles[name] = rendered
    return rendered_profiles


def write_profiles(parser, output_root, profiles):
    output_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not private_path(output_root, 0o700):
        parser.error("Render to a 0700 directory on the private Linux filesystem")
    outputs = {name: output_root / name / "autoinstall.yaml" for name in profiles}
    for output in outputs.values():
        folder = output.parent
        folder.mkdir(mode=0o700, exist_ok=True)
        if not private_path(folder, 0o700):
            parser.error("Render to a 0700 directory on the private Linux filesystem")
        if output.exists() or output.is_symlink():
            parser.error(f"Profile already exists: {output}")
    created = []
    try:
        for name, output in outputs.items():
            # 동시에 실행되어도 기존 파일을 덮어쓰지 않는다.
            with open(output, "x", encoding="utf-8", newline="\n",
                      opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
                created.append(output)
                stream.write(profiles[name])
    except (OSError, KeyboardInterrupt) as error:
        for output in created:
            output.unlink(missing_ok=True)
        parser.error(f"Could not write installation profiles ({type(error).__name__})")


def main():
    parser, args = parse_args()
    username, hosts = load_profiles(parser, args.inventory)
    try:
        schema = json.loads(args.schema.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        parser.error("Cannot read the installer schema")
    try:
        jsonschema.Draft7Validator.check_schema(schema)
    except jsonschema.SchemaError:
        parser.error("Invalid Draft 7 installer schema")
    validator = jsonschema.Draft7Validator(schema)
    template = Environment(
        loader=FileSystemLoader(HERE / "templates"),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    ).get_template("autoinstall.yaml.j2")
    selected_hosts = args.host or hosts
    password_hashes, public_key = credentials(parser, args, username, selected_hosts)
    profiles = render_profiles(
        parser, hosts, username, password_hashes, public_key, template, validator
    )
    if args.host:
        write_profiles(parser, args.output_root, profiles)

    for name in selected_hosts:
        print(f"{name}: YAML and schema OK")


if __name__ == "__main__":
    main()
