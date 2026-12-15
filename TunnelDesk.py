from __future__ import annotations

import ctypes
from ctypes import wintypes
import glob
import ipaddress
import json
import os
import queue
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk


APP_NAME = "TunnelDesk"
SINGLE_INSTANCE_MUTEX = "Local\\TunnelDesk_SingleInstance_Mutex"
SHOW_WINDOW_MSG_NAME = "TunnelDesk_ShowExistingWindow_Msg"
CONFIG_FILE = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME / "settings.json"
CRASH_LOG_FILE = CONFIG_FILE.parent / "crash.log"
NO_PROXY_VALUE = "localhost,127.0.0.1,::1"
COMMON_PROXY_PORTS = (7890, 7897, 7891, 7892, 10808, 10809, 1080)
BACKUP_PORT_TRIES = 5
ZOMBIE_RETRY_LIMIT = 5
AUTO_RELEASE_LIMIT = 2
PROMO_LINKS: tuple[tuple[str, str, str], ...] = (
    ("Taomu 海外API中转站", "taomu.xyz", "https://taomu.xyz"),
    ("Taomu 视频生成网站", "aivideo.taomu.xyz", "https://aivideo.taomu.xyz"),
)

BG = "#F4F5F7"
PANEL = "#FFFFFF"
INK = "#18181B"
MUTED = "#6B7280"
LINE = "#E5E7EB"
BORDER = "#D1D5DB"
CODE_BG = "#18181B"
CODE_FG = "#F4F4F5"
OK = "#16A34A"
OK_BG = "#DCFCE7"
WARN = "#D97706"
WARN_BG = "#FEF3C7"
ERR = "#DC2626"
ERR_BG = "#FEE2E2"
IDLE = "#9CA3AF"
IDLE_BG = "#F3F4F6"
FONT = "Microsoft YaHei UI"
MONO = "Consolas"

DEFAULT_PROFILE_NAME = "默认服务器"
DEFAULT_PROFILE: dict[str, object] = {
    "host": "",
    "user": "",
    "ssh_port": "",
    "clash_host": "127.0.0.1",
    "clash_port": "7890",
    "remote_port": "1081",
    "proxy_type": "HTTP / Mixed",
    "allow_backup": False,
}
PROFILE_TEXT_KEYS = (
    "host",
    "user",
    "ssh_port",
    "clash_host",
    "clash_port",
    "remote_port",
    "proxy_type",
)


def enable_dpi_awareness() -> None:
    """Enable per-system DPI awareness on Windows for crisp fonts on scaled displays."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def parse_port(value: str, label: str) -> int:
    try:
        port = int(value.strip())
    except ValueError as exc:
        raise ValueError(f"{label}需要是 1 到 65535 之间的端口号。") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"{label}需要是 1 到 65535 之间的端口号。")
    return port


def valid_host(value: str) -> bool:
    host = value.strip()
    if not host or len(host) > 253 or any(ch.isspace() for ch in host):
        return False
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        if ":" in host:
            return False
    if host.startswith("-") or host.endswith("-") or ".." in host:
        return False
    # Allow DNS hostnames and common OpenSSH config aliases (including underscores).
    return bool(re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?\.?", host))


def valid_user(value: str) -> bool:
    user = value.strip()
    if not user:
        return True
    return bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\$?", user))


def list_ssh_hosts(config_path: Path | None = None) -> list[str]:
    """Read explicit Host aliases from ~/.ssh/config (including Include files)."""
    root_path = config_path or (Path.home() / ".ssh" / "config")
    hosts: list[str] = []
    seen_hosts: set[str] = set()
    visited: set[Path] = set()

    def scan(path: Path, depth: int) -> None:
        if depth > 4:
            return
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved in visited or not resolved.is_file():
            return
        visited.add(resolved)
        try:
            text = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            # Strip trailing inline comments outside quotes.
            if "#" in line:
                line = line.split("#", 1)[0].strip()
            parts = line.split(None, 1)
            if len(parts) < 2:
                continue
            key, rest = parts[0].lower(), parts[1].strip()
            if key == "include":
                for pattern in rest.split():
                    expanded = os.path.expanduser(pattern)
                    if not os.path.isabs(expanded):
                        expanded = str(resolved.parent / expanded)
                    for match in sorted(glob.glob(expanded)):
                        scan(Path(match), depth + 1)
            elif key == "host":
                for token in rest.split():
                    if any(ch in token for ch in "*?!"):
                        continue
                    if valid_host(token) and token not in seen_hosts:
                        seen_hosts.add(token)
                        hosts.append(token)

    scan(root_path, 0)
    return hosts


def resolve_ssh_config(
    ssh_path: str,
    host: str,
    user: str = "",
    ssh_port: int | None = None,
) -> dict[str, str]:
    """Query OpenSSH `ssh -G` to show effective hostname, user, port, and forwards."""
    destination = host.strip("[]")
    target = f"{user}@{destination}" if user else destination
    args = [ssh_path, "-G"]
    if ssh_port is not None:
        args.extend(["-p", str(ssh_port)])
    args.append(target)
    try:
        proc = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    info: dict[str, str] = {}
    local_fwds: list[str] = []
    remote_fwds: list[str] = []
    for line in proc.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        k, v = parts[0].lower(), parts[1].strip()
        if k in ("hostname", "user", "port", "proxyjump") and k not in info:
            info[k] = v
        elif k == "localforward":
            local_fwds.append(v)
        elif k == "remoteforward":
            remote_fwds.append(v)
    if local_fwds:
        info["localforward"] = "; ".join(local_fwds)
    if remote_fwds:
        info["remoteforward"] = "; ".join(remote_fwds)
    return info


REMOTE_PORT_RELEASE_SCRIPT = r"""
import glob, json, os, signal, sys, time

port = int(sys.argv[1])
mode = sys.argv[2]
self_pids = {os.getpid(), os.getppid()}

def find_listeners():
    inodes = set()
    for fn in ("/proc/net/tcp", "/proc/net/tcp6"):
        if not os.path.exists(fn):
            continue
        try:
            with open(fn, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10 or parts[3] != "0A":
                continue
            try:
                lport = int(parts[1].split(":")[1], 16)
            except (IndexError, ValueError):
                continue
            if lport == port:
                inodes.add(parts[9])
    if not inodes:
        return []
    procs = {}
    for fd_path in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            target = os.readlink(fd_path)
        except OSError:
            continue
        if not target.startswith("socket:[") or target[8:-1] not in inodes:
            continue
        try:
            pid = int(fd_path.split("/")[2])
        except (IndexError, ValueError):
            continue
        if pid in self_pids or pid in procs:
            continue
        comm = ""
        cmd = ""
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
                comm = f.read().strip()
        except OSError:
            pass
        try:
            with open(f"/proc/{pid}/cmdline", encoding="utf-8", errors="replace") as f:
                cmd = f.read().replace("\x00", " ").strip()
        except OSError:
            pass
        procs[pid] = (pid, comm, cmd or comm or f"pid {pid}")
    return list(procs.values())

def is_sshd(comm, cmd):
    return comm == "sshd" or cmd.startswith("sshd:")

listeners = find_listeners()
targets = [p for p in listeners if mode == "all" or is_sshd(p[1], p[2])]
killed = []
if targets:
    target_pids = {p[0] for p in targets}
    for pid, _comm, cmd in targets:
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append([pid, cmd])
        except OSError:
            pass
    for _ in range(8):
        time.sleep(0.1)
        alive = {p[0] for p in find_listeners()}
        if not (alive & target_pids):
            break
    else:
        for pid in alive & target_pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.3)

