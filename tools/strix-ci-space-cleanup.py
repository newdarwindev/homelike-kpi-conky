#!/usr/bin/env python3
"""Preview and remove only old, reproducible Strix cache data."""
import argparse
import fcntl
import json
from itertools import chain
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import sys
import time
import uuid

GIB = 1024 ** 3
AGE = 72 * 3600
TAG = b"Signature: 8a477f597d28d172789f06886806bc55"
KINDS = {"cargo", "review-dependencies"}


def under(path, parent):
    return path == parent or parent in path.parents


def mount_paths():
    result = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        field = line.split()[4]
        decoded = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)
        result.append(Path(decoded))
    return result


def allowed(home, p, kind):
    try:
        parts = p.relative_to(home).parts
    except ValueError:
        return False
    if kind == "mypy":
        return (len(parts) == 3 and parts[0] == "Projects"
                and parts[1].startswith("runspindle-") and parts[2] == ".mypy_cache")
    if kind == "cargo":
        return (len(parts) == 3 and parts[0] == ".cache"
                and re.fullmatch(r"strix-[a-zA-Z0-9_-]+\.[a-zA-Z0-9]+", parts[1])
                and parts[2] == "target")
    if kind == "review-dependencies":
        return (len(parts) == 7 and parts[0] == ".codex"
                and re.fullmatch(r"[a-zA-Z0-9_-]+-review\.[a-zA-Z0-9]+", parts[1])
                and parts[2:] == ("stage-desktop", ".cache", "codex-runtimes",
                                  "codex-primary-runtime", "dependencies"))
    return False


def validate(home, p, kind, uid, device, now, mounts):
    if not allowed(home, p, kind) or p.resolve(strict=True) != p:
        raise ValueError("out of scope or symbolic link")
    if any(under(m, p) for m in mounts):
        raise ValueError("nested mount or mount point")
    start = p.stat(follow_symlinks=False)
    if not stat.S_ISDIR(start.st_mode):
        raise ValueError("not a directory")
    seen = set()
    total = 0
    def walk_error(err):
        raise err
    entries = (Path(base) / name for base, dirs, files in
               os.walk(p, followlinks=False, onerror=walk_error)
               for name in chain(dirs, files))
    for entry in chain((p,), entries):
        s = entry.lstat()
        if (s.st_dev != device or s.st_uid != uid or stat.S_ISLNK(s.st_mode)
                or not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode))
                or now - s.st_mtime < AGE):
            raise ValueError("foreign, linked, special, cross-device, or recent entry")
        if stat.S_ISREG(s.st_mode) and s.st_nlink > 1:
            # Shared files do not predict recoverable space.
            continue
        if s.st_ino not in seen:
            total += s.st_blocks * 512
            seen.add(s.st_ino)
    if kind in {"cargo", "mypy"} and not (p / "CACHEDIR.TAG").read_bytes().startswith(TAG):
        raise ValueError("missing standard cache marker")
    if kind == "cargo" and not (p / "debug/.cargo-lock").is_file():
        raise ValueError("missing Cargo lock")
    if kind == "review-dependencies" and not {"native", "python", "node"}.issubset(
            {x.name for x in p.iterdir() if x.is_dir()}):
        raise ValueError("missing isolated runtime cache structure")
    return total, start.st_dev, start.st_ino


def occupied(paths, uid):
    """Read same-user references without displaying command lines."""
    targets = {os.fsencode(p): p for p in paths}
    busy = set()

    def match(raw):
        for prefix, target in targets.items():
            if raw == prefix or raw.startswith(prefix + b"/") or raw == prefix + b" (deleted)":
                busy.add(target)

    # A few OS processes are deliberately non-dumpable. Ignore only these
    # exact non-toolchain roles, after still checking their visible arguments.
    platform_roles = {
        "systemd": (b"/usr/lib/systemd/systemd", r"init\.scope$"),
        "(sd-pam)": (b"(sd-pam)", r"init\.scope$"),
        "ssh-agent": (b"/usr/bin/ssh-agent", r"(session-[0-9]+\.scope|gcr-ssh-agent\.service)$"),
        "gpg-agent": (b"/usr/bin/gpg-agent", r"gpg-agent\.service$"),
        "urxvt": (b"/usr/bin/urxvt", r"session-[0-9]+\.scope$"),
        "sshd-session": (b"sshd-session", r"session-[0-9]+\.scope$"),
        "metrics-server": (b"/metrics-server", r"cri-containerd-[0-9a-f]+\.scope$"),
    }
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal() or proc.name == str(os.getpid()):
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            args = (proc / "cmdline").read_bytes().split(b"\0")
            for arg in args:
                match(arg)
                if b"=/" in arg:
                    match(arg.split(b"=", 1)[1])
            restricted = False
            for name in ("cwd", "exe", "root"):
                try:
                    match(os.fsencode(os.readlink(proc / name)))
                except FileNotFoundError:
                    pass
                except PermissionError:
                    restricted = True
            try:
                for fd in (proc / "fd").iterdir():
                    try:
                        match(os.fsencode(os.readlink(fd)))
                    except FileNotFoundError:
                        pass
            except PermissionError:
                restricted = True
            try:
                for line in (proc / "maps").read_bytes().splitlines():
                    fields = line.split(maxsplit=5)
                    if len(fields) == 6:
                        match(fields[5])
            except PermissionError:
                restricted = True
            if restricted:
                role = platform_roles.get((proc / "comm").read_text().strip())
                group = (proc / "cgroup").read_text().strip()
                if not (role and args and args[0].split(b":", 1)[0] == role[0]
                        and re.search(role[1], group)):
                    raise RuntimeError("an unrecognized same-user process could not be checked")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            raise RuntimeError("a same-user process could not be checked") from None
    return busy


