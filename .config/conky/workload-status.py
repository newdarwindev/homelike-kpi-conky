"""Read-only inventory of the desktop host's virtual machines and containers."""

import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from conky_style import badge, literal, tint

VM_PROCESS = re.compile(
    r"qemu-system.+|qemu-kvm|VirtualBoxVM|VBoxHeadless|vmware-vmx|firecracker|cloud-hyperviso|crosvm"
)


def query(*command):
    try:
        return subprocess.check_output(
            command,
            text=True,
            encoding="utf-8",
            errors="replace",
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).splitlines()
    except (OSError, subprocess.SubprocessError):
        return None


def guest_name(pid, process):
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return process
    for flag in ("-name", "--comment"):
        if flag in args[:-1]:
            name = args[args.index(flag) + 1].split(",", 1)[0].removeprefix("guest=")
            if name:
                return " ".join(name.split())[:44]
    return process


def guests():
    processes = query("/usr/bin/ps", "-eo", "pid=,stat=,rss=,comm=")
    if processes is None:
        return None
    guests = []
    for line in processes:
        fields = line.split(maxsplit=3)
        if len(fields) != 4:
            continue
        pid, state, rss, process = fields
        if state[0] in "ZX" or not VM_PROCESS.fullmatch(process):
            continue
        stopped = state[0] in "Tt"
        guests.append((guest_name(pid, process), pid, int(rss), stopped))
    return guests


def virtual_machines():
    rows = guests()
    if rows is None:
        return [badge("VM inventory unavailable", "warning")]
    lines = [badge(f"VM instances  {len(rows)}", "info" if rows else "muted", "▣")]
    for guest, pid, rss, stopped in rows:
        name = badge(guest, "muted" if stopped else "info")
        usage = tint(f"PID {pid} · {rss / 1024:,.0f} MiB RSS", "muted")
        status = f" · {badge('stopped', 'warning')}" if stopped else ""
        lines.append(f"  {name} · {usage}{status}")
    return lines


def names_preview(names):
    preview = ", ".join(names[:3])
    suffix = f" +{len(names) - 3} more" if len(names) > 3 else ""
    limit = 55 - len(suffix)
    return (preview[: limit - 1] + "…" if len(preview) > limit else preview) + suffix


def pod_summary(lines):
    try:
        pods = json.loads("\n".join(lines))["items"]
        affected = []
        total = 0
        for pod in pods:
            meta, status = pod["metadata"], pod.get("status", {})
            if meta.get("deletionTimestamp") or status.get("phase") in ("Failed", "Succeeded"):
                continue
            total += 1
            if not any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", [])):
                affected.append((meta["namespace"], meta["name"]))
    except (ValueError, KeyError, TypeError):
        return badge("Kubernetes unavailable", "warning"), None

    if not total:
        return badge("K8s 0 pods", "muted", "✦"), None
    label = f"K8s {total - len(affected)}/{total} ready"
    if not affected:
        return badge(label, "good", "✦"), None
    namespace, name = min(affected, key=lambda p: (p[0] == "kube-system", p))
    suffix = f" +{len(affected) - 1} more" if len(affected) > 1 else ""
    preview = f"{namespace}/{name}"
    limit = 55 - len(suffix)
    if len(preview) > limit:
        preview = preview[: limit - 1] + "…"
    return badge(label, "warning", "✦"), preview + suffix


def container_inventory():
    with ThreadPoolExecutor(max_workers=2) as pool:
        docker = pool.submit(
            query, "/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "ps", "--format", "{{.Names}}"
        )
        kube = pool.submit(
            query,
            str(Path.home() / ".local/bin/kubectl"),
            "--request-timeout=2s",
            "get",
            "pods",
            "--all-namespaces",
            "-o",
            "json",
        )
        containers, pods = docker.result(), kube.result()

    return containers, *pod_summary(pods)


def container_summary():
    containers, pod_status, affected = container_inventory()
    if containers is None:
        docker_status = badge("Docker unavailable", "warning")
    else:
        docker_status = badge(f"Docker running  {len(containers)}", "info" if containers else "muted", "▣")
    print(f"{docker_status}   │   {pod_status}")
    if containers:
        print(f"  {tint('Containers', 'accent')} · {literal(names_preview(containers))}")
    if affected:
        print(f"  {tint('Unready', 'warning')} · {literal(affected)}")


if __name__ == "__main__":
    print(*virtual_machines(), sep="\n")
    container_summary()