remaining = find_listeners()
non_sshd = [[pid, cmd] for pid, comm, cmd in remaining if not is_sshd(comm, cmd)]
print(json.dumps({
    "killed": killed,
    "non_sshd": non_sshd,
    "still_listening": bool(remaining),
}, ensure_ascii=False))
""".strip()


def release_local_ssh_port(port: int, exclude_pid: int | None = None) -> list[tuple[int, str]]:
    """Terminate local ssh.exe processes holding a reverse forward (-R) on `port`."""
    if os.name != "nt":
        return []
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='ssh.exe'\" "
        "| Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    raw = proc.stdout.strip()
    if proc.returncode != 0 or not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    items = parsed if isinstance(parsed, list) else [parsed]
    pattern = re.compile(
        rf"(?:^|\s)-R\s*['\"]?(?:(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\*|\[::1?\]):)?{port}:",
        re.IGNORECASE,
    )
    killed: list[tuple[int, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pid = item.get("ProcessId")
        cmd = str(item.get("CommandLine") or "")
        if not isinstance(pid, int) or pid == exclude_pid or not pattern.search(cmd):
            continue
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if res.returncode == 0:
                killed.append((pid, cmd))
        except (OSError, subprocess.SubprocessError):
            pass
    return killed


def release_remote_port(
    ssh_path: str,
    host: str,
    user: str,
    ssh_port: int | None,
    remote_port: int,
    *,
    kill_all: bool = False,
    connect_timeout: int = 10,
) -> dict[str, object]:
    """Inspect and clean remote listener processes on `remote_port` over SSH."""
    destination = host.strip("[]")
    target = f"{user}@{destination}" if user else destination
    args = [
        ssh_path,
        "-T",
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={connect_timeout}",
        "-o", "ConnectionAttempts=1",
        "-o", "ClearAllForwardings=yes",
        "-o", "ControlMaster=no",
        "-o", "ControlPath=none",
        "-o", "StrictHostKeyChecking=accept-new",
    ]
    if ssh_port is not None:
        args.extend(["-p", str(ssh_port)])
    mode = "all" if kill_all else "sshd"
    args.extend([target, f"python3 - {remote_port} {mode}"])
    try:
        proc = subprocess.run(
            args,
            input=REMOTE_PORT_RELEASE_SCRIPT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=connect_timeout + 5,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired:
        return {"error": "连接服务器检查端口超时。"}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": f"执行远程检查失败：{exc}"}

    for line in reversed(proc.stdout.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                data = json.loads(stripped)
                if isinstance(data, dict):
                    return data
            except ValueError:
                pass
    err = proc.stderr.strip() or proc.stdout.strip() or f"SSH 退出码 {proc.returncode}"
    return {"error": err}


def read_windows_system_proxy() -> tuple[str, int] | None:
    """Read Windows HKCU system proxy host and port if enabled."""
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return None
            raw, _ = winreg.QueryValueEx(key, "ProxyServer")
    except OSError:
        return None
    server = str(raw).strip()
    if not server:
        return None
    candidates: list[str] = []
    if "=" in server:
        entries = dict(
            item.split("=", 1) for item in server.split(";") if "=" in item
        )
        for proto in ("http", "https", "socks"):
            if proto in entries:
                candidates.append(entries[proto].strip())
    else:
        candidates.append(server)
    for item in candidates:
        item = re.sub(r"^[a-zA-Z0-9+.-]+://", "", item).rstrip("/")
        if item.startswith("["):
            m = re.fullmatch(r"\[([^\]]+)\]:(\d+)", item)
        else:
            m = re.fullmatch(r"([^:]+):(\d+)", item)
        if m:
            host = m.group(1).strip()
            try:
                port = parse_port(m.group(2), "系统代理端口")
            except ValueError:
                continue
            if valid_host(host):
                return host, port
    return None


def probe_tcp(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host.strip("[]"), port), timeout=timeout):
            return True
    except (OSError, UnicodeError):
        return False


def detect_local_proxies() -> list[tuple[str, int, str]]:
    """Detect active local proxy listeners via Windows system proxy and common ports."""
    found: list[tuple[str, int, str]] = []
    seen: set[tuple[str, int]] = set()
    sys_proxy = read_windows_system_proxy()
    if sys_proxy:
        host, port = sys_proxy
        if probe_tcp(host, port, timeout=0.35):
            found.append((host, port, "系统代理"))
            seen.add((host.lower(), port))
    for port in COMMON_PROXY_PORTS:
        if ("127.0.0.1", port) in seen or ("localhost", port) in seen:
            continue
        if probe_tcp("127.0.0.1", port, timeout=0.2):
            found.append(("127.0.0.1", port, "本机常见端口"))
            seen.add(("127.0.0.1", port))
    return found


@dataclass(frozen=True)
class ServerProxy:
    remote_port: int
    proxy_type: str

    def server_env(self) -> str:
        address = f"127.0.0.1:{self.remote_port}"
        no_proxy = f"no_proxy={NO_PROXY_VALUE} NO_PROXY={NO_PROXY_VALUE}"
        if self.proxy_type == "SOCKS5":
            url = f"socks5h://{address}"
            return (
                "unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY; "
                f"export ALL_PROXY={url} all_proxy={url} {no_proxy}"
            )
        url = f"http://{address}"
        return (
            "unset ALL_PROXY all_proxy; "
            f"export http_proxy={url} https_proxy={url} HTTP_PROXY={url} HTTPS_PROXY={url} {no_proxy}"
        )

    def unset_env(self) -> str:
        return "unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY no_proxy NO_PROXY"

    def test_command(self) -> str:
        scheme = "socks5h" if self.proxy_type == "SOCKS5" else "http"
        return (
            f"curl -I -sS --max-time 8 -x {scheme}://127.0.0.1:{self.remote_port} "
            "https://www.google.com | head -n 1"
        )

    def profile_script(self) -> str:
        port = self.remote_port
        return "\n".join(
            (
                "# Managed by TunnelDesk",
                "_td_port_open() {",
                "  if command -v ss >/dev/null 2>&1 && ss -lnt >/dev/null 2>&1; then",
                f"    ss -lnt 2>/dev/null | grep -Eq '(127\\.0\\.0\\.1|0\\.0\\.0\\.0|\\[::1\\]|\\[::\\]|\\*):{port}([[:space:]]|$)'",
                '  elif [ -n "${BASH_VERSION-}" ]; then',
                f"    (exec 3<>/dev/tcp/127.0.0.1/{port}) 2>/dev/null",
                "  elif command -v nc >/dev/null 2>&1; then",
                f"    nc -z 127.0.0.1 {port} >/dev/null 2>&1",
                "  else",
                "    return 0",
                "  fi",
                "}",
                "td_proxy_on() {",
                f"  {self.server_env()}",
                "}",
                "td_proxy_off() {",
                f"  {self.unset_env()}",
                "}",
                "if _td_port_open; then td_proxy_on; fi",
            )
        )

    def bashrc_command(self) -> str:
        # Single-line install command writing an auto-detecting ~/.tunneldesk-proxy.sh
        # and hooking ~/.bashrc (plus ~/.zshrc when present).
        script_args = " ".join(shlex.quote(line) for line in self.profile_script().splitlines())
        hook = '[ ! -f "$HOME/.tunneldesk-proxy.sh" ] || . "$HOME/.tunneldesk-proxy.sh"  # TunnelDesk'
        return (
            '(umask 077; p="$HOME/.tunneldesk-proxy.sh"; '
            f"h={shlex.quote(hook)}; "
            't=$(mktemp "$p.XXXXXX") || exit 1; '
            "trap 'rm -f -- \"$t\"' EXIT; "
            f"printf '%s\\n' {script_args} > \"$t\" && "
            'mv -f -- "$t" "$p" && '
            'rm -f -- "$HOME/.tunneldesk-proxy.bash" && '
            'for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do '
            '[ "$rc" = "$HOME/.bashrc" ] || [ -f "$rc" ] || continue; '
            'grep -Fqx -- "$h" "$rc" 2>/dev/null || '
            "printf '\\n%s\\n' \"$h\" >> \"$rc\"; "
            'done) && . "$HOME/.tunneldesk-proxy.sh" && td_proxy_on'
        )

    def uninstall_bashrc_command(self) -> str:
        # Remove # TunnelDesk lines while preserving symlinks/permissions via cat > rc.
        return (
            '(for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do '
            '[ -f "$rc" ] || continue; '
            "grep -Fq '# TunnelDesk' \"$rc\" 2>/dev/null || continue; "
            't=$(mktemp "$rc.td.XXXXXX") || exit 1; '
            "grep -Fv '# TunnelDesk' \"$rc\" > \"$t\" || true; "
            'cat "$t" > "$rc" && rm -f -- "$t"; '
            'done; rm -f -- "$HOME/.tunneldesk-proxy.sh" "$HOME/.tunneldesk-proxy.bash") && '
            + self.unset_env()
        )


@dataclass(frozen=True)
class TunnelConfig:
    host: str
    user: str
    ssh_port: int | None
    clash_host: str
    clash_port: int
    remote_port: int
    proxy_type: str

    def ssh_args(self, ssh_path: str, *, interactive: bool = False) -> list[str]:
        destination_host = self.host.strip("[]")
        target = self.clash_host.strip("[]")
        if ":" in target:
            target = f"[{target}]"
        args = [ssh_path, "-N", "-T"]
        if self.ssh_port is not None:
            args.extend(["-p", str(self.ssh_port)])
        args.extend(
            [
                "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=15",
                "-o", "ServerAliveCountMax=3",
                "-o", "ConnectTimeout=15",
                "-o", "ConnectionAttempts=1",
                "-o", "ControlMaster=no",
                "-o", "ControlPath=none",
                "-o", "StrictHostKeyChecking=accept-new",
            ]
        )
        if not interactive:
            args.extend(["-o", "BatchMode=yes", "-v"])
        destination = f"{self.user}@{destination_host}" if self.user else destination_host
        args.extend(
            [
                "-R", f"127.0.0.1:{self.remote_port}:{target}:{self.clash_port}",
                destination,
            ]
        )
        return args

    @property
    def proxy(self) -> ServerProxy:
        return ServerProxy(self.remote_port, self.proxy_type)

    def server_env(self) -> str:
        return self.proxy.server_env()

    def bashrc_command(self) -> str:
        return self.proxy.bashrc_command()


# ---------------------------------------------------------------------------
# Pure-stdlib Windows System Tray (zero third-party dependencies, 64-bit safe)
# ---------------------------------------------------------------------------

def _build_icon_dib(size: int, badge_rgb: tuple[int, int, int] | None = None) -> bytes:
    """Render the TunnelDesk double-arrow icon (with optional status dot) as 32-bit DIB."""
    pixels = bytearray()
    for j in reversed(range(size)):
        for i in range(size):
            x = (i + 0.5) * 36.0 / size
            y = (j + 0.5) * 36.0 / size
            if badge_rgb is not None:
                dx = x - 29.0
                dy = y - 29.0
                d2 = dx * dx + dy * dy
                if d2 <= 25.0:
                    pixels.extend((badge_rgb[2], badge_rgb[1], badge_rgb[0], 255))
                    continue
                if d2 <= 42.25:
                    pixels.extend((255, 255, 255, 255))
                    continue
            rx, ry = (36.0 - x, 36.0 - y) if y > 18.0 else (x, y)
            edge = max(0.0, 6.0 - rx, rx - 30.0) ** 2 + max(0.0, 6.0 - ry, ry - 30.0) ** 2
            if edge > 25.0:
                pixels.extend((0, 0, 0, 0))
                continue
            arrow = (7.0 <= rx <= 23.0 and abs(ry - 13.0) <= 1.35) or (
                21.0 <= rx <= 29.0 and abs(ry - 13.0) <= 0.65 * (29.0 - rx)
            )
            c = 255 if arrow else 24
            pixels.extend((c, c, c, 255))
    mask = bytes(((size + 31) // 32) * 4 * size)
    header = struct.pack(
        "<IIIHHIIIIII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        len(pixels),
        0,
        0,
        0,
        0,
    )
    return header + bytes(pixels) + mask


class WindowsTray:
    """Lightweight Win32 Notification Area icon using pure ctypes."""

    WM_NULL = 0x0000
    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_QUIT = 0x0012
    WM_APP = 0x8000
    WM_TRAY = WM_APP + 1
    WM_UPDATE = WM_APP + 2
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_CONTEXTMENU = 0x007B

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    MF_STRING = 0x00000000
    MF_GRAYED = 0x00000001
    MF_SEPARATOR = 0x00000800
    TPM_LEFTALIGN = 0x0000
    TPM_BOTTOMALIGN = 0x0020
    TPM_RETURNCMD = 0x0100
    TPM_RIGHTBUTTON = 0x0002

    ID_SHOW = 1001
    ID_COPY = 1002
    ID_TOGGLE = 1003
    ID_EXIT = 1004

    BADGES: dict[str, tuple[int, int, int] | None] = {
        "idle": None,
        "connected": (22, 163, 74),
        "connecting": (217, 119, 6),
        "error": (220, 38, 38),
    }

    def __init__(self, on_action) -> None:
        self._on_action = on_action
        self._lock = threading.Lock()
        self._state = "idle"
        self._tip = "TunnelDesk  ·  未连接"
        self._connected = False
        self._can_copy = False
        self._hwnd = 0
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._available = False
        self._stopped = False
        self._icons: dict[str, int] = {}
        self._wndproc_ref = None
        self._taskbar_msg = 0
        self._show_msg = 0
        self._class_name = f"TunnelDeskTray_{os.getpid()}_{id(self)}"
        if os.name == "nt":
            self._start()

    @property
    def available(self) -> bool:
        return self._available

    def _start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def update(self, state: str, tip: str, *, connected: bool, can_copy: bool) -> None:
        with self._lock:
            self._state = state if state in self.BADGES else "idle"
            self._tip = tip[:127]
            self._connected = connected
            self._can_copy = can_copy
            hwnd = self._hwnd
        if hwnd and not self._stopped:
            try:
                ctypes.windll.user32.PostMessageW(hwnd, self.WM_UPDATE, 0, 0)
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            hwnd = self._hwnd
        if hwnd:
            try:
                ctypes.windll.user32.PostMessageW(hwnd, self.WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)

    def _run(self) -> None:
        try:
            user32 = ctypes.windll.user32
            shell32 = ctypes.windll.shell32
            kernel32 = ctypes.windll.kernel32
            LRESULT = ctypes.c_ssize_t
            WPARAM = ctypes.c_size_t
            LPARAM = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

            class WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                    ("hIconSm", wintypes.HICON),
                ]

            class NOTIFYICONDATAW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT),
                    ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT),
                    ("hIcon", wintypes.HICON),
                    ("szTip", wintypes.WCHAR * 128),
                    ("dwState", wintypes.DWORD),
                    ("dwStateMask", wintypes.DWORD),
                    ("szInfo", wintypes.WCHAR * 256),
                    ("uTimeoutOrVersion", wintypes.UINT),
                    ("szInfoTitle", wintypes.WCHAR * 64),
                    ("dwInfoFlags", wintypes.DWORD),
                ]

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
            user32.DefWindowProcW.restype = LRESULT
            user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
            user32.RegisterClassExW.restype = wintypes.ATOM
            user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
            user32.UnregisterClassW.restype = wintypes.BOOL
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
            ]
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.DestroyWindow.restype = wintypes.BOOL
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL
            user32.PostQuitMessage.argtypes = [ctypes.c_int]
            user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            user32.GetMessageW.restype = wintypes.BOOL
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.restype = LRESULT
            user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
            user32.RegisterWindowMessageW.restype = wintypes.UINT
            user32.CreateIconFromResourceEx.argtypes = [
                ctypes.c_char_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]
            user32.CreateIconFromResourceEx.restype = wintypes.HICON
            user32.DestroyIcon.argtypes = [wintypes.HICON]
            user32.DestroyIcon.restype = wintypes.BOOL
            user32.CreatePopupMenu.restype = wintypes.HMENU
            user32.DestroyMenu.argtypes = [wintypes.HMENU]
            user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            user32.TrackPopupMenu.argtypes = [
                wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
            ]
            user32.TrackPopupMenu.restype = wintypes.BOOL
            shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
            shell32.Shell_NotifyIconW.restype = wintypes.BOOL
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wintypes.HMODULE

            for key, badge in self.BADGES.items():
                dib = _build_icon_dib(32, badge)
                hicon = user32.CreateIconFromResourceEx(dib, len(dib), True, 0x00030000, 32, 32, 0)
                if hicon:
                    self._icons[key] = hicon

            self._taskbar_msg = user32.RegisterWindowMessageW("TaskbarCreated")
            self._show_msg = user32.RegisterWindowMessageW(SHOW_WINDOW_MSG_NAME)
            hinst = kernel32.GetModuleHandleW(None)

            def apply_icon(hwnd: int, action: int) -> bool:
                with self._lock:
                    state = self._state
                    tip = self._tip
                nid = NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                nid.hWnd = hwnd
                nid.uID = 1
                nid.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
                nid.uCallbackMessage = self.WM_TRAY
                nid.hIcon = self._icons.get(state) or self._icons.get("idle") or 0
                nid.szTip = tip
                return bool(shell32.Shell_NotifyIconW(action, ctypes.byref(nid)))

            def show_menu(hwnd: int) -> None:
                with self._lock:
                    tip = self._tip
                    connected = self._connected
                    can_copy = self._can_copy
                menu = user32.CreatePopupMenu()
                if not menu:
                    return
                try:
                    user32.AppendMenuW(menu, self.MF_STRING, self.ID_SHOW, "显示 TunnelDesk")
                    user32.AppendMenuW(menu, self.MF_STRING | self.MF_GRAYED, 0, tip)
                    user32.AppendMenuW(menu, self.MF_SEPARATOR, 0, None)
                    copy_flags = self.MF_STRING if can_copy else (self.MF_STRING | self.MF_GRAYED)
                    user32.AppendMenuW(menu, copy_flags, self.ID_COPY, "复制当前终端命令")
                    user32.AppendMenuW(
                        menu,
                        self.MF_STRING,
                        self.ID_TOGGLE,
                        "断开隧道" if connected else "建立隧道",
                    )
                    user32.AppendMenuW(menu, self.MF_SEPARATOR, 0, None)
                    user32.AppendMenuW(menu, self.MF_STRING, self.ID_EXIT, "退出 TunnelDesk")
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    user32.SetForegroundWindow(hwnd)
                    cmd = user32.TrackPopupMenu(
                        menu,
                        self.TPM_LEFTALIGN | self.TPM_BOTTOMALIGN | self.TPM_RETURNCMD | self.TPM_RIGHTBUTTON,
                        pt.x,
                        pt.y,
                        0,
                        hwnd,
                        None,
                    )
                    user32.PostMessageW(hwnd, self.WM_NULL, 0, 0)
                    if cmd == self.ID_SHOW:
                        self._on_action("show")
                    elif cmd == self.ID_COPY:
                        self._on_action("copy_env")
                    elif cmd == self.ID_TOGGLE:
                        self._on_action("toggle")
                    elif cmd == self.ID_EXIT:
                        self._on_action("exit")
                finally:
                    user32.DestroyMenu(menu)

            def wndproc(hwnd, msg, wparam, lparam):
                if msg == self.WM_TRAY:
                    ev = lparam & 0xFFFF
                    if ev in (self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
                        self._on_action("show")
                    elif ev in (self.WM_RBUTTONUP, self.WM_CONTEXTMENU):
                        show_menu(hwnd)
                    return 0
                if msg == self.WM_UPDATE:
                    apply_icon(hwnd, self.NIM_MODIFY)
                    return 0
                if self._taskbar_msg and msg == self._taskbar_msg:
                    apply_icon(hwnd, self.NIM_ADD)
                    return 0
                if self._show_msg and msg == self._show_msg:
                    self._on_action("show")
                    return 0
                if msg == self.WM_CLOSE:
                    nid = NOTIFYICONDATAW()
                    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                    nid.hWnd = hwnd
                    nid.uID = 1
                    shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(nid))
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == self.WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc_ref = WNDPROC(wndproc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                self._ready.set()
                return
            hwnd = user32.CreateWindowExW(
                0, self._class_name, self._class_name, 0,
                0, 0, 0, 0, None, None, hinst, None,
            )
            if not hwnd:
                user32.UnregisterClassW(self._class_name, hinst)
                self._ready.set()
                return
            with self._lock:
                self._hwnd = hwnd
                stopped = self._stopped
            if stopped:
                user32.DestroyWindow(hwnd)
                user32.UnregisterClassW(self._class_name, hinst)
                self._ready.set()
                return
            self._available = apply_icon(hwnd, self.NIM_ADD)
            self._ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            user32.UnregisterClassW(self._class_name, hinst)
        except Exception:
            self._ready.set()
        finally:
            with self._lock:
                self._hwnd = 0
            for hicon in self._icons.values():
                try:
                    ctypes.windll.user32.DestroyIcon(hicon)
                except Exception:
                    pass
            self._icons.clear()


# ---------------------------------------------------------------------------
# Main Application
# ---------------------------------------------------------------------------

class TunnelDesk:
    def __init__(self, root: tk.Tk, *, enable_tray: bool = True):
        self.root = root
        self.scale = max(1.0, min(2.5, root.winfo_fpixels("1i") / 96.0))
        root.title("TunnelDesk  ·  SSH 反向隧道")
        if os.name == "nt" and getattr(sys, "frozen", False):
            try:
                root.iconbitmap(default=sys.executable)
            except tk.TclError:
                pass
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        width = min(self._dp(1040), max(760, sw - self._dp(40)))
        height = min(self._dp(760), max(580, sh - self._dp(80)))
        min_w = min(self._dp(920), width)
        min_h = min(self._dp(650), height)
        root.geometry(f"{width}x{height}")
        root.minsize(min_w, min_h)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Destroy>", self._on_destroy)
        root.bind("<Map>", self._on_map)

        self.events: queue.Queue[tuple[int, str, object]] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None
        self.session: TunnelConfig | None = None
        self.attempt: TunnelConfig | None = None
        self.active: TunnelConfig | None = None
        self.generation = 0
        self.retry_at = 0.0
        self.retry_count = 0
        self.connected_at = 0.0
        self.started = 0.0
        self.stop_started = 0.0
        self.ever_connected = False
        self.zombie_retries = 0
        self.auto_release_count = 0
        self.auto_releasing = False
        self.dns_failures = 0
        self.timeout_triggered = False
        self.tcp_connected = False
        self.authenticated = False
        self.connect_target = ""
        self.connect_error = ""
        self.last_port: int | None = None
        self.port_tried: set[int] = set()
        self.forward_failed = False
        self.other_forward_failed = False
        self.passphrase_needed = False
        self.password_only = False
        self.fatal = ""
        self.stopping = False
        self.quitting = False
        self.hidden_to_tray = False
        self.ssh_path = shutil.which("ssh") or "ssh"

        self.probe_id = 0
        self.probing = False
        self.clash_ok: bool | None = None
        self.clash_timer: str | None = None
        self.clash_edit_timer: str | None = None
        self.resolve_id = 0
        self.resolve_timer: str | None = None
        self.flash_timer: str | None = None
        self._redraw_timers: list[str] = []
        self._bg_brush: int = 0
        self.ssh_hosts: list[str] = []
        self.profiles: dict[str, dict[str, object]] = {}
        self.active_profile_name = DEFAULT_PROFILE_NAME
        self._loading_profile = False
        self._images: list[tk.PhotoImage] = []
        self.editors: list[tk.Widget] = []

        self.status = tk.StringVar(value="未连接")
        self.tunnel_health = tk.StringVar(value="SSH 未连接")
        self.clash_health = tk.StringVar(value="本机 Clash  ·  检测中")
        self.ssh_resolved_hint = tk.StringVar(value="留空用户与端口时自动沿用 ~/.ssh/config。")
        self.hint = tk.StringVar()
        self.profile_var = tk.StringVar(value=DEFAULT_PROFILE_NAME)
        self.allow_backup = tk.BooleanVar(value=False)
        self.releasing_port = False
        self.verbose_logs = tk.BooleanVar(value=False)
        self.vars = {
            "host": tk.StringVar(),
            "user": tk.StringVar(),
            "ssh_port": tk.StringVar(),
            "clash_host": tk.StringVar(value="127.0.0.1"),
            "clash_port": tk.StringVar(value="7890"),
            "remote_port": tk.StringVar(value="1081"),
            "proxy_type": tk.StringVar(value="HTTP / Mixed"),
        }

        self.tray = WindowsTray(self._tray_callback) if (enable_tray and os.name == "nt") else None
        self._load_settings()
        self._style()
        self._build_ui()
        self._refresh_ssh_hosts()
        self._update_command_preview()
        self._install_win32_bg_brush()
        self._schedule_ssh_resolve(delay=150)

        for name in ("remote_port", "proxy_type"):
            self.vars[name].trace_add("write", self._update_command_preview)
        for name in ("clash_host", "clash_port"):
            self.vars[name].trace_add("write", self._clash_changed)
        for name in ("host", "user", "ssh_port"):
            self.vars[name].trace_add("write", self._ssh_target_changed)

        root.after(80, self._drain_events)
        root.after(250, self._tick)
        self.clash_timer = root.after(300, self._probe_clash_startup)

    def _dp(self, px: int | float) -> int:
        return max(1, round(px * self.scale))

    def _fs(self, px: int) -> int:
        return -max(10, round(px * self.scale))

    def _make_check_image(self, *, checked: bool, disabled: bool = False) -> tk.PhotoImage:
        size = max(14, self._dp(16))
        img = tk.PhotoImage(width=size, height=size)
        bg_fill = "#EAECEF" if disabled else (INK if checked else PANEL)
        border = "#D1D5DB" if disabled else (INK if checked else "#B8BDC7")
        tick = "#9CA3AF" if disabled else PANEL
        for y in range(size):
            row = []
            for x in range(size):
                corner = (x in (0, size - 1)) and (y in (0, size - 1))
                if corner:
                    row.append(PANEL)
                elif x in (0, size - 1) or y in (0, size - 1):
                    row.append(border)
                else:
                    row.append(bg_fill)
            img.put("{" + " ".join(row) + "}", to=(0, y))
        if checked:
            # Draw a crisp checkmark scaled to box size.
            pts = [
                (0.24, 0.52),
                (0.42, 0.70),
                (0.76, 0.30),
            ]
            px_pts = [(p[0] * (size - 1), p[1] * (size - 1)) for p in pts]
            thickness = max(1.1, size * 0.09)

            def dist_seg(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
                vx, vy = b[0] - a[0], b[1] - a[1]
                wx, wy = px - a[0], py - a[1]
                denom = vx * vx + vy * vy
                t = max(0.0, min(1.0, (wx * vx + wy * vy) / denom)) if denom else 0.0
                dx, dy = px - (a[0] + t * vx), py - (a[1] + t * vy)
                return (dx * dx + dy * dy) ** 0.5

            for y in range(2, size - 2):
                for x in range(2, size - 2):
                    if (
                        dist_seg(x, y, px_pts[0], px_pts[1]) <= thickness
                        or dist_seg(x, y, px_pts[1], px_pts[2]) <= thickness
                    ):
                        img.put(tick, to=(x, y))
        self._images.append(img)
        return img

    def _style(self) -> None:
        s = ttk.Style(self.root)
        s.theme_use("clam")
        pad_x, pad_y = self._dp(8), self._dp(6)
        s.configure(".", font=(FONT, self._fs(13)), background=PANEL, foreground=INK)
        s.configure(
            "TEntry",
            padding=(pad_x, pad_y),
            bordercolor=BORDER,
            lightcolor=PANEL,
            darkcolor=PANEL,
            fieldbackground=PANEL,
            insertcolor=INK,
        )
        s.configure(
            "TCombobox",
            padding=(self._dp(7), self._dp(5)),
            bordercolor=BORDER,
            background=PANEL,
            fieldbackground=PANEL,
            lightcolor=PANEL,
            darkcolor=PANEL,
            arrowsize=self._dp(13),
        )
        for entry in ("TEntry", "TCombobox"):
            s.map(
                entry,
                fieldbackground=[("disabled", BG), ("readonly", PANEL)],
                foreground=[("disabled", MUTED)],
                bordercolor=[("focus", INK)],
            )

        # Custom crisp checkmark indicator replacing clam's confusing X cross.
        img_off = self._make_check_image(checked=False)
        img_on = self._make_check_image(checked=True)
        img_off_dis = self._make_check_image(checked=False, disabled=True)
        img_on_dis = self._make_check_image(checked=True, disabled=True)
        elem_name = f"TDCheck.indicator.{id(self)}"
        try:
            s.element_create(
                elem_name,
                "image",
                img_off,
                ("selected", "disabled", img_on_dis),
                ("disabled", img_off_dis),
                ("selected", img_on),
                width=img_off.width() + self._dp(6),
                sticky="w",
            )
            s.layout(
                "TD.TCheckbutton",
                [
                    (
                        "Checkbutton.padding",
                        {
                            "sticky": "nswe",
                            "children": [
                                (elem_name, {"side": "left", "sticky": ""}),
                                (
                                    "Checkbutton.focus",
                                    {
                                        "side": "left",
                                        "sticky": "w",
                                        "children": [("Checkbutton.label", {"sticky": "nswe"})],
                                    },
                                ),
                            ],
                        },
                    )
                ],
            )
        except tk.TclError:
            pass
        s.configure("TD.TCheckbutton", background=PANEL, foreground=INK, font=(FONT, self._fs(12)))
        s.map("TD.TCheckbutton", background=[("active", PANEL)], foreground=[("disabled", MUTED)])

        btn_specs = (
            ("TButton", "#EFEFF1", INK, "#E4E4E7", False),
            ("Primary.TButton", INK, PANEL, "#323238", True),
            ("Danger.TButton", ERR, PANEL, "#B91C1C", True),
        )
        for name, bg, fg, hover, bold in btn_specs:
            s.configure(
                name,
                font=(FONT, self._fs(13), "bold") if bold else (FONT, self._fs(13)),
                padding=(self._dp(12), self._dp(8)),
                foreground=fg,
                background=bg,
                borderwidth=0,
                anchor="center",
            )
            s.map(
                name,
                background=[("disabled", "#EAECEF"), ("pressed", "#52525B"), ("active", hover)],
                foreground=[("disabled", "#9CA3AF"), ("pressed", PANEL)],
            )
        s.configure("Small.TButton", padding=(self._dp(9), self._dp(6)), font=(FONT, self._fs(12)))
        s.configure("Tiny.TButton", padding=(self._dp(8), self._dp(4)), font=(FONT, self._fs(11)))
        s.configure(
            "TScrollbar",
            arrowsize=self._dp(11),
            gripcount=0,
            troughcolor=PANEL,
            background=LINE,
            bordercolor=PANEL,
            lightcolor=LINE,
            darkcolor=LINE,
        )

    def _label(self, parent, text, size=13, color=INK, bold=False, family=FONT, **kwargs):
        return tk.Label(
            parent,
            text=text,
            bg=parent.cget("bg"),
            fg=color,
            font=(family, self._fs(size), "bold" if bold else "normal"),
            bd=0,
            padx=0,
            pady=0,
            anchor="w",
            **kwargs,
        )

    def _entry(self, parent, name, label, column, width=1, kind="entry", values=()):
        group = tk.Frame(parent, bg=PANEL)
        group.grid(
            row=0,
            column=column,
            columnspan=width,
            sticky="ew",
            padx=(0 if column == 0 else self._dp(10), 0),
        )
        self._label(group, label, 12, MUTED).pack(anchor="w", pady=(0, self._dp(4)))
        args = dict(textvariable=self.vars[name], width=5, font=(FONT, self._fs(13)))
        if kind == "readonly_combo":
            field = ttk.Combobox(group, **args, values=values, state="readonly")
        elif kind == "combo":
            field = ttk.Combobox(group, **args, values=values)
        else:
            field = ttk.Entry(group, **args)
        field.pack(fill="x")
        self.editors.append(field)
        return field

    def _build_ui(self) -> None:
        # ---- Header ----
        header = tk.Frame(self.root, bg=PANEL, padx=self._dp(24), pady=self._dp(13))
        header.pack(fill="x")
        logo_sz = self._dp(34)
        logo = tk.Canvas(header, width=logo_sz, height=logo_sz, bg=INK, highlightthickness=0)
        logo.pack(side="left", padx=(0, self._dp(12)))
        s = logo_sz / 36.0
        for x, y, d in ((8, 13, 20), (28, 23, -20)):
            logo.create_line(
                x * s,
                y * s,
                (x + d) * s,
                y * s,
                fill=PANEL,
                width=max(2, round(2 * s)),
                arrow="last",
                arrowshape=(6 * s, 6 * s, 3 * s),
            )
        self._label(header, "TunnelDesk", 22, bold=True, family="Segoe UI").pack(side="left")
        self._label(header, "SSH 反向隧道  ·  本地 Clash 代理", 12, MUTED).pack(
            side="left", padx=self._dp(14), pady=(self._dp(4), 0)
        )

        if self.tray and self.tray.available:
            self.tray_button = ttk.Button(
                header, text="最小化到托盘", style="Tiny.TButton", command=self.hide_to_tray
            )
            self.tray_button.pack(side="right", padx=(self._dp(12), 0))
        else:
            self.tray_button = None

        self.status_pill = tk.Frame(header, bg=IDLE_BG, padx=self._dp(10), pady=self._dp(4))
        self.status_pill.pack(side="right")
        self.dot = tk.Label(
            self.status_pill,
            text="●",
            bg=IDLE_BG,
            fg=IDLE,
            font=("Segoe UI", self._fs(12)),
            bd=0,
        )
        self.dot.pack(side="left", padx=(0, self._dp(6)))
        self.status_label = tk.Label(
            self.status_pill,
            textvariable=self.status,
            bg=IDLE_BG,
            fg=INK,
            font=(FONT, self._fs(12), "bold"),
            bd=0,
        )
        self.status_label.pack(side="left")
        tk.Frame(self.root, height=1, bg=LINE).pack(fill="x")

        # ---- Top Sponsor / Announcement Banner ----
        self.promo_banner = tk.Frame(self.root, bg="#F8FAFC", padx=self._dp(24), pady=self._dp(7))
        self.promo_banner.pack(fill="x")
        tk.Label(
            self.promo_banner,
            text="赞助 · 推荐",
            bg="#E2E8F0",
            fg="#334155",
            font=(FONT, self._fs(11), "bold"),
            padx=self._dp(7),
            pady=self._dp(2),
            bd=0,
        ).pack(side="left", padx=(0, self._dp(14)))
        for idx, (title, display, url) in enumerate(PROMO_LINKS):
            if idx > 0:
                tk.Label(
                    self.promo_banner,
                    text="|",
                    bg="#F8FAFC",
                    fg="#CBD5E1",
                    font=(FONT, self._fs(12)),
                    bd=0,
                ).pack(side="left", padx=self._dp(14))
            item = tk.Frame(self.promo_banner, bg="#F8FAFC", cursor="hand2")
            item.pack(side="left")
            title_lbl = tk.Label(
                item,
                text=title,
                bg="#F8FAFC",
                fg=INK,
                font=(FONT, self._fs(12)),
                cursor="hand2",
                bd=0,
            )
            title_lbl.pack(side="left", padx=(0, self._dp(6)))
            url_lbl = tk.Label(
                item,
                text=f"{display} ↗",
                bg="#F8FAFC",
                fg="#2563EB",
                font=(MONO, self._fs(12), "bold"),
                cursor="hand2",
                bd=0,
            )
            url_lbl.pack(side="left")
            for w in (item, title_lbl, url_lbl):
                w.bind("<Button-1>", lambda _e, target=url: self._open_url(target))
                w.bind(
                    "<Enter>",
                    lambda _e, lbl=url_lbl: lbl.configure(
                        fg="#1D4ED8", font=(MONO, self._fs(12), "bold", "underline")
                    ),
                )
                w.bind(
                    "<Leave>",
                    lambda _e, lbl=url_lbl: lbl.configure(
                        fg="#2563EB", font=(MONO, self._fs(12), "bold")
                    ),
                )
        close_lbl = tk.Label(
            self.promo_banner,
            text="×",
            bg="#F8FAFC",
            fg="#94A3B8",
            font=(FONT, self._fs(14)),
            cursor="hand2",
            padx=self._dp(4),
            bd=0,
        )
        close_lbl.pack(side="right")
        close_lbl.bind("<Button-1>", lambda _e: self._dismiss_promo_banner())
        close_lbl.bind("<Enter>", lambda _e: close_lbl.configure(fg=INK, bg="#E2E8F0"))
        close_lbl.bind("<Leave>", lambda _e: close_lbl.configure(fg="#94A3B8", bg="#F8FAFC"))
        self.promo_divider = tk.Frame(self.root, height=1, bg=LINE)
        self.promo_divider.pack(fill="x")

        # ---- Main body ----
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=self._dp(18), pady=(self._dp(12), self._dp(14)))
        body.columnconfigure(0, weight=53, uniform="sides")
        body.columnconfigure(1, weight=47, uniform="sides")
        body.rowconfigure(1, weight=1)

        # ---- Left Card: Connection Form ----
        form = tk.Frame(body, bg=PANEL, padx=self._dp(20), pady=self._dp(16))
        form.grid(row=0, column=0, sticky="nsew", padx=(0, self._dp(8)))

        top_bar = tk.Frame(form, bg=PANEL)
        top_bar.pack(fill="x")
        self._label(top_bar, "连接设置", 16, bold=True).pack(side="left")

        prof_bar = tk.Frame(top_bar, bg=PANEL)
        prof_bar.pack(side="right")
        self.profile_combo = ttk.Combobox(
            prof_bar,
            textvariable=self.profile_var,
            state="readonly",
            width=14,
            font=(FONT, self._fs(12)),
            values=tuple(self.profiles.keys()),
        )
        self.profile_combo.pack(side="left")
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_selected)
        self.new_profile_btn = ttk.Button(
            prof_bar, text="+ 新建", style="Tiny.TButton", command=self.new_profile
        )
        self.new_profile_btn.pack(side="left", padx=(self._dp(6), 0))
        self.del_profile_btn = ttk.Button(
            prof_bar, text="删除", style="Tiny.TButton", command=self.delete_profile
        )
        self.del_profile_btn.pack(side="left", padx=(self._dp(4), 0))
        self.editors.extend((self.profile_combo, self.new_profile_btn, self.del_profile_btn))

        def row(weights, gap=14):
            frame = tk.Frame(form, bg=PANEL)
            frame.pack(fill="x", pady=(self._dp(gap), 0))
            for idx, weight in enumerate(weights):
                frame.columnconfigure(idx, weight=weight, uniform="fields")
            return frame

        server = row((46, 27, 27), 14)
        self.host_combo = self._entry(server, "host", "服务器 IP、域名或 SSH 别名", 0, kind="combo")
        self.host_combo.bind("<<ComboboxSelected>>", self._on_ssh_alias_picked)
        self._entry(server, "user", "SSH 用户（选填）", 1)
        self._entry(server, "ssh_port", "SSH 端口（选填）", 2)

        self.resolved_label = self._label(
            form, "", 11, MUTED, textvariable=self.ssh_resolved_hint
        )
        self.resolved_label.pack(anchor="w", pady=(self._dp(5), 0))

        local = tk.Frame(form, bg=PANEL)
        local.pack(fill="x", pady=(self._dp(12), 0))
        local.columnconfigure(0, weight=38, uniform="local_fields")
        local.columnconfigure(1, weight=24, uniform="local_fields")
        local.columnconfigure(2, weight=0)
        local.columnconfigure(3, weight=38, uniform="local_fields")
        self._entry(local, "clash_host", "本机 Clash 地址", 0)
        self._entry(local, "clash_port", "本机端口", 1)
        self.detect_clash_btn = ttk.Button(
            local, text="检测", style="Small.TButton", width=5, command=self.auto_detect_clash
        )
        self.detect_clash_btn.grid(row=0, column=2, sticky="s", padx=(self._dp(6), 0))
        self._entry(local, "proxy_type", "代理类型", 3, kind="readonly_combo", values=("HTTP / Mixed", "SOCKS5"))
        self.editors.append(self.detect_clash_btn)

        remote = tk.Frame(form, bg=PANEL)
        remote.pack(fill="x", pady=(self._dp(14), 0))
        remote.columnconfigure(0, weight=1)
        self._entry(remote, "remote_port", "服务器代理端口（首选）", 0)
        self.prev_port_button = ttk.Button(
            remote, text="-1", style="Small.TButton", width=3, command=self.prev_port
        )
        self.prev_port_button.grid(row=0, column=1, sticky="s", padx=(self._dp(6), 0))
        self.next_port_button = ttk.Button(
            remote, text="+1", style="Small.TButton", width=3, command=self.next_port
        )
        self.next_port_button.grid(row=0, column=2, sticky="s", padx=(self._dp(4), 0))
        self.release_port_button = ttk.Button(
            remote, text="释放占用", style="Small.TButton", width=8, command=self.release_port
        )
        self.release_port_button.grid(row=0, column=3, sticky="s", padx=(self._dp(8), 0))

        backup_row = tk.Frame(form, bg=PANEL)
        backup_row.pack(fill="x", pady=(self._dp(8), 0))
        self.backup_button = ttk.Checkbutton(
            backup_row, style="TD.TCheckbutton", variable=self.allow_backup
        )
        self.backup_button.pack(anchor="w")
        self.editors.extend((self.prev_port_button, self.next_port_button, self.backup_button))

        self._label(
            form,
            "后台通过本机 OpenSSH 免密/ssh-agent 登录；需输密码请点「复制 SSH 命令」。",
            11,
            MUTED,
        ).pack(anchor="w", pady=(self._dp(14), 0))

        controls = tk.Frame(form, bg=PANEL)
        controls.pack(side="bottom", fill="x", pady=(self._dp(16), 0))
        self.copy_command_button = ttk.Button(
            controls, text="复制 SSH 命令", command=self.copy_command
        )
        self.copy_command_button.pack(side="right", padx=(self._dp(10), 0))
        self.connect_button = ttk.Button(
            controls, text="建立隧道", style="Primary.TButton", command=self.connect
        )
        self.connect_button.pack(fill="x", expand=True)

        # ---- Right Card: Server Commands ----
        side = tk.Frame(body, bg=PANEL, padx=self._dp(20), pady=self._dp(16))
        side.grid(row=0, column=1, sticky="nsew", padx=(self._dp(8), 0))
        title = tk.Frame(side, bg=PANEL)
        title.pack(fill="x")
        self._label(title, "服务器终端命令", 16, bold=True).pack(side="left")
        self.port_state = tk.Label(
            title,
            text="",
            bg=IDLE_BG,
            fg=MUTED,
            font=(FONT, self._fs(11), "bold"),
            padx=self._dp(8),
            pady=self._dp(2),
            bd=0,
        )
        self.port_state.pack(side="right")

        self.endpoint = self._label(side, "", 22, bold=True, family=MONO)
        self.endpoint.pack(anchor="w", pady=(self._dp(10), self._dp(8)))

        self.env_text = tk.Text(
            side,
            width=1,
            height=6,
            wrap="word",
            relief="flat",
            bd=0,
            bg=CODE_BG,
            fg=CODE_FG,
            padx=self._dp(12),
            pady=self._dp(9),
            spacing1=self._dp(1),
            spacing2=self._dp(2),
            spacing3=self._dp(1),
            font=(MONO, self._fs(11)),
            state="disabled",
            takefocus=False,
        )
        self.env_text.pack(fill="both", expand=True)

        self.copy_env_button = ttk.Button(
            side, text="复制当前终端命令", style="TButton", command=self.copy_env
        )
        self.copy_env_button.pack(fill="x", pady=(self._dp(10), self._dp(6)))

        util_row = tk.Frame(side, bg=PANEL)
        util_row.pack(fill="x")
        util_row.columnconfigure(0, weight=1, uniform="util")
        util_row.columnconfigure(1, weight=1, uniform="util")
        self.copy_unset_button = ttk.Button(
            util_row, text="复制关闭代理", style="Small.TButton", command=self.copy_unset
        )
        self.copy_unset_button.grid(row=0, column=0, sticky="ew", padx=(0, self._dp(4)))
        self.copy_test_button = ttk.Button(
            util_row, text="复制测试命令", style="Small.TButton", command=self.copy_test
        )
        self.copy_test_button.grid(row=0, column=1, sticky="ew", padx=(self._dp(4), 0))

        self.hint_label = self._label(side, "", 11, MUTED, textvariable=self.hint)
        self.hint_label.pack(anchor="w", pady=(self._dp(7), 0))

        tk.Frame(side, bg=LINE, height=1).pack(fill="x", pady=(self._dp(12), self._dp(10)))

        persist_row = tk.Frame(side, bg=PANEL)
        persist_row.pack(fill="x")
        self.bash_button = ttk.Button(
            persist_row,
            text="复制 Bash / Zsh 持久配置",
            style="Small.TButton",
            command=self.copy_bashrc,
        )
        self.bash_button.pack(side="left", fill="x", expand=True)
        self.uninstall_bash_button = ttk.Button(
            persist_row,
            text="复制卸载",
            style="Small.TButton",
            command=self.copy_uninstall_bashrc,
        )
        self.uninstall_bash_button.pack(side="right", padx=(self._dp(8), 0))
        self._label(
            side,
            "端口监听时新终端自动启用，内置 td_proxy_on / td_proxy_off。",
            11,
            MUTED,
        ).pack(anchor="w", pady=(self._dp(6), 0))

        # ---- Bottom Card: Logs ----
        logs = tk.Frame(body, bg=PANEL, padx=self._dp(20), pady=self._dp(12))
        logs.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(self._dp(14), 0))
        bar = tk.Frame(logs, bg=PANEL)
        bar.pack(fill="x")
        self._label(bar, "运行日志", 14, bold=True).pack(side="left")
        self.verbose_check = ttk.Checkbutton(
            bar, text="详细 SSH 日志", style="TD.TCheckbutton", variable=self.verbose_logs
        )
        self.verbose_check.pack(side="left", padx=(self._dp(14), 0))
        ttk.Button(bar, text="复制日志", style="Tiny.TButton", command=self.copy_logs).pack(
            side="left", padx=(self._dp(10), 0)
        )
        ttk.Button(bar, text="清空", style="Tiny.TButton", command=self.clear_logs).pack(
            side="left", padx=(self._dp(4), 0)
        )

        self.clash_health_label = self._label(
            bar, "", 12, MUTED, textvariable=self.clash_health, cursor="hand2"
        )
        self.clash_health_label.pack(side="right")
        self.clash_health_label.bind("<Button-1>", lambda _e: self._trigger_clash_probe(manual=True))
        self.tunnel_health_label = self._label(
            bar, "", 12, MUTED, textvariable=self.tunnel_health
        )
        self.tunnel_health_label.pack(side="right", padx=(0, self._dp(18)))

        tk.Frame(logs, bg=LINE, height=1).pack(fill="x", pady=(self._dp(8), self._dp(6)))
        log_wrap = tk.Frame(logs, bg=PANEL)
        log_wrap.pack(fill="both", expand=True)
        self.log_box = tk.Text(
            log_wrap,
            width=1,
            height=6,
            wrap="word",
            bg=PANEL,
            fg=INK,
            relief="flat",
            bd=0,
            spacing1=self._dp(2),
            spacing3=self._dp(2),
            font=(FONT, self._fs(12)),
            state="disabled",
        )
        self.log_box.tag_configure("time", foreground=MUTED, font=(MONO, self._fs(12)))
        self.log_box.tag_configure("ok", foreground=OK)
        self.log_box.tag_configure("warn", foreground=WARN)
        self.log_box.tag_configure("err", foreground=ERR)
        self.log_box.tag_configure("debug", foreground=MUTED, font=(MONO, self._fs(11)))
        scrollbar = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.log_box.pack(side="left", fill="both", expand=True)
        self._log("就绪。支持直接选 ~/.ssh/config 别名；建立隧道后再复制服务器命令即可。")

    def _open_url(self, url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as exc:
            self._log(f"无法打开链接 {url}：{exc}", "warn")

    def _dismiss_promo_banner(self) -> None:
        if getattr(self, "promo_banner", None) is not None:
            self.promo_banner.pack_forget()
        if getattr(self, "promo_divider", None) is not None:
            self.promo_divider.pack_forget()

    # ---- Profiles & Settings ----

    def _default_profile_dict(self) -> dict[str, object]:
        return dict(DEFAULT_PROFILE)

    def _sanitize_profile(self, raw: object) -> dict[str, object]:
        prof = self._default_profile_dict()
        if not isinstance(raw, dict):
            return prof
        for key in PROFILE_TEXT_KEYS:
            if key in raw and raw[key] is not None:
                prof[key] = str(raw[key])
        if prof["proxy_type"] not in ("HTTP / Mixed", "SOCKS5"):
            prof["proxy_type"] = "HTTP / Mixed"
        prof["allow_backup"] = raw.get("allow_backup", False) is True
        return prof

    def _snapshot_current_profile(self) -> dict[str, object]:
        data: dict[str, object] = {key: var.get() for key, var in self.vars.items()}
        data["allow_backup"] = self.allow_backup.get()
        return data

    def _apply_profile_to_vars(self, prof: dict[str, object]) -> None:
        self._loading_profile = True
        try:
            for key in PROFILE_TEXT_KEYS:
                self.vars[key].set(str(prof.get(key, DEFAULT_PROFILE[key])))
            self.allow_backup.set(prof.get("allow_backup", False) is True)
        finally:
            self._loading_profile = False

    def _load_settings(self) -> None:
        self.profiles = {DEFAULT_PROFILE_NAME: self._default_profile_dict()}
        self.active_profile_name = DEFAULT_PROFILE_NAME
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            self._apply_profile_to_vars(self.profiles[DEFAULT_PROFILE_NAME])
            return
        if not isinstance(data, dict):
            self._apply_profile_to_vars(self.profiles[DEFAULT_PROFILE_NAME])
            return
        if isinstance(data.get("profiles"), dict) and data["profiles"]:
            loaded: dict[str, dict[str, object]] = {}
            for name, raw in data["profiles"].items():
                clean_name = str(name).strip()
                if clean_name:
                    loaded[clean_name] = self._sanitize_profile(raw)
            if loaded:
                self.profiles = loaded
                active = str(data.get("active_profile", "")).strip()
                self.active_profile_name = active if active in self.profiles else next(iter(self.profiles))
        else:
            # Backward-compatible migration from v1 flat settings.json (ignores legacy key_file).
            migrated = self._sanitize_profile(data)
            host_label = str(migrated.get("host", "")).strip()
            name = host_label if host_label else DEFAULT_PROFILE_NAME
            self.profiles = {name: migrated}
            self.active_profile_name = name
        self.profile_var.set(self.active_profile_name)
        self._apply_profile_to_vars(self.profiles[self.active_profile_name])

    def _save_settings(self) -> None:
        try:
            self.profiles[self.active_profile_name] = self._snapshot_current_profile()
            CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 2,
                "active_profile": self.active_profile_name,
                "profiles": self.profiles,
            }
            CONFIG_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self._log(f"无法保存设置：{exc}", "warn")

    def _refresh_profile_combo(self) -> None:
        self.profile_combo.configure(values=tuple(self.profiles.keys()))
        self.profile_var.set(self.active_profile_name)

    def _on_profile_selected(self, _event=None) -> None:
        if self.session:
            self.profile_var.set(self.active_profile_name)
            return
        selected = self.profile_var.get()
        if selected not in self.profiles or selected == self.active_profile_name:
            return
        self.profiles[self.active_profile_name] = self._snapshot_current_profile()
        self.active_profile_name = selected
        self._apply_profile_to_vars(self.profiles[selected])
        self._save_settings()
        self._update_command_preview()
        self._schedule_ssh_resolve(delay=100)
        self._clash_changed()
        self._log(f"已切换配置预设：{selected}")

    def new_profile(self) -> None:
        if self.session:
            return
        name = simpledialog.askstring("新建配置预设", "输入预设名称（例如 实验室-A100）：", parent=self.root)
        if not name:
            return
        clean = name.strip()
        if not clean:
            return
        self.profiles[self.active_profile_name] = self._snapshot_current_profile()
        if clean in self.profiles:
            messagebox.showinfo("预设已存在", f"已切换到现有预设「{clean}」。", parent=self.root)
        else:
            # Copy Clash settings from current profile, keep server blank for quick entry.
            fresh = self._default_profile_dict()
            fresh["clash_host"] = self.vars["clash_host"].get().strip() or "127.0.0.1"
            fresh["clash_port"] = self.vars["clash_port"].get().strip() or "7890"
            fresh["proxy_type"] = self.vars["proxy_type"].get() or "HTTP / Mixed"
            self.profiles[clean] = fresh
        self.active_profile_name = clean
        self._apply_profile_to_vars(self.profiles[clean])
        self._refresh_profile_combo()
        self._save_settings()
        self._update_command_preview()
        self._schedule_ssh_resolve(delay=100)
        self._log(f"已创建配置预设：{clean}")

    def delete_profile(self) -> None:
        if self.session:
            return
        if len(self.profiles) <= 1:
            if not messagebox.askyesno("重置配置", "当前仅剩一个预设，是否重置为默认值？", parent=self.root):
                return
            self.profiles = {DEFAULT_PROFILE_NAME: self._default_profile_dict()}
            self.active_profile_name = DEFAULT_PROFILE_NAME
        else:
            if not messagebox.askyesno("删除预设", f"确定删除预设「{self.active_profile_name}」？", parent=self.root):
                return
            del self.profiles[self.active_profile_name]
            self.active_profile_name = next(iter(self.profiles))
        self._apply_profile_to_vars(self.profiles[self.active_profile_name])
        self._refresh_profile_combo()
        self._save_settings()
        self._update_command_preview()
        self._schedule_ssh_resolve(delay=100)
        self._log(f"当前预设：{self.active_profile_name}")

    # ---- SSH Config Discovery & Resolution ----

    def _refresh_ssh_hosts(self) -> None:
        self.ssh_hosts = list_ssh_hosts()
        self.host_combo.configure(values=tuple(self.ssh_hosts))

    def _on_ssh_alias_picked(self, _event=None) -> None:
        # When picking a ~/.ssh/config alias from dropdown, clear user/port so SSH config is honored.
        if self.session:
            return
        host = self.vars["host"].get().strip()
        if host in self.ssh_hosts:
            self.vars["user"].set("")
            self.vars["ssh_port"].set("")
            self._schedule_ssh_resolve(delay=50)

    def _ssh_target_changed(self, *_: object) -> None:
        if self._loading_profile:
            return
        self._schedule_ssh_resolve(delay=350)

    def _schedule_ssh_resolve(self, delay: int = 350) -> None:
        if self.resolve_timer:
            try:
                self.root.after_cancel(self.resolve_timer)
            except tk.TclError:
                pass
            self.resolve_timer = None
        self.resolve_id += 1
        rid = self.resolve_id
        self.resolve_timer = self.root.after(delay, lambda: self._start_ssh_resolve(rid))

    def _start_ssh_resolve(self, rid: int) -> None:
        self.resolve_timer = None
        host = self.vars["host"].get().strip()
        user = self.vars["user"].get().strip()
        port_raw = self.vars["ssh_port"].get().strip()
        if not host:
            self.ssh_resolved_hint.set("留空用户与端口时自动沿用 ~/.ssh/config。")
            return
        if not valid_host(host):
            self.ssh_resolved_hint.set("服务器地址格式无效。")
            return
        if not valid_user(user):
            self.ssh_resolved_hint.set("SSH 用户名格式无效。")
            return
        port: int | None = None
        if port_raw:
            try:
                port = parse_port(port_raw, "SSH 端口")
            except ValueError:
                self.ssh_resolved_hint.set("SSH 端口无效（需为 1-65535，或留空）。")
                return
        ssh = shutil.which("ssh")
        if not ssh:
            return
        threading.Thread(
            target=self._resolve_worker,
            args=(rid, ssh, host, user, port),
            daemon=True,
        ).start()

    def _resolve_worker(self, rid: int, ssh: str, host: str, user: str, port: int | None) -> None:
        info = resolve_ssh_config(ssh, host, user, port)
        self.events.put((rid, "ssh_resolve", info))

    def _handle_ssh_resolved(self, info: dict[str, str]) -> None:
        if not info:
            self.ssh_resolved_hint.set("留空用户与端口时自动沿用 ~/.ssh/config。")
            return
        hostname = info.get("hostname", "")
        user = info.get("user", "")
        port = info.get("port", "22")
        parts = [f"实际连接：{user}@{hostname}:{port}" if user else f"实际连接：{hostname}:{port}"]
        if info.get("proxyjump") and info["proxyjump"].lower() != "none":
            parts.append(f"跳板 {info['proxyjump']}")
        if info.get("localforward") or info.get("remoteforward"):
            parts.append("注意：~/.ssh/config 含额外端口转发")
        self.ssh_resolved_hint.set("  ·  ".join(parts))

    # ---- Config & Proxy Helpers ----

    def _get_config(self) -> TunnelConfig:
        host = self.vars["host"].get().strip()
        user = self.vars["user"].get().strip()
        ssh_port_raw = self.vars["ssh_port"].get().strip()
        clash_host = self.vars["clash_host"].get().strip()
        if not valid_host(host):
            raise ValueError("请填写有效的服务器 IP、域名或 SSH 别名。")
        if not valid_user(user):
            raise ValueError("SSH 用户名格式不正确（留空将沿用 ~/.ssh/config）。")
        ssh_port = parse_port(ssh_port_raw, "SSH 端口") if ssh_port_raw else None
        if not valid_host(clash_host):
            raise ValueError("本地 Clash 地址格式不正确。")
        proxy_type = "SOCKS5" if self.vars["proxy_type"].get() == "SOCKS5" else "HTTP"
        return TunnelConfig(
            host=host,
            user=user,
            ssh_port=ssh_port,
            clash_host=clash_host,
            clash_port=parse_port(self.vars["clash_port"].get(), "Clash 本地端口"),
            remote_port=parse_port(self.vars["remote_port"].get(), "服务器代理端口"),
            proxy_type=proxy_type,
        )

    def _preview_proxy(self) -> ServerProxy:
        port = parse_port(self.vars["remote_port"].get(), "服务器代理端口")
        kind = "SOCKS5" if self.vars["proxy_type"].get() == "SOCKS5" else "HTTP"
        return ServerProxy(port, kind)

    def _copy_target(self) -> ServerProxy | None:
        if self.session:
            if self.active and not self.stopping and self.process and self.process.poll() is None:
                return self.active.proxy
            return None
        try:
            return self._preview_proxy()
        except ValueError:
            return None

    def _backup_range_text(self, preferred: int) -> str:
        if not 0 < preferred < 65535:
            return "无可用备用端口"
        end_port = min(65535, preferred + BACKUP_PORT_TRIES)
        if end_port == preferred + 1:
            return f"占用时顺延 {end_port}"
        return f"占用时顺延 {preferred + 1}–{end_port}"

    def _update_command_preview(self, *_: object) -> None:
        if self._loading_profile:
            return
        if self.flash_timer:
            try:
                self.root.after_cancel(self.flash_timer)
            except tk.TclError:
                pass
            self.flash_timer = None
        try:
            preferred = self._preview_proxy().remote_port
        except ValueError:
            preferred = 0
        can_backup = 0 < preferred < 65535
        self.backup_button.configure(text=self._backup_range_text(preferred))
        self.backup_button.configure(state="normal" if can_backup and not self.session else "disabled")
        self.next_port_button.configure(state="normal" if can_backup and not self.session else "disabled")
        self.prev_port_button.configure(
            state="normal" if preferred > 1 and not self.session else "disabled"
        )
        can_release = (
            1 <= preferred <= 65535
            and not self.releasing_port
            and not self.auto_releasing
            and (not self.session or (self.active is not None and self.active.remote_port != preferred))
        )
        self.release_port_button.configure(
            state="normal" if can_release else "disabled",
            text="释放中…" if self.releasing_port else "释放占用",
        )

        proxy = self._copy_target()
        if proxy:
            if self.active:
                is_backup = proxy.remote_port != preferred
                badge_text = "SSH 已确认 · 备用端口" if is_backup else "SSH 已确认"
                badge_fg = WARN if is_backup else OK
                badge_bg = WARN_BG if is_backup else OK_BG
            else:
                badge_text, badge_fg, badge_bg = "未连接 · 命令预览", MUTED, IDLE_BG
            address = f"127.0.0.1:{proxy.remote_port}"
            command = proxy.server_env()
            if self.active and proxy.remote_port != preferred:
                hint = f"已顺延至 {proxy.remote_port}，请在服务器终端重新粘贴命令。"
            elif proxy.proxy_type == "SOCKS5":
                hint = "提示：Clash 混合端口建议用 HTTP / Mixed；pip/npm/apt 等多不支持纯 SOCKS5。"
            else:
                hint = "已含 no_proxy 放行本地服务；粘贴到服务器终端回车即可生效。"
        elif self.session:
            badge_text, badge_fg, badge_bg = "等待确认", WARN, WARN_BG
            address = "127.0.0.1:—"
            command = "SSH 确认转发端口后，命令将在这里显示。"
            hint = "隧道尚未就绪，请稍候。"
        else:
            badge_text, badge_fg, badge_bg = "端口无效", ERR, ERR_BG
            address = "127.0.0.1:—"
            command = "请填写 1 到 65535 之间的服务器代理端口。"
            hint = "请输入有效的端口号。"

        self.port_state.configure(text=badge_text, fg=badge_fg, bg=badge_bg)
        self.endpoint.configure(text=address)
        self.env_text.configure(state="normal")
        self.env_text.delete("1.0", "end")
        self.env_text.insert("1.0", command)
        self.env_text.configure(state="disabled")
        self.hint.set(hint)

        # Primary visual focus: "建立隧道" before connect, "复制当前终端命令" once connected.
        self.copy_env_button.configure(
            state="normal" if proxy else "disabled",
            text="复制当前终端命令",
            style="Primary.TButton" if (proxy and self.active) else "TButton",
        )
        self.copy_unset_button.configure(state="normal", text="复制关闭代理")
        self.copy_test_button.configure(state="normal" if proxy else "disabled", text="复制测试命令")
        self.bash_button.configure(state="normal" if proxy else "disabled", text="复制 Bash / Zsh 持久配置")
        self.uninstall_bash_button.configure(state="normal", text="复制卸载")
        self.copy_command_button.configure(state="normal", text="复制 SSH 命令")
        self._sync_tray()

    # ---- Logging & Status ----

    def _log(self, message: str, level: str = "") -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", time.strftime("%H:%M:%S") + "  ", "time")
        if level:
            self.log_box.insert("end", message + "\n", level)
        else:
            self.log_box.insert("end", message + "\n")
        if int(self.log_box.index("end-1c").split(".")[0]) > 601:
            self.log_box.delete("1.0", "2.0")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def clear_logs(self) -> None:
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def copy_logs(self) -> None:
        text = self.log_box.get("1.0", "end-1c").strip()
        if not text:
            return
        self._copy(text, "已复制运行日志到剪贴板。")

    def _set_status(self, value: str, state: str = "idle") -> None:
        self.status.set(value)
        palette = {
            "connected": (OK, OK_BG, OK),
            "connecting": (WARN, WARN_BG, WARN),
            "error": (ERR, ERR_BG, ERR),
            "idle": (IDLE, IDLE_BG, INK),
        }
        dot_fg, pill_bg, text_fg = palette.get(state, palette["idle"])
        self.status_pill.configure(bg=pill_bg)
        self.dot.configure(fg=dot_fg, bg=pill_bg)
        self.status_label.configure(fg=text_fg, bg=pill_bg)
        self._status_kind = state
        self._sync_tray()

    def _sync_tray(self) -> None:
        if not self.tray or not self.tray.available:
            return
        kind = getattr(self, "_status_kind", "idle")
        if self.active and self.clash_ok is False:
            kind = "error"
        tip = f"TunnelDesk  ·  {self.status.get()}"
        self.tray.update(
            kind,
            tip,
            connected=self.session is not None,
            can_copy=self._copy_target() is not None,
        )

    def _tray_callback(self, action: str) -> None:
        self.events.put((0, "tray", action))

    def _lock_form(self, locked: bool) -> None:
        for widget in self.editors:
            if isinstance(widget, ttk.Combobox):
                state = "normal" if widget is self.host_combo else "readonly"
            else:
                state = "normal"
            widget.configure(state="disabled" if locked else state)
        if locked:
            self.connect_button.configure(
                text="断开隧道", style="Danger.TButton", command=self.disconnect, state="normal"
            )
        else:
            self.connect_button.configure(
                text="建立隧道", style="Primary.TButton", command=self.connect, state="normal"
            )
        self._update_command_preview()

    # ---- SSH Connection Lifecycle ----

    def connect(self) -> None:
        if self.session:
            return
        try:
            config = self._get_config()
        except ValueError as exc:
            messagebox.showerror("参数有误", str(exc), parent=self.root)
            return
        ssh = shutil.which("ssh")
        if not ssh:
            messagebox.showerror("找不到 OpenSSH", "请先安装 Windows OpenSSH 客户端。", parent=self.root)
            return
        self._save_settings()
        self.ssh_path = ssh
        self.session = config
        self.last_port = None
        self.ever_connected = False
        self.zombie_retries = 0
        self.auto_release_count = 0
        self.auto_releasing = False
        self.dns_failures = 0
        self.port_tried.clear()
        self.retry_count = 0
        self._lock_form(True)
        self._trigger_clash_probe(manual=False)
        if self.clash_ok is False:
            self._log(
                f"警告：本机 Clash {config.clash_host}:{config.clash_port} 当前未响应，隧道建立后需启动 Clash 才能代理上网。",
                "warn",
            )
        self._begin_pre_connect_release(config)

    def _begin_pre_connect_release(self, config: TunnelConfig) -> None:
        self.generation += 1
        self.attempt = config
        self.auto_releasing = True
        port = config.remote_port
        self._set_status(f"预清理 · {port}", "connecting")
        self.tunnel_health.set("正在预清理端口占用")
        self.tunnel_health_label.configure(fg=WARN)
        self.connect_button.configure(text="断开隧道", style="Danger.TButton")
        self._update_command_preview()
        self._log(f"连接前自动检查并释放端口 {port} 占用…")
        threading.Thread(
            target=self._pre_connect_release_worker,
            args=(self.generation, self.ssh_path, config),
            daemon=True,
        ).start()

    def _pre_connect_release_worker(
        self, generation: int, ssh: str, config: TunnelConfig
    ) -> None:
        port = config.remote_port
        local_killed = release_local_ssh_port(port, exclude_pid=None)
        if local_killed:
            time.sleep(0.6)
        remote = release_remote_port(
            ssh,
            config.host,
            config.user,
            config.ssh_port,
            port,
            kill_all=False,
            connect_timeout=5,
        )
        self.events.put(
            (
                generation,
                "pre_connect_release",
                {"config": config, "local_killed": local_killed, "remote": remote},
            )
        )

    def _handle_pre_connect_release(self, payload: object) -> None:
        self.auto_releasing = False
        self._update_command_preview()
        if self.stopping or not self.session or not isinstance(payload, dict):
            return
        config = payload.get("config")
        if not isinstance(config, TunnelConfig):
            return
        port = config.remote_port
        local_killed = payload.get("local_killed") or []
        remote = payload.get("remote")
        if not isinstance(remote, dict):
            remote = {}

        if local_killed:
            pids = ", ".join(str(pid) for pid, _ in local_killed)
            self._log(f"已清理本机残留 ssh.exe（PID：{pids}）。", "ok")

        remote_killed = remote.get("killed") or []
        if remote_killed:
            pids = ", ".join(str(pid) for pid, _ in remote_killed)
            self._log(f"已清理服务器僵尸 sshd（PID：{pids}）。", "ok")

        if remote.get("error"):
            self._log(
                f"连接前远程检查跳过（将直接尝试建立隧道）：{remote['error']}",
                "warn",
            )
            self._start_attempt(config)
            return

        non_sshd = remote.get("non_sshd") or []
        if non_sshd:
            desc = ", ".join(f"{pid} ({cmd})" for pid, cmd in non_sshd[:3])
            self._log(
                f"服务器端口 {port} 被非 sshd 进程占用：{desc}；为安全起见未自动结束。",
                "warn",
            )
            self._fallback_or_fail_forward(port, occupied_by_other=True)
            return

        self._start_attempt(config)

    def _start_attempt(self, config: TunnelConfig) -> None:
        self.generation += 1
        self.retry_at = 0.0
        self.forward_failed = False
        self.other_forward_failed = False
        self.passphrase_needed = False
        self.password_only = False
        self.timeout_triggered = False
        self.tcp_connected = False
        self.authenticated = False
        self.connect_target = ""
        self.connect_error = ""
        self.fatal = ""
        self.attempt = config
        self.port_tried.add(config.remote_port)
        self._set_status(f"连接中 · {config.remote_port}", "connecting")
        self.tunnel_health.set("SSH 正在连接")
        self.tunnel_health_label.configure(fg=WARN)
        self.connect_button.configure(text="断开隧道", style="Danger.TButton")
        self._update_command_preview()
        try:
            self.process = subprocess.Popen(
                config.ssh_args(self.ssh_path, interactive=False),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except OSError as exc:
            self._log(f"无法启动 OpenSSH：{exc}", "err")
            self._finish("启动失败", "error")
            return
        self.started = time.monotonic()
        target_desc = f"{config.user}@{config.host}" if config.user else config.host
        if config.ssh_port is not None:
            target_desc += f":{config.ssh_port}"
        self._log(
            f"连接 {target_desc}，服务器 127.0.0.1:{config.remote_port} → 本机 {config.clash_host}:{config.clash_port}"
        )
        threading.Thread(
            target=self._read_process, args=(self.process, self.generation), daemon=True
        ).start()

    def _read_process(self, process: subprocess.Popen[str], generation: int) -> None:
        assert process.stdout is not None
        with process.stdout:
            for line in process.stdout:
                stripped = line.strip()
                if stripped:
                    self.events.put((generation, "line", stripped))
        self.events.put((generation, "exit", str(process.wait())))

    def _drain_events(self) -> None:
        for _ in range(150):
            try:
                generation, kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "clash":
                self.probing = False
                if generation == self.probe_id:
                    self._clash_result(value == "ok")
            elif kind == "clash_detect":
                self._handle_clash_detected(value)
            elif kind == "ssh_resolve":
                if generation == self.resolve_id and isinstance(value, dict):
                    self._handle_ssh_resolved(value)
            elif kind == "tray":
                self._handle_tray_action(str(value))
            elif kind == "port_release":
                self._handle_port_release(value)
            elif generation == self.generation:
                if kind == "line" and not self.stopping:
                    self._ssh_line(str(value))
                elif kind == "exit":
                    self._process_exited(int(str(value)))
                elif kind == "pre_connect_release" and not self.stopping:
                    self._handle_pre_connect_release(value)
                elif kind == "auto_port_release" and not self.stopping:
                    self._handle_auto_port_release(value)
        self.root.after(80, self._drain_events)

    def _ssh_line(self, line: str) -> None:
        if not self.attempt or not self.process:
            return
        text = line.lower()
        port = self.attempt.remote_port
        is_debug = text.startswith(("debug1:", "debug2:", "debug3:"))

        if self.verbose_logs.get() and is_debug:
            self._log(line, "debug")

        conn_match = re.search(r"connecting to (\S+)\s+\[([^\]]+)\]\s+port\s+(\d+)", line, re.IGNORECASE)
        if conn_match:
            self.connect_target = f"{conn_match.group(2)}:{conn_match.group(3)}"
        if "connection established." in text or "remote protocol version" in text:
            self.tcp_connected = True
        if "authenticated to " in text or "authentication succeeded" in text:
            self.authenticated = True

        if "read_passphrase" in text or "can't open /dev/tty" in text:
            self.passphrase_needed = True
        if "authentications that can continue:" in text and "publickey" not in text and "password" in text:
            self.password_only = True

        # Ignore confirmations for unrelated forwards inherited from ~/.ssh/config.
        match = re.search(r"\blisten\s+(?:port\s+|(?:\S*):)?(\d+)\b", text)
        if "remote forward success" in text or "remote forward established" in text:
            if match and int(match[1]) == port and not self.active and self.process.poll() is None:
                self.active = self.attempt
                self.ever_connected = True
                self.zombie_retries = 0
                self.auto_release_count = 0
                self.dns_failures = 0
                self.connected_at = time.monotonic()
                self._set_status(f"已连接 · {port}", "connected")
                self.tunnel_health.set("SSH 已连接")
                self.tunnel_health_label.configure(fg=OK)
                self._update_command_preview()
                self._log(f"SSH 已确认服务器端口 127.0.0.1:{port}。", "ok")
                if self.last_port is not None and self.last_port != port:
                    self._log(
                        f"转发端口从 {self.last_port} 变更为 {port}，请在服务器终端重新复制并粘贴命令。",
                        "warn",
                    )
                self.last_port = port
            return

        if "remote forward failure" in text or "remote port forwarding failed" in text:
            if match and int(match[1]) == port:
                if not self.forward_failed:
                    self.forward_failed = True
                    self._log(f"服务器端口 {port} 转发失败（可能被占用或服务器禁止转发）。", "warn")
            else:
                self.other_forward_failed = True
                self._log(f"~/.ssh/config 中的其他远程转发失败：{line}", "warn")
            return

        if "cannot listen to port" in text or "could not request local forwarding" in text:
            self.other_forward_failed = True
            self._log(f"检测到 ~/.ssh/config 中的本地端口转发冲突：{line}", "warn")
            return

        if "could not resolve hostname" in text:
            self.dns_failures += 1
            self._log(line, "warn")
            if self.dns_failures == 3:
                self._log("连续无法解析服务器域名，请检查网络或地址拼写（将继续退避重试）。", "warn")
            return

        if any(
            key in text
            for key in (
                "permission denied",
                "host key verification failed",
                "remote host identification has changed",
                "bad configuration option",
                "no supported authentication methods",
                "bad owner or permissions",
                "too many authentication failures",
                "bad remote forwarding specification",
            )
        ):
            if self.passphrase_needed:
                self.fatal = "私钥设有口令且未解锁：请先在终端运行 ssh-add 解锁，或点「复制 SSH 命令」手动连接。"
            elif self.password_only:
                self.fatal = "服务器仅允许密码登录：请配置免密公钥，或点「复制 SSH 命令」在终端运行并输入密码。"
            elif "host key verification failed" in text or "remote host identification has changed" in text:
                self.fatal = "服务器主机指纹校验未通过，请先核实服务器身份并更新 ~/.ssh/known_hosts。"
            else:
                self.fatal = "SSH 认证或配置失败：请检查免密公钥、~/.ssh/config，或勾选「详细 SSH 日志」排查。"

        if not is_debug:
            if not self.connect_error:
                target_desc = self.connect_target or self.attempt.host
                if "connection timed out" in text or "operation timed out" in text:
                    self.connect_error = f"TCP 连接超时（{target_desc} 无响应，请检查网络、VPN 或服务器状态）"
                elif "connection refused" in text:
                    self.connect_error = f"TCP 连接被拒绝（{target_desc} 未监听 SSH 端口）"
                elif any(
                    k in text
                    for k in ("no route to host", "network is unreachable", "host is unreachable", "network is down")
                ):
                    self.connect_error = f"无法路由到服务器（{target_desc}，请检查网络或 VPN）"
            level = (
                "err"
                if any(k in text for k in ("error:", "permission denied", "failed", "timed out", "refused", "unreachable", "no route"))
                else ""
            )
            self._log(line, level)

    def _schedule_reconnect(self, code: int, reason: str = "") -> None:
        delay = min(2 ** min(self.retry_count, 5), 30)
        self.retry_count += 1
        self.retry_at = time.monotonic() + delay
        self.tunnel_health.set("SSH 已断开")
        self.tunnel_health_label.configure(fg=WARN)
        self._set_status(f"{delay} 秒后重连", "connecting")
        self.connect_button.configure(text="停止重连", style="Danger.TButton")
        self._update_command_preview()
        if reason:
            self._log(f"{reason}，{delay} 秒后自动重连。", "warn")
        else:
            self._log(f"SSH 已退出（{code}），{delay} 秒后自动重连。", "warn")

    def _next_backup_port(self, base_port: int) -> int | None:
        if not self.allow_backup.get():
            return None
        max_port = min(65535, base_port + BACKUP_PORT_TRIES)
        for port in range(base_port, max_port + 1):
            if port not in self.port_tried:
                return port
        if self.session and self.session.remote_port not in self.port_tried:
            return self.session.remote_port
        return None

    def _process_exited(self, code: int) -> None:
        self.process = None
        self.active = None
        if self.stopping or not self.session or not self.attempt:
            self._log("已断开隧道，自动重连已停止。")
            self._finish("未连接", "idle")
            return
        if self.fatal:
            self._log(self.fatal, "err")
            self._finish("连接失败", "error")
            return
        if self.other_forward_failed and not self.forward_failed and not self.ever_connected:
            self._log(
                "由于 ~/.ssh/config 中存在其他冲突的端口转发配置，OpenSSH 已退出。请先检查或注释对应 Forward 项。",
                "err",
            )
            self._finish("配置冲突", "error")
            return
        if self.forward_failed:
            target_port = self.attempt.remote_port
            is_primary_or_last = (
                target_port == self.session.remote_port
                or (self.ever_connected and self.last_port == target_port)
            )
            if is_primary_or_last and self.auto_release_count < AUTO_RELEASE_LIMIT and not self.auto_releasing:
                self._begin_auto_port_release(self.attempt)
                return
            # If tunnel was previously active, remote sshd may still hold the old port transiently.
            if self.ever_connected and self.last_port == target_port and self.zombie_retries < ZOMBIE_RETRY_LIMIT:
                self.zombie_retries += 1
                self._schedule_reconnect(
                    code,
                    f"端口 {target_port} 可能仍被断线残余连接占用（第 {self.zombie_retries}/{ZOMBIE_RETRY_LIMIT} 次等待释放）",
                )
                return
            self._fallback_or_fail_forward(target_port)
            return
        reason = self.connect_error if (self.connect_error and not self.timeout_triggered) else ""
        self._schedule_reconnect(code, reason)

    def _fallback_or_fail_forward(self, port: int, *, occupied_by_other: bool = False) -> None:
        if not self.session:
            return
        next_port = self._next_backup_port(self.session.remote_port)
        if next_port is not None:
            self.zombie_retries = 0
            self.auto_release_count = 0
            self._log(f"尝试备用服务器端口 {next_port}。", "warn")
            self._start_attempt(replace(self.session, remote_port=next_port))
            return
        if occupied_by_other:
            self._log(
                f"服务器端口 {port} 被非 sshd 进程占用，请点「释放占用」手动确认，或勾选顺延端口。",
                "err",
            )
            self._finish("端口被占用", "error")
        else:
            self._log(
                f"服务器端口 {port} 未能建立转发：可点「释放占用」清理残留连接，或勾选顺延端口 / 检查服务器 AllowTcpForwarding。",
                "err",
            )
            self._finish("转发失败", "error")

    def _begin_auto_port_release(self, attempt: TunnelConfig) -> None:
        self.auto_release_count += 1
        self.auto_releasing = True
        port = attempt.remote_port
        self._set_status(f"清理占用 · {port}", "connecting")
        self.tunnel_health.set("正在清理端口占用")
        self.tunnel_health_label.configure(fg=WARN)
        self.connect_button.configure(text="停止重连", style="Danger.TButton")
        self._update_command_preview()
        self._log(
            f"端口 {port} 被占用，自动清理本机/服务器残留 SSH 连接（第 {self.auto_release_count}/{AUTO_RELEASE_LIMIT} 次）…",
            "warn",
        )
        threading.Thread(
            target=self._auto_release_worker,
            args=(self.generation, self.ssh_path, attempt),
            daemon=True,
        ).start()

    def _auto_release_worker(self, generation: int, ssh: str, attempt: TunnelConfig) -> None:
        port = attempt.remote_port
        local_killed = release_local_ssh_port(port, exclude_pid=None)
        if local_killed:
            time.sleep(0.6)
        remote = release_remote_port(
            ssh, attempt.host, attempt.user, attempt.ssh_port, port, kill_all=False
        )
        self.events.put(
            (
                generation,
                "auto_port_release",
                {"attempt": attempt, "local_killed": local_killed, "remote": remote},
            )
        )

    def _handle_auto_port_release(self, payload: object) -> None:
        self.auto_releasing = False
        self._update_command_preview()
        if self.stopping or not self.session or not isinstance(payload, dict):
            return
        attempt = payload.get("attempt")
        if not isinstance(attempt, TunnelConfig):
            return
        port = attempt.remote_port
        local_killed = payload.get("local_killed") or []
        remote = payload.get("remote")
        if not isinstance(remote, dict):
            remote = {}

        if local_killed:
            pids = ", ".join(str(pid) for pid, _ in local_killed)
            self._log(f"已自动结束本机残留 ssh.exe（PID：{pids}）。", "ok")

        remote_killed = remote.get("killed") or []
        if remote_killed:
            pids = ", ".join(str(pid) for pid, _ in remote_killed)
            self._log(f"已自动清理服务器僵尸 sshd（PID：{pids}）。", "ok")

        if remote.get("error"):
            self._log(f"自动清理远程端口 {port} 失败：{remote['error']}", "warn")
            if local_killed:
                self._schedule_reconnect(255, f"已清理本机残留进程，重试端口 {port}")
                return
            if self.ever_connected and self.last_port == port and self.zombie_retries < ZOMBIE_RETRY_LIMIT:
                self.zombie_retries += 1
                self._schedule_reconnect(
                    255,
                    f"端口 {port} 可能仍被断线残余连接占用（第 {self.zombie_retries}/{ZOMBIE_RETRY_LIMIT} 次等待释放）",
                )
                return
            self._fallback_or_fail_forward(port)
            return

        non_sshd = remote.get("non_sshd") or []
        still_listening = bool(remote.get("still_listening"))
        if non_sshd:
            desc = ", ".join(f"{pid} ({cmd})" for pid, cmd in non_sshd[:3])
            self._log(
                f"服务器端口 {port} 被非 sshd 进程占用：{desc}；为安全起见未自动结束。",
                "warn",
            )
            self._fallback_or_fail_forward(port, occupied_by_other=True)
            return

        if not still_listening:
            if local_killed or remote_killed:
                self._log(f"端口 {port} 残留占用已清除，立即重连…", "ok")
                self._start_attempt(attempt)
            elif self.auto_release_count < AUTO_RELEASE_LIMIT:
                self._log(f"端口 {port} 当前已空闲，立即重试连接…", "ok")
                self._start_attempt(attempt)
            else:
                self._log(
                    f"端口 {port} 未检测到占用但转发仍失败，可能是服务器禁用了 AllowTcpForwarding。",
                    "warn",
                )
                self._fallback_or_fail_forward(port)
            return

        if self.auto_release_count < AUTO_RELEASE_LIMIT:
            self._schedule_reconnect(255, f"端口 {port} 仍处于占用状态")
        else:
            self._fallback_or_fail_forward(port)

    def _tick(self) -> None:
        now = time.monotonic()
        if self.retry_at and self.attempt:
            if now >= self.retry_at:
                # Preserve port_tried only while probing backups; on fresh reconnect retry current port first.
                self.port_tried.clear()
                self._start_attempt(self.attempt)
            else:
                self._set_status(f"{int(self.retry_at - now) + 1} 秒后重连", "connecting")
        elif self.process and self.process.poll() is None:
            if self.stopping:
                if now - self.stop_started > 2:
                    self._terminate(force=True)
            elif self.active:
                elapsed = int(now - self.connected_at)
                if elapsed >= 30:
                    self.retry_count = 0
                self.tunnel_health.set(
                    f"SSH 在线  {elapsed // 3600:02}:{elapsed // 60 % 60:02}:{elapsed % 60:02}"
                )
            elif now - self.started > 35 and not self.timeout_triggered:
                self.timeout_triggered = True
                target_hint = f"（{self.connect_target}）" if self.connect_target else ""
                if not self.tcp_connected:
                    self._log(f"TCP 连接超时{target_hint}，服务器无响应，正在重置连接…", "warn")
                elif not self.authenticated:
                    self._log(f"SSH 握手或认证超时{target_hint}，正在重置连接…", "warn")
                else:
                    self._log("等待服务器确认转发超时，正在重置连接…", "warn")
                self._terminate()
        self.root.after(250, self._tick)

    # ---- Local Clash Probing & Auto-Detect ----

    def _clash_changed(self, *_: object) -> None:
        if self._loading_profile:
            return
        self.probe_id += 1
        self.clash_ok = None
        self.clash_health.set("本机 Clash  ·  待检测")
        self.clash_health_label.configure(fg=MUTED)
        if self.clash_edit_timer:
            try:
                self.root.after_cancel(self.clash_edit_timer)
            except tk.TclError:
                pass
        self.clash_edit_timer = self.root.after(600, lambda: self._trigger_clash_probe(manual=False))

    def _probe_clash_startup(self) -> None:
        self.clash_timer = None
        self._trigger_clash_probe(manual=False, suggest_on_fail=True)
        self._schedule_next_clash_probe()

    def _schedule_next_clash_probe(self) -> None:
        if self.clash_timer:
            try:
                self.root.after_cancel(self.clash_timer)
            except tk.TclError:
                pass
        # Probe every 15s while connected, 60s while idle to avoid flooding Clash logs.
        interval = 15000 if self.session else 60000
        self.clash_timer = self.root.after(interval, self._periodic_clash_probe)

    def _periodic_clash_probe(self) -> None:
        self.clash_timer = None
        if not self.hidden_to_tray or self.session:
            self._trigger_clash_probe(manual=False)
        self._schedule_next_clash_probe()

    def _trigger_clash_probe(self, *, manual: bool = False, suggest_on_fail: bool = False) -> None:
        if self.probing:
            return
        host = self.vars["clash_host"].get().strip()
        try:
            port = parse_port(self.vars["clash_port"].get(), "本机端口")
            if not valid_host(host):
                raise ValueError
        except ValueError:
            self.clash_health.set("本机 Clash  ·  地址或端口无效")
            self.clash_health_label.configure(fg=ERR)
            return
        clean_host = host.strip("[]")
        if not self.session and not manual and clean_host.lower() not in ("localhost", "127.0.0.1", "::1"):
            self.clash_health.set("Clash  ·  连接后检测")
            self.clash_health_label.configure(fg=MUTED)
            return
        self.probing = True
        self._suggest_after_probe = suggest_on_fail
        threading.Thread(
            target=self._probe_worker, args=(clean_host, port, self.probe_id), daemon=True
        ).start()

    def _probe_worker(self, host: str, port: int, probe_id: int) -> None:
        ok = probe_tcp(host, port, timeout=1.2)
        self.events.put((probe_id, "clash", "ok" if ok else "failed"))

    def _clash_result(self, ok: bool) -> None:
        port = self.vars["clash_port"].get().strip()
        label = f"本机 Clash  ·  {port} " + ("可连接" if ok else "未响应")
        self.clash_health.set(label)
        self.clash_health_label.configure(fg=OK if ok else ERR)
        if self.clash_ok != ok:
            self._log(label, "ok" if ok else "warn")
        self.clash_ok = ok
        self._sync_tray()
        if not ok and getattr(self, "_suggest_after_probe", False):
            self._suggest_after_probe = False
            threading.Thread(target=self._detect_worker, args=(False,), daemon=True).start()

    def auto_detect_clash(self) -> None:
        if self.session:
            return
        self.clash_health.set("本机 Clash  ·  正在自动检测…")
        self.clash_health_label.configure(fg=MUTED)
        threading.Thread(target=self._detect_worker, args=(True,), daemon=True).start()

    def _detect_worker(self, apply_immediately: bool) -> None:
        found = detect_local_proxies()
        self.events.put((0, "clash_detect", (apply_immediately, found)))

    def _handle_clash_detected(self, payload: object) -> None:
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        apply_immediately, found = payload
        if not found:
            if apply_immediately:
                self._log("未检测到本机活跃代理端口（已检查系统代理与常见 Clash 端口）。", "warn")
                self._trigger_clash_probe(manual=True)
            return
        host, port, source = found[0]
        if apply_immediately and not self.session:
            self.vars["clash_host"].set(host)
            self.vars["clash_port"].set(str(port))
            others = [f"{h}:{p}" for h, p, _ in found[1:]]
            extra = f"（其他候选：{', '.join(others)}）" if others else ""
            self._log(f"已自动填入本机代理 {host}:{port}（来源：{source}）{extra}", "ok")
            self._trigger_clash_probe(manual=True)
        elif not apply_immediately:
            current_port = self.vars["clash_port"].get().strip()
            if str(port) != current_port:
                self._log(
                    f"检测到本机 {host}:{port}（{source}）正在运行，可点「检测」按钮自动填入。",
                    "warn",
                )

    # ---- Finish / Terminate / Disconnect ----

    def _finish(self, status: str, state: str = "idle") -> None:
        self.generation += 1
        self.session = self.attempt = self.active = None
        self.process = None
        self.retry_at = 0.0
        self.stopping = False
        self.auto_release_count = 0
        self.auto_releasing = False
        self.tunnel_health.set("SSH 未连接")
        self.tunnel_health_label.configure(fg=MUTED)
        self._set_status(status, state)
        self._lock_form(False)
        self._schedule_next_clash_probe()

    def _terminate(self, force: bool = False) -> None:
        if self.process and self.process.poll() is None:
            try:
                if force:
                    self.process.kill()
                else:
                    self.process.terminate()
            except OSError as exc:
                self._log(f"关闭 SSH 时出错：{exc}", "warn")

    def disconnect(self) -> None:
        if not self.session:
            return
        if not self.process:
            self._log("已停止重连。")
            self._finish("未连接", "idle")
            return
        self.stopping = True
        self.stop_started = time.monotonic()
        self.active = None
        self._set_status("正在断开", "connecting")
        self.connect_button.configure(state="disabled")
        self._update_command_preview()
        self._terminate()

    # ---- Port Release ----

    def release_port(self, *, force_kill_other: bool = False) -> None:
        if self.releasing_port:
            return
        host = self.vars["host"].get().strip()
        user = self.vars["user"].get().strip()
        ssh_port_raw = self.vars["ssh_port"].get().strip()
        try:
            if not valid_host(host):
                raise ValueError("请填写有效的服务器 IP、域名或 SSH 别名。")
            if not valid_user(user):
                raise ValueError("SSH 用户名格式不正确（留空将沿用 ~/.ssh/config）。")
            ssh_port = parse_port(ssh_port_raw, "SSH 端口") if ssh_port_raw else None
            port = parse_port(self.vars["remote_port"].get(), "服务器代理端口")
        except ValueError as exc:
            messagebox.showerror("参数有误", str(exc), parent=self.root)
            return

        ssh = shutil.which("ssh")
        if not ssh:
            messagebox.showerror("找不到 OpenSSH", "请先安装 Windows OpenSSH 客户端。", parent=self.root)
            return
        self.ssh_path = ssh
        self.releasing_port = True
        self._update_command_preview()
        if force_kill_other:
            self._log(f"正在强制结束服务器端口 {port} 上的非 sshd 占用进程…", "warn")
        else:
            self._log(f"正在检查并释放端口 {port} 的占用…")
        own_pid = self.process.pid if (self.process and self.process.poll() is None) else None
        threading.Thread(
            target=self._release_port_worker,
            args=(ssh, host, user, ssh_port, port, own_pid, force_kill_other),
            daemon=True,
        ).start()

    def _release_port_worker(
        self,
        ssh: str,
        host: str,
        user: str,
        ssh_port: int | None,
        port: int,
        own_pid: int | None,
        force_kill_other: bool,
    ) -> None:
        local_killed: list[tuple[int, str]] = []
        if not force_kill_other:
            local_killed = release_local_ssh_port(port, exclude_pid=own_pid)
            if local_killed:
                time.sleep(0.6)
        remote_result = release_remote_port(
            ssh, host, user, ssh_port, port, kill_all=force_kill_other
        )
        self.events.put(
            (
                0,
                "port_release",
                {
                    "port": port,
                    "force_kill_other": force_kill_other,
                    "local_killed": local_killed,
                    "remote": remote_result,
                },
            )
        )

    def _handle_port_release(self, payload: object) -> None:
        self.releasing_port = False
        self._update_command_preview()
        if not isinstance(payload, dict):
            return
        port = int(payload.get("port", 0))
        force_kill_other = bool(payload.get("force_kill_other"))
        local_killed = payload.get("local_killed") or []
        remote = payload.get("remote")
        if not isinstance(remote, dict):
            remote = {}

        if local_killed:
            pids = ", ".join(str(pid) for pid, _ in local_killed)
            self._log(f"已结束本机占用端口 {port} 的残留 ssh.exe（PID：{pids}）。", "ok")

        if remote.get("error"):
            self._log(f"远程清理端口 {port} 失败：{remote['error']}", "warn")
            return

        remote_killed = remote.get("killed") or []
        if remote_killed:
            desc = ", ".join(f"{pid} ({cmd})" for pid, cmd in remote_killed)
            self._log(f"已结束服务器端口 {port} 残留监听进程：{desc}。", "ok")

        non_sshd = remote.get("non_sshd") or []
        still_listening = bool(remote.get("still_listening"))
        if non_sshd and not force_kill_other:
            summary = "\n".join(f"• PID {pid}: {cmd}" for pid, cmd in non_sshd[:5])
            self._log(
                f"服务器端口 {port} 仍被非 sshd 进程占用：{', '.join(str(p[0]) for p in non_sshd)}。",
                "warn",
            )
            if messagebox.askyesno(
                "确认强制释放端口",
                f"服务器 127.0.0.1:{port} 当前被以下非 SSH 进程占用：\n\n{summary}\n\n"
                "是否强制结束这些进程以释放端口？",
                parent=self.root,
            ):
                self.release_port(force_kill_other=True)
            return

        if not still_listening:
            if local_killed or remote_killed:
                self._log(f"端口 {port} 占用已解除，可直接使用 127.0.0.1:{port}。", "ok")
            else:
                self._log(f"端口 {port} 当前未被占用，可直接使用。", "ok")
            if self.active and self.active.remote_port != port:
                self._log(
                    f"当前隧道运行在备用端口 {self.active.remote_port}，点击「断开隧道」再「建立隧道」即可切回 {port}。",
                    "warn",
                )
        else:
            self._log(f"服务器端口 {port} 仍处于监听状态，请登录服务器手动排查。", "warn")

    # ---- Copy & Port Controls ----

    def copy_command(self) -> None:
        try:
            config = self.active or self.attempt or self._get_config()
        except ValueError as exc:
            messagebox.showerror("参数有误", str(exc), parent=self.root)
            return

        def quote(arg: str) -> str:
            if re.fullmatch(r"[A-Za-z0-9_:@.=/+-]+", arg):
                return arg
            return "'" + arg.replace("'", "''") + "'"

        # Interactive command omits BatchMode=yes and -v so users can type password/passphrase cleanly.
        command = " ".join(map(quote, config.ssh_args("ssh", interactive=True)))
        self._copy(
            command,
            "已复制可交互 SSH 命令（已移除 BatchMode/-v，可直接粘贴到 PowerShell 输密码或排错）。",
            self.copy_command_button,
        )

    def copy_env(self) -> None:
        proxy = self._copy_target()
        if proxy:
            self._copy(
                proxy.server_env(),
                f"已复制 {proxy.remote_port} 代理命令（含 no_proxy），请在服务器终端粘贴回车。",
                self.copy_env_button,
            )

    def copy_unset(self) -> None:
        proxy = self._copy_target() or ServerProxy(1081, "HTTP")
        self._copy(
            proxy.unset_env(),
            "已复制关闭代理命令，粘贴到服务器终端即可清除当前会话代理变量。",
            self.copy_unset_button,
        )

    def copy_test(self) -> None:
        proxy = self._copy_target()
        if proxy:
            self._copy(
                proxy.test_command(),
                f"已复制 {proxy.remote_port} 连通性测试命令，粘贴到服务器终端验证外网连通性。",
                self.copy_test_button,
            )

    def copy_bashrc(self) -> None:
        proxy = self._copy_target()
        if proxy:
            self._copy(
                proxy.bashrc_command(),
                f"已复制 {proxy.remote_port} 智能持久配置（支持 Bash/Zsh，端口在线才自动生效）。",
                self.bash_button,
            )

    def copy_uninstall_bashrc(self) -> None:
        proxy = self._copy_target() or ServerProxy(1081, "HTTP")
        self._copy(
            proxy.uninstall_bashrc_command(),
            "已复制卸载持久配置命令，在服务器执行可彻底移除 ~/.bashrc / ~/.zshrc 中的代理配置。",
            self.uninstall_bash_button,
        )

    def prev_port(self) -> None:
        if self.session:
            return
        proxy = self._copy_target()
        if proxy and proxy.remote_port > 1:
            self.vars["remote_port"].set(str(proxy.remote_port - 1))

    def next_port(self) -> None:
        if self.session:
            return
        proxy = self._copy_target()
        if proxy and proxy.remote_port < 65535:
            self.vars["remote_port"].set(str(proxy.remote_port + 1))

    def _copy(self, text: str, message: str, button=None) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
        except tk.TclError:
            self._log("剪贴板暂时不可用，请重试。", "warn")
            return
        self._log(message)
        if button is not None:
            self._update_command_preview()
            button.configure(text="✓ 已复制")
            self.hint.set(message)
            self.flash_timer = self.root.after(2600, self._update_command_preview)

    # ---- Tray & Close Handling ----

    def hide_to_tray(self) -> None:
        if self.tray and self.tray.available:
            self.hidden_to_tray = True
            self.root.withdraw()
            self._sync_tray()

    def _install_win32_bg_brush(self) -> None:
        if os.name != "nt":
            return
        try:
            self.root.update_idletasks()
            user32 = ctypes.WinDLL("user32")
            gdi32 = ctypes.WinDLL("gdi32")
            gdi32.CreateSolidBrush.argtypes = [wintypes.DWORD]
            gdi32.CreateSolidBrush.restype = ctypes.c_ssize_t
            user32.GetParent.argtypes = [wintypes.HWND]
            user32.GetParent.restype = wintypes.HWND
            set_class_long = getattr(user32, "SetClassLongPtrW", user32.SetClassLongW)
            set_class_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_class_long.restype = ctypes.c_ssize_t

            # Match BG (#F4F5F7 -> BGR 0x00F7F5F4) so DWM restore frames never flash black.
            brush = gdi32.CreateSolidBrush(0x00F7F5F4)
            if not brush:
                return
            self._bg_brush = int(brush)
            inner = self.root.winfo_id()
            outer = user32.GetParent(inner)
            if outer:
                set_class_long(outer, -10, self._bg_brush)
            if inner and inner != outer:
                set_class_long(inner, -10, self._bg_brush)
        except Exception:
            pass

    def _schedule_redraw_burst(self) -> None:
        for tid in self._redraw_timers:
            try:
                self.root.after_cancel(tid)
            except tk.TclError:
                pass
        self._redraw_timers.clear()
        self._force_redraw()
        for delay in (16, 220):
            self._redraw_timers.append(self.root.after(delay, self._force_redraw))

    def _on_map(self, event: tk.Event) -> None:
        if event.widget is not self.root or self.quitting:
            return
        self._schedule_redraw_burst()

    def _force_redraw(self) -> None:
        if self.quitting or self.hidden_to_tray:
            return
        if os.name == "nt":
            try:
                user32 = ctypes.WinDLL("user32")
                user32.GetParent.argtypes = [wintypes.HWND]
                user32.GetParent.restype = wintypes.HWND
                user32.RedrawWindow.argtypes = [
                    wintypes.HWND, wintypes.LPVOID, wintypes.HANDLE, wintypes.UINT
                ]
                user32.RedrawWindow.restype = wintypes.BOOL
                inner = self.root.winfo_id()
                outer = user32.GetParent(inner)
                flags = 0x0085  # RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN
                if outer:
                    user32.RedrawWindow(outer, None, None, flags)
                if inner and inner != outer:
                    user32.RedrawWindow(inner, None, None, flags)
            except Exception:
                pass
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def _raise_and_redraw(self) -> None:
        self._force_redraw()
        if os.name != "nt" or self.quitting or self.hidden_to_tray:
            return
        try:
            user32 = ctypes.WinDLL("user32")
            user32.GetParent.argtypes = [wintypes.HWND]
            user32.GetParent.restype = wintypes.HWND
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            user32.SetForegroundWindow.restype = wintypes.BOOL
            inner = self.root.winfo_id()
            outer = user32.GetParent(inner)
            hwnd = outer or inner
            if hwnd:
                user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def restore_from_tray(self) -> None:
        self.hidden_to_tray = False
        self.root.deiconify()
        try:
            if self.root.state() != "normal":
                self.root.state("normal")
        except tk.TclError:
            pass
        self.root.lift()
        self._schedule_redraw_burst()
        self.root.after(60, self._raise_and_redraw)
        self.root.focus_force()

    def _handle_tray_action(self, action: str) -> None:
        if action == "show":
            self.restore_from_tray()
        elif action == "copy_env":
            self.copy_env()
        elif action == "toggle":
            if self.session:
                self.disconnect()
            else:
                self.restore_from_tray()
                self.connect()
        elif action == "exit":
            self.force_exit()

    def _shutdown_now(self) -> None:
        self.quitting = True
        self._save_settings()
        self.stopping = True
        self._terminate()
        if self.process:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._terminate(force=True)
        if self.tray:
            self.tray.stop()
        self.root.destroy()

    def force_exit(self) -> None:
        if self.session and self.hidden_to_tray:
            self.restore_from_tray()
            if not messagebox.askyesno(
                "退出 TunnelDesk",
                "隧道正在运行中，退出会立即断开服务器代理连接。\n确定退出吗？",
                parent=self.root,
            ):
                return
        self._shutdown_now()

    def on_close(self) -> None:
        if self.session:
            if self.tray and self.tray.available:
                choice = messagebox.askyesnocancel(
                    "隧道正在运行",
                    "当前反向隧道正在运行中：\n\n"
                    "• 点「是」最小化到系统托盘，继续保持隧道连接\n"
                    "• 点「否」断开隧道并退出程序\n"
                    "• 点「取消」返回窗口",
                    parent=self.root,
                )
                if choice is None:
                    return
                if choice is True:
                    self.hide_to_tray()
                    return
            else:
                if not messagebox.askyesno(
                    "断开并退出",
                    "当前反向隧道正在运行中，关闭窗口会立即断开服务器代理。\n确定退出吗？",
                    parent=self.root,
                ):
                    return
        self._shutdown_now()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self.root and self.tray:
            self.tray.stop()


def _record_crash(exc_type, exc_value, exc_tb, *, show_dialog: bool = True) -> None:
    if isinstance(exc_value, (KeyboardInterrupt, SystemExit)) or (
        isinstance(exc_type, type) and issubclass(exc_type, (KeyboardInterrupt, SystemExit))
    ):
        return
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    entry = f"[{stamp}]\n{detail}\n"
    try:
        CRASH_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with CRASH_LOG_FILE.open("a", encoding="utf-8", errors="replace") as fp:
            fp.write(entry)
    except OSError:
        pass
    if show_dialog and os.name == "nt":
        summary = f"{getattr(exc_type, '__name__', 'Error')}: {exc_value}".strip()
        if len(summary) > 300:
            summary = summary[:297] + "..."
        msg = f"TunnelDesk 发生未处理异常：\n\n{summary}\n\n详细堆栈已写入：\n{CRASH_LOG_FILE}"
        try:
            ctypes.windll.user32.MessageBoxW(0, msg, "TunnelDesk 异常", 0x10)
        except Exception:
            pass


def acquire_single_instance() -> int | None:
    """Ensure only one TunnelDesk instance runs; raise existing window if already open."""
    if os.name != "nt":
        return 1
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
    err = ctypes.get_last_error()
    if handle and err == 183:
        kernel32.CloseHandle(handle)
        try:
            user32 = ctypes.WinDLL("user32")
            user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
            user32.RegisterWindowMessageW.restype = wintypes.UINT
            user32.PostMessageW.argtypes = [
                wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t
            ]
            user32.PostMessageW.restype = wintypes.BOOL
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.ShowWindow.restype = wintypes.BOOL
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            user32.SetForegroundWindow.restype = wintypes.BOOL
            msg = user32.RegisterWindowMessageW(SHOW_WINDOW_MSG_NAME)
            if msg:
                user32.PostMessageW(0xFFFF, msg, 0, 0)
            else:
                hwnd = user32.FindWindowW(None, "TunnelDesk  ·  SSH 反向隧道")
                if hwnd:
                    user32.ShowWindow(hwnd, 9)
                    user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        return None
    return int(handle) if handle else 1


def release_single_instance(handle: int | None) -> None:
    if os.name == "nt" and handle and handle != 1:
        try:
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(wintypes.HANDLE(handle))
        except Exception:
            pass


def main() -> None:
    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        _record_crash(exc_type, exc_value, exc_tb, show_dialog=True)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        _record_crash(args.exc_type, args.exc_value, args.exc_traceback, show_dialog=False)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
    instance_handle = acquire_single_instance()
    if instance_handle is None:
        return
    try:
        enable_dpi_awareness()
        root = tk.Tk()
        root.report_callback_exception = lambda et, ev, tb: _record_crash(
            et, ev, tb, show_dialog=True
        )
        TunnelDesk(root)
        root.mainloop()
    except Exception:
        _record_crash(*sys.exc_info(), show_dialog=True)
        raise
    finally:
        release_single_instance(instance_handle)


if __name__ == "__main__":
    main()
