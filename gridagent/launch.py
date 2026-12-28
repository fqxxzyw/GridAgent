"""Windows 双击启动入口。复用健康实例，始终使用本机 rt 演练空间。"""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / ".runtime" / "mysql"
CONTAINER = "gridagent-mysql-1"
BASE = "http://127.0.0.1"
HTTP = build_opener(ProxyHandler({}))


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def docker(*args, timeout=12):
    try:
        return (
            subprocess.run(
                ["docker", *args],
                capture_output=True,
                timeout=timeout,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).returncode
            == 0
        )
    except FileNotFoundError as exc:
        raise RuntimeError("找不到 Docker Desktop，请检查本机安装和 PATH。") from exc
    except subprocess.TimeoutExpired:
        return False


def mapping_lost():
    """Docker 恢复后偶尔已加载容器，却未发布其配置中的本机端口。"""
    template = '{{index .Config.Labels "com.docker.compose.project"}} {{json .HostConfig.PortBindings}} {{json .NetworkSettings.Ports}}'
    result = subprocess.run(
        ["docker", "inspect", "--format", template, CONTAINER],
        timeout=10,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        return False
    project, configured, active = result.stdout.decode().strip().split(" ", 2)
    return (
        project == "gridagent"
        and json.loads(configured).get("3306/tcp") == [{"HostIp": "127.0.0.1", "HostPort": "13316"}]
        and not (json.loads(active) or {}).get("3306/tcp")
    )


def ensure_mysql():
    from dotenv import dotenv_values

    from .mysql.store import MySQLStore

    store = MySQLStore(ROOT / ".runtime")
    cfg = {**dotenv_values(store.env), **os.environ}
    if not cfg.get("GRID_MYSQL_PASSWORD"):
        raise RuntimeError("请检查 .runtime/cluster/stack.env 中的 MySQL 配置。")
    port = int(cfg.get("GRID_MYSQL_PORT", 13316))
    if not listening(port):
        if port != 13316:
            raise RuntimeError(f"本机 MySQL 端口 {port} 未就绪，请检查自定义配置。")
        if not docker("version", "--format", "{{.Server.Version}}", timeout=6):
            print("正在启动 Docker Desktop，首次启动可能需要一两分钟…")
            if not docker("desktop", "start", "--timeout", "120", timeout=130):
                if not docker("version", "--format", "{{.Server.Version}}"):
                    raise RuntimeError("Docker Desktop 启动失败，请检查 Docker 引擎后重试。")
        if not docker("start", CONTAINER, timeout=45):
            raise RuntimeError(f"无法启动已有容器 {CONTAINER}，请检查容器和端口映射。")
        if not listening(port) and mapping_lost():
            print("Docker 未发布配置的 13316 端口，正在重启项目 MySQL 容器以恢复映射…")
            if not docker("restart", CONTAINER, timeout=60):
                raise RuntimeError("项目 MySQL 端口恢复失败，请检查 Docker 网络。")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if listening(port):
            try:
                with store.session() as db:
                    db.execute("SELECT 1 FROM tasks LIMIT 1")
                return
            except OSError:
                pass
        time.sleep(1)
    raise RuntimeError("MySQL 未就绪，请检查容器健康状态、数据库配置和 rt 运行表。")


def healthy(mode, port):
    try:
        with HTTP.open(f"{BASE}:{port}/health", timeout=3) as response:
            data = json.loads(response.read(8192))
    except (URLError, OSError, ValueError):
        return False
    return isinstance(data, dict) and all(
        data.get(k) == v
        for k, v in {
            "status": "ok",
            "backend": "mysql",
            "mode": "replay-" + mode,
            "workspace": "rt",
        }.items()
    )


def ensure_service(mode, port):
    if healthy(mode, port):
        print(f"复用已运行的 {mode} 服务，端口 {port}。")
        return
    if listening(port):
        raise RuntimeError(f"端口 {port} 已被占用或服务健康检查失败。未停止现有进程。")
    path = LOGS / f"{mode}.log"
    with path.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "gridagent", mode, "--backend", "mysql", "--port", str(port)],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and process.poll() is None:
        if healthy(mode, port):
            return
        time.sleep(0.6)
    raise RuntimeError(f"{mode} 未就绪，详细日志见 {path}")


def main():
    import msvcrt

    os.chdir(ROOT)
    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / "launch.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print("另一个启动窗口正在处理，请稍候。")
            return
        print("[1/4] 检查 MySQL 业务库…")
        ensure_mysql()
        print("[2/4] 启动后端 API…")
        ensure_service("api", 8000)
        print("[3/4] 启动前端控制台…")
        ensure_service("console", 8010)
        url = f"{BASE}:8010/"
        with HTTP.open(url + "api/sim/bootstrap", timeout=8) as response:
            if json.load(response).get("backend") != "mysql":
                raise RuntimeError("控制台未连接 MySQL。")
        print("[4/4] 打开控制台", url)
        os.startfile(url)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        sys.exit(1)
