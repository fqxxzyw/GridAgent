"""MySQL 8 运行库。每个演练空间有独立队列、审核记录、回执及签名密钥。"""

import logging
import re
import time
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from ..adapters import Receipt
from ..contracts import Policy
from ..db import BusinessError, StorageUnavailable, encode, next_id
from ..demo import TENANT, USERS, init_keys
from ..simdata.mysql import DEFAULT_ENV, connect

DDL = Path(__file__).with_name("runtime.sql").read_text("utf8")
TABLES = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", DDL)
# 仅对项目 SQL 的表名加前缀。业务值始终使用驱动参数绑定。
TABLE = re.compile(
    r"\b(FROM|JOIN|UPDATE|INTO|REFERENCES|TABLE IF NOT EXISTS)\s+(" + "|".join(TABLES) + r")\b",
    re.IGNORECASE,
)
log = logging.getLogger(__name__)


class Row(tuple):
    """兼容 sqlite3.Row 的按列名和按位置读取。"""

    def keys(self):
        return self.indices.keys()

    def __getitem__(self, key):
        return super().__getitem__(self.indices[key] if isinstance(key, str) else key)


class Session:
    def __init__(self, connection, prefix):
        self.connection = connection
        self.prefix = prefix

    def execute(self, sql, params=()):
        sql = TABLE.sub(lambda m: f"{m[1]} {self.prefix}{m[2]}", sql)
        with self.connection.cursor() as cursor:
            cursor.execute(sql.replace("?", "%s"), params or None)
            columns = {c[0]: i for i, c in enumerate(cursor.description or ())}
            rows = [Row(r) for r in cursor.fetchall()]
            for row in rows:
                row.indices = columns
            return Result(rows, cursor.rowcount)

    def next_id(self, prefix):
        self.execute("INSERT INTO counters VALUES(?,1) ON DUPLICATE KEY UPDATE n=n+1", (prefix,))
        n = self.execute("SELECT n FROM counters WHERE prefix=?", (prefix,)).fetchone()[0]
        return f"{prefix}{n:03d}"


class Result:
    def __init__(self, rows, rowcount):
        self.rows = iter(rows)
        self.rowcount = rowcount

    def __iter__(self):
        return self.rows

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)


class MySQLStore:
    backend = "mysql"

    def __init__(self, home, env=DEFAULT_ENV, workspace="rt"):
        if not re.fullmatch("[a-z][a-z0-9]{0,15}", workspace) or workspace == "sim":
            raise ValueError("无效的 MySQL 演练空间名")
        self.workspace = workspace
        self.home = Path(home).resolve() / "mysql" / workspace
        self.env = Path(env).resolve()

    def source(self):
        from .source import MySQLSource

        return MySQLSource(self)

    def orders(self):
        return MySQLOrders(self)

    @contextmanager
    def transaction(self, write=False, *, bootstrap=False):
        import pymysql

        try:
            try:
                connection = connect(self.env, timeout=8)
            except (ValueError, OSError, OverflowError) as exc:
                raise StorageUnavailable("MYSQL_CONFIGURATION_OR_CONNECTION_ERROR") from exc
            with closing(connection) as conn:
                db = Session(conn, self.workspace + "_")
                db.execute("SET SESSION innodb_lock_wait_timeout=4")
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                db.execute("START TRANSACTION" if write else "START TRANSACTION READ ONLY")
                try:
                    if not bootstrap:
                        # 复用单写事务语义，锁只跨短事务。图计算、补证等待和网关调用均在锁外。
                        row = db.execute(
                            "SELECT schema_version FROM runtime_meta WHERE id=1"
                            + (" FOR UPDATE" if write else "")
                        ).fetchone()
                        if not row or row[0] != 1:
                            raise StorageUnavailable("运行库未初始化或版本错误")
                    yield db
                    conn.commit()
                except BaseException:
                    with suppress(pymysql.MySQLError, OSError):
                        conn.rollback()
                    raise
        except pymysql.IntegrityError as exc:
            raise BusinessError("STORAGE_CONFLICT", 409) from exc
        except pymysql.MySQLError as exc:
            log.error(
                "mysql failure type=%s errno=%s",
                type(exc).__name__,
                exc.args[0] if exc.args and isinstance(exc.args[0], int) else "-",
            )
            raise StorageUnavailable("MYSQL_UNAVAILABLE") from exc

    def session(self, write=False):
        return self.transaction(write)

    def init(self, policy_path=Path("data/scale/snapshots/ORG001/policy.json")):
        self.home.mkdir(parents=True, exist_ok=True)
        with self.transaction(True, bootstrap=True) as db:
            # GET_LOCK 随连接释放，跨越隐式提交的 DDL，避免并发初始化覆盖权限。
            lock = db.execute(
                "SELECT GET_LOCK(CONCAT(DATABASE(),?),5)", (":init:" + self.workspace,)
            ).fetchone()
            if lock[0] != 1:
                raise StorageUnavailable("MYSQL_INIT_BUSY")
            count = db.execute(
                "SELECT count(*),sum(meter_count) FROM sim_areas WHERE tenant_id=?", (TENANT,)
            ).fetchone()
            if count != (100, 20000):
                raise BusinessError("SIM_DATA_INCOMPLETE", 503)
            for stmt in DDL.split(";"):
                if stmt.strip():
                    db.execute(
                        stmt.strip() + " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin"
                    )
            db.execute("START TRANSACTION")
            init_keys(self)
            meta = db.execute(
                "SELECT schema_version FROM runtime_meta WHERE id=1 FOR UPDATE"
            ).fetchone()
            if meta:
                if meta[0] != 1:
                    raise StorageUnavailable("未知数据库版本")
                return
            policy = Policy.model_validate_json(policy_path.read_bytes())
            if policy.tenant_id != TENANT:
                raise BusinessError("POLICY_SCOPE")
            db.execute(
                "INSERT INTO runtime_meta VALUES(1,1,?,?)", (TENANT, policy.model_dump_json())
            )
            for user, permissions in USERS.items():
                db.execute(
                    "INSERT INTO users VALUES(?,?,'ACTIVE',1,?)",
                    (TENANT, user, encode(permissions)),
                )
                db.execute(
                    "INSERT INTO area_acl SELECT tenant_id,?,area_id FROM sim_areas WHERE tenant_id=?",
                    (user, TENANT),
                )


class MySQLOrders:
    """独立提交模拟平台回执。重试只返回同一个派单键的原回执。"""

    def __init__(self, store):
        self.store = store

    def submit(self, key, draft):
        payload = draft.model_dump_json()
        with self.store.session(True) as db:
            row = db.execute(
                "SELECT order_id,payload FROM gateway_orders WHERE dispatch_key=?", (key,)
            ).fetchone()
            if row:
                if row["payload"] != payload:
                    raise BusinessError("GATEWAY_KEY_CONFLICT")
                return Receipt("CONFIRMED", row[0])
            order = next_id(db, "WO")
            db.execute(
                "INSERT INTO gateway_orders VALUES(?,?,?,?)", (key, order, payload, time.time())
            )
            return Receipt("CONFIRMED", order)

    def query(self, key):
        with self.store.session() as db:
            row = db.execute(
                "SELECT order_id FROM gateway_orders WHERE dispatch_key=?", (key,)
            ).fetchone()
            return Receipt("CONFIRMED", row[0]) if row else Receipt("UNKNOWN")