def inventory(home):
    result = [(p, "mypy") for p in (home / "Projects").glob("runspindle-*/.mypy_cache")]
    local = home / ".config/conky/ci-space-cleanup.json"
    if local.exists():
        st = local.lstat()
        if local.resolve() != local or not stat.S_ISREG(st.st_mode) or (
                st.st_uid != os.getuid() or st.st_mode & 0o022):
            raise ValueError("unsafe local allowlist")
        entries = json.loads(local.read_text())
        if not isinstance(entries, list):
            raise ValueError("allowlist must be a list")
        for rule in entries:
            if not isinstance(rule, dict) or set(rule) != {"path", "kind"}:
                raise ValueError("invalid allowlist entry")
            raw, kind = rule["path"], rule["kind"]
            if (not isinstance(raw, str) or not isinstance(kind, str) or
                    kind not in KINDS or Path(raw).is_absolute() or ".." in Path(raw).parts):
                raise ValueError("invalid allowlist path or kind")
            p = home / raw
            if not allowed(home, p, kind):
                raise ValueError("allowlist path outside safe cache locations")
            if p.exists():
                result.append((p, kind))
    return list(dict.fromkeys(result))


def apply_one(home, p, kind, expected, uid, device, now):
    with (p / "debug/.cargo-lock").open("rb") if kind == "cargo" else open(os.devnull, "rb") as lock:
        if kind == "cargo":
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if validate(home, p, kind, uid, device, now, mount_paths()) != expected:
            raise ValueError("changed since preview")
        if occupied([p], uid):
            raise ValueError("in use")
        if not shutil.rmtree.avoids_symlink_attacks:
            raise RuntimeError("safe fd-based removal unavailable")
        quarantine = p.with_name(".ci-cleanup-" + uuid.uuid4().hex)
        p.rename(quarantine)
        try:
            s = quarantine.lstat()
            if (s.st_dev, s.st_ino) != expected[1:] or occupied([quarantine, p], uid):
                raise ValueError("directory identity changed or in use")
        except (ValueError, RuntimeError, OSError):
            if not p.exists():
                quarantine.rename(p)
            raise
        shutil.rmtree(quarantine)


def free_bytes():
    v = os.statvfs("/")
    return v.f_bavail * v.f_frsize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="preview, then offer interactive deletion")
    args = parser.parse_args()
    if socket.gethostname().split(".")[0] != "kali-strix1" or os.getuid() == 0:
        raise RuntimeError("run on kali-strix1 as the normal desktop user")
    if args.apply and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RuntimeError("apply requires an interactive terminal")
    home = Path.home().resolve()
    uid, dev, now = os.getuid(), Path("/").stat().st_dev, time.time()
    candidates, skipped = [], 0
    mounts = mount_paths()
    for p, kind in inventory(home):
        try:
            data = validate(home, p, kind, uid, dev, now, mounts)
        except (ValueError, OSError):
            skipped += 1
        else:
            candidates.append((p, kind, data))
    busy = occupied([p for p, _, _ in candidates], uid) if candidates else set()
    candidates = [row for row in candidates if row[0] not in busy]
    before = free_bytes()
    print(f"Root available: {before / GIB:.2f} GiB (runner reserve: 30 GiB)")
    print(f"Eligible: {len(candidates)}; skipped: {skipped + len(busy)}")
    for p, kind, (size, _, _) in sorted(candidates, key=lambda row: -row[2][0]):
        print(f"{size / 2**20:8.1f} MiB | {kind} | {str(p.relative_to(home))!r}")
    print(f"Estimated reclaimable: {sum(row[2][0] for row in candidates) / GIB:.2f} GiB")
    if not args.apply or not candidates:
        print("No changes made.")
        return 0
    if input("Type CLEAN to delete only the listed caches: ") != "CLEAN":
        print("Canceled; no changes made.")
        return 0
    failures = 0
    for p, kind, data in candidates:
        try:
            apply_one(home, p, kind, data, uid, dev, now)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Stopped/skipped {p.name!r}: {type(exc).__name__}")
            failures += 1
    after = free_bytes()
    print(f"Root available: {after/GIB:.2f} GiB, measured change {(after-before)/GIB:+.2f} GiB.")
    return bool(failures)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, EOFError) as exc:
        sys.exit(f"Cleanup refused: {exc}")
