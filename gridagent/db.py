"""SQLite 单机适配器。连接只在一次事务内存活，写入前获取写锁。"""

import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path


class StorageUnavailable(OSError):
    """数据库不可用或提交结果不明，不得静默切换数据库。"""


class BusinessError(Exception):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code = code
        self.status = status


def encode(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def next_id(db, prefix):
    if hasattr(db, "next_id"):
        return db.next_id(prefix)
    n = db.execute(
        """INSERT INTO counters VALUES(?,1) ON CONFLICT(prefix)
                   DO UPDATE SET n=n+1 RETURNING n""",
        (prefix,),
    ).fetchone()[0]
    return f"{prefix}{n:03d}"


class Store:
    backend = "sqlite"

    def source(self):
        from .adapters import FileSource

        return FileSource(self.home)

    def orders(self):
        from .adapters import LocalOrders

        return LocalOrders(self.home)

    def __init__(self, home: Path):
        self.home = home.resolve()
        self.path = self.home / "grid.sqlite"

    def init(self):
        self.home.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1, 2):
                raise RuntimeError("未知数据库版本")
            db.executescript(Path(__file__).with_name("schema.sql").read_text("utf-8"))

    @contextmanager
    def session(self, write=False):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db


def emit(db, task, event, **data):
    db.execute(
        """INSERT INTO task_events SELECT ?,?,coalesce(max(seq),0)+1,?,?,?
               FROM task_events WHERE tenant_id=? AND task_id=?""",
        (
            task["tenant_id"],
            task["task_id"],
            event,
            encode(data),
            time.time(),
            task["tenant_id"],
            task["task_id"],
        ),
    )


def transition(db, task, status, reason=None, due=0):
    db.execute(
        "UPDATE tasks SET status=?,reason=?,due=?,lease_until=0 WHERE task_id=?",
        (status, reason, due, task["task_id"]),
    )
    emit(db, task, status, reason=reason)


def fetch_task(db, tenant, task_id):
    task = db.execute(
        "SELECT * FROM tasks WHERE tenant_id=? AND task_id=?", (tenant, task_id)
    ).fetchone()
    if not task:
        raise BusinessError("TASK_NOT_FOUND", 404)
    return task
