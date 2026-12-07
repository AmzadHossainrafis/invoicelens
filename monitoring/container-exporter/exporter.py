"""Per-container CPU and memory for Prometheus, read straight from the kernel's cgroups.

Why not cAdvisor: with Docker 29's containerd image store, cAdvisor (v0.53 included) can't
map cgroups to containers ("failed to identify the read-write layer ID") and reports no
container names. This reads only two read-only mounts, and never the Docker socket:

  /sys/fs/cgroup                   cpu.stat, memory.current, memory.stat of each container
  /var/lib/docker/containers       config.v2.json: the container's name and compose labels

Works with cgroup v2 and either cgroup driver (systemd: system.slice/docker-<id>.scope,
cgroupfs: docker/<id>). No dependencies: the standard library only.
"""
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CGROUP = Path(os.environ.get("CGROUP_ROOT", "/host/cgroup"))
CONTAINERS = Path(os.environ.get("CONTAINERS_DIR", "/host/containers"))
PORT = int(os.environ.get("PORT", "9101"))
SCOPE = re.compile(r"^(?:docker-)?([0-9a-f]{64})(?:\.scope)?$")

_names: dict[str, tuple[str, str, str]] = {}  # id -> (name, compose project, compose service)


def _cgroups():
    for parent in (CGROUP / "system.slice", CGROUP / "docker"):
        if parent.is_dir():
            for d in parent.iterdir():
                if (m := SCOPE.match(d.name)) and d.is_dir():
                    yield m.group(1), d


def _identity(cid: str) -> tuple[str, str, str]:
    if cid not in _names:
        try:
            cfg = json.loads((CONTAINERS / cid / "config.v2.json").read_text())
            labels = (cfg.get("Config") or {}).get("Labels") or {}
            _names[cid] = (cfg.get("Name", "").lstrip("/") or cid[:12],
                           labels.get("com.docker.compose.project", ""),
                           labels.get("com.docker.compose.service", ""))
        except (OSError, ValueError):
            return cid[:12], "", ""  # not cached: retry next scrape
    return _names[cid]


def _kv(path: Path) -> dict[str, int]:
    out = {}
    for line in path.read_text().splitlines():
        k, _, v = line.partition(" ")
        if v.isdigit():
            out[k] = int(v)
    return out


def _esc(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render() -> str:
    cpu, mem, limit = [], [], []
    seen = set()
    for cid, d in _cgroups():
        try:
            usage = _kv(d / "cpu.stat").get("usage_usec", 0) / 1e6
            stat = _kv(d / "memory.stat")
            current = int((d / "memory.current").read_text())
            mx = (d / "memory.max").read_text().strip()
        except (OSError, ValueError):
            continue  # the container stopped while being read
        seen.add(cid)
        name, project, service = _identity(cid)
        lbl = f'name="{_esc(name)}",project="{_esc(project)}",service="{_esc(service)}"'
        cpu.append(f"container_cpu_seconds_total{{{lbl}}} {usage}")
        # working set, as docker stats and cAdvisor report it: page cache that can be dropped is excluded
        mem.append(f"container_memory_working_set_bytes{{{lbl}}} {max(0, current - stat.get('inactive_file', 0))}")
        if mx.isdigit():
            limit.append(f"container_memory_limit_bytes{{{lbl}}} {mx}")
    for cid in set(_names) - seen:  # forget removed containers
        _names.pop(cid, None)
    return "\n".join([
        "# HELP container_cpu_seconds_total CPU time used by the container",
        "# TYPE container_cpu_seconds_total counter", *cpu,
        "# HELP container_memory_working_set_bytes Memory in use, without reclaimable page cache",
        "# TYPE container_memory_working_set_bytes gauge", *mem,
        "# HELP container_memory_limit_bytes Memory limit, when one is set",
        "# TYPE container_memory_limit_bytes gauge", *limit, ""])


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path not in ("/metrics", "/"):
            self.send_error(404)
            return
        body = render().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # one line per scrape would flood the log
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
