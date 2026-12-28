"""将验收过的数据包装载到专用 MySQL 8 库。无清空、覆盖或禁用外键操作。"""

import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .build import DB_NAME, checksums
from .verify import CHECKS, require

DDL = Path(__file__).with_name("mysql.sql")
DEFAULT_ENV = Path(".runtime/cluster/stack.env")
TABLES = re.findall(r"CREATE TABLE IF NOT EXISTS sim_(\w+)", DDL.read_text("utf8"))
DATE_FIELDS = {"alarm_time", "local_time", "as_of", "simulation_end"}


def connect(env_path, *, timeout=120):
    import pymysql
    from dotenv import dotenv_values

    cfg = {**dotenv_values(env_path), **os.environ}
    if not cfg.get("GRID_MYSQL_PASSWORD"):
        raise ValueError("未配置 GRID_MYSQL_PASSWORD")
    database = cfg.get("GRID_MYSQL_DATABASE", "gridagent")
    if not re.fullmatch(r"gridagent(?:_[A-Za-z0-9_]+)?", database):
        raise ValueError("仅允许使用 gridagent 或 gridagent_ 开头的专用库")
    return pymysql.connect(
        host="127.0.0.1",
        port=int(cfg.get("GRID_MYSQL_PORT", 13316)),
        user=cfg.get("GRID_MYSQL_USER", "gridagent"),
        password=cfg["GRID_MYSQL_PASSWORD"],
        database=database,
        charset="utf8mb4",
        connect_timeout=5,
        read_timeout=timeout,
        write_timeout=min(timeout, 30),
        autocommit=False,
        local_infile=False,
        binary_prefix=True,
    )


def create_schema(cursor):
    cursor.execute(
        "SELECT table_name,table_type FROM information_schema.tables WHERE table_schema=DATABASE()"
    )
    existing = dict(cursor.fetchall())
    for name in TABLES:
        if "sim_" + name in existing:
            cursor.execute(f"SELECT 1 FROM sim_{name} LIMIT 1")
            require(cursor.fetchone() is None, f"已有数据 sim_{name}，拒绝覆盖")
    for sql in DDL.read_text("utf8").split(";"):
        sql = sql.strip()
        if not sql:
            continue
        match = re.match("CREATE VIEW (sim_[a-z_]+)", sql)
        if match and match[1] in existing:
            require(existing[match[1]] == "VIEW", "同名对象并非视图")
            continue
        cursor.execute(sql)


def read_batch(cursor, positions):
    while rows := cursor.fetchmany(4000):
        if positions:
            for i, row in enumerate(rows):
                values = list(row)
                for p in positions:
                    if values[p] is not None:
                        # 交换数据已统一为 UTC；只有 local_time 列保留台区当地钟面时间。
                        values[p] = datetime.fromisoformat(values[p]).replace(tzinfo=None)
                rows[i] = tuple(values)
        yield rows


def copy_data(src, dst):
    for table in TABLES:
        cursor = src.execute(f'SELECT * FROM "{table}"')
        names = [c[0] for c in cursor.description]
        positions = [i for i, c in enumerate(names) if c.endswith("_at") or c in DATE_FIELDS]
        fields = ",".join(f"`{c}`" for c in names)
        sql = f"INSERT INTO sim_{table} ({fields}) VALUES (" + ",".join(["%s"] * len(names)) + ")"
        total = 0
        for rows in read_batch(cursor, positions):
            dst.executemany(sql, rows)
            total += len(rows)
            if table == "readings" and total % 400000 == 0:
                print(f"常规量测已写入事务 {total:,} 行", flush=True)
        print(f"sim_{table} {total:,}", flush=True)


def check_db(src, cur, expected):
    counts = {}
    for table in TABLES:
        cur.execute(f"SELECT count(*) FROM sim_{table}")
        counts[table] = cur.fetchone()[0]
        require(counts[table] == expected[table], table)
    for label, sql in CHECKS.items():
        query = re.sub(r"\b(FROM|JOIN) (\w+)", r"\1 sim_\2", sql)
        cur.execute(query + " LIMIT 1")
        require(cur.fetchone() is None, label)
    # 对 2 万户逐表核对 96 时点的质量、离线数、电压和电流总量。
    agg = """SELECT meter_id, count(*),sum(online),sum(quality='MISSING'),sum(quality='INVALID'),
           sum(round(voltage*100)),sum(round(`current`*100)) FROM {} GROUP BY meter_id"""
    cur.execute(agg.format("sim_readings"))
    remote = {row[0]: tuple(map(int, row[1:])) for row in cur.fetchall()}
    for row in src.execute(agg.format("readings")):
        require(remote.get(row[0]) == tuple(map(int, row[1:])), f"量测核对 {row[0]}")
    cur.execute(
        "SELECT count(*) FROM sim_alarms GROUP BY DATE_FORMAT(occurred_at,'%Y-%m-%d %H:%i') ORDER BY count(*) DESC LIMIT 1"
    )
    require(cur.fetchone()[0] == 300, "peak_minute")
    cur.execute(
        "SELECT event_id,area_id,task_id,status,external_order_id FROM sim_event_trace ORDER BY event_id"
    )
    require(
        list(cur.fetchall())
        == src.execute(
            "SELECT event_id,area_id,task_id,status,external_order_id FROM event_trace ORDER BY event_id"
        ).fetchall(),
        "event_trace",
    )
    cur.execute("SELECT VERSION(),DATABASE()")
    version, database = cur.fetchone()
    return {"mysql": version, "database": database, "counts": counts, "checked_meters": len(remote)}


def publish(root, env_path=DEFAULT_ENV, *, check_only=False):
    manifest = json.loads((root / "manifest.json").read_text("utf8"))
    require(manifest["synthetic"] and manifest["sha256"] == checksums(root), "装载前文件校验")
    expected = manifest["summary"]["counts"]
    with closing(
        sqlite3.connect((root / DB_NAME).resolve().as_uri() + "?mode=ro", uri=True)
    ) as src:
        if not check_only:
            with closing(connect(env_path)) as conn, conn.cursor() as cur:
                cur.execute("SELECT GET_LOCK(CONCAT(DATABASE(),':simdata'), 3)")
                require(cur.fetchone()[0] == 1, "同库已有装载任务")
                # DDL 可能隐式提交，先建空表。之后全部业务行在单个事务内写入并校验。
                create_schema(cur)
                conn.begin()
                try:
                    copy_data(src, cur)
                    check_db(src, cur, expected)
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
        # 另开连接验证已经提交的数据；提交响应丢失时也可单独执行此只读步骤。
        with closing(connect(env_path)) as conn, conn.cursor() as cur:
            return check_db(src, cur, expected)
