import argparse
import logging
import signal
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from .db import StorageUnavailable, Store


def serve_worker(store):
    from .imports import process_batch
    from .runner import Runner

    stop = Event()

    def shutdown(*_):
        stop.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    def loop(action):
        delay = 0.5
        while not stop.is_set():
            try:
                if not action():
                    stop.wait(delay)
                    if store.backend == "mysql":
                        delay = min(3, delay * 2)
                else:
                    delay = 0.5
            except (sqlite3.Error, StorageUnavailable) as exc:
                logging.error("storage unavailable: %s", type(exc).__name__)
                stop.wait(2)
            except Exception as exc:
                logging.error("worker failure: %s", type(exc).__name__)
                stop.wait(2)

    workers = 2 if store.backend == "mysql" else 8
    with ThreadPoolExecutor(max_workers=workers + 1) as pool:
        jobs = [pool.submit(loop, Runner(store).once) for _ in range(workers)]
        jobs.append(pool.submit(loop, lambda: process_batch(store)))
        for job in jobs:
            job.result()


def main():
    parser = argparse.ArgumentParser(description="GridAgent 本地模拟环境")
    parser.add_argument("--backend", choices=["sqlite", "mysql"], default="sqlite")
    parser.add_argument("--env", type=Path, default=Path(".runtime/cluster/stack.env"))
    parser.add_argument("--workspace", default="rt", help="MySQL 演练空间，同一组进程使用相同名称")
    parser.add_argument("--home", type=Path, default=Path(".runtime"))
    parser.add_argument(
        "command", choices=["demo", "init", "seed", "token", "api", "console", "worker", "once"]
    )
    parser.add_argument("--user", choices=["U001", "U002", "INGEST"], default="U001")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.backend == "mysql":
        from .mysql.store import MySQLStore

        if args.command in ("demo", "seed"):
            parser.error("MySQL 使用 sim_ 业务日，请先执行 init")
        store = MySQLStore(args.home, args.env, args.workspace)
        if args.command == "init":
            store.init()
            print("MySQL 演练空间已就绪", store.workspace)
            return
        with store.session() as db:
            db.execute("SELECT 1 FROM tasks LIMIT 1")
    else:
        store = Store(args.home)
    if args.command in ("demo", "init", "seed", "token"):
        from .demo import init_demo, run_demo, seed, token

        if args.command == "demo":
            run_demo()
        elif args.command == "init":
            init_demo(store)
        elif args.command == "seed":
            seed(store)
        else:
            with store.session() as db:
                row = db.execute(
                    "SELECT auth_version FROM users WHERE tenant_id=? AND user_id=?",
                    ("ORG001", args.user),
                ).fetchone()
            print(token(store, args.user, auth_version=row[0]))
    elif args.command in ("api", "console"):
        import uvicorn

        from .api import create_app

        if args.command == "console" and store.backend == "sqlite":
            from tempfile import TemporaryDirectory

            from .demo import init_demo

            with TemporaryDirectory(prefix="gridagent-sim-") as folder:
                isolated = Store(Path(folder))
                init_demo(isolated)
                uvicorn.run(
                    create_app(isolated, simulation=True),
                    host="127.0.0.1",
                    port=args.port,
                    proxy_headers=False,
                )
        else:
            uvicorn.run(
                create_app(store, simulation=args.command == "console"),
                host="127.0.0.1",
                port=args.port,
                proxy_headers=False,
            )
    elif args.command == "worker":
        serve_worker(store)
    else:
        from .imports import process_batch
        from .runner import Runner

        process_batch(store)
        Runner(store).once()


if __name__ == "__main__":
    main()
