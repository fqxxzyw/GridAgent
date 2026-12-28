"""受限 XLSX 解析。先验证完整工作簿结构，再逐行独立提交。"""

import hashlib
import io
import time
import zipfile
from contextlib import closing
from pathlib import PurePosixPath

from defusedxml import ElementTree
from openpyxl import load_workbook
from pydantic import ValidationError

from .access import Actor, authorize
from .contracts import ImportFields
from .db import BusinessError, next_id
from .service import submit

COLUMNS = list(ImportFields.model_fields)
LIMIT = 10 * 1024 * 1024


def enqueue(db, actor, name, content):
    authorize(db, actor, "order:import")
    if len(content) > LIMIT:
        raise BusinessError("FILE_TOO_LARGE", 413)
    if not name.lower().endswith(".xlsx") or not content.startswith(b"PK\x03\x04"):
        raise BusinessError("INVALID_XLSX", 422)
    sha = hashlib.sha256(content).hexdigest()
    old = db.execute(
        "SELECT * FROM import_batches WHERE tenant_id=? AND file_hash=?", (actor.tenant_id, sha)
    ).fetchone()
    if old:
        if old["user_id"] != actor.user_id:
            raise BusinessError("DUPLICATE_FILE")
        return {"batch_id": old["batch_id"], "status": old["status"]}
    if (
        db.execute(
            "SELECT count(*) FROM import_batches WHERE status IN ('PENDING','PARSING','PAUSED')"
        ).fetchone()[0]
        >= 10
    ):
        raise BusinessError("IMPORT_QUEUE_FULL", 429)
    batch = next_id(db, "BATCH")
    db.execute(
        """INSERT INTO import_batches(tenant_id,batch_id,user_id,auth_version,file_hash,status,content)
                   VALUES(?,?,?,?,?,'PENDING',?)""",
        (actor.tenant_id, batch, actor.user_id, actor.auth_version, sha, content),
    )
    return {"batch_id": batch, "status": "PENDING"}


def parse(content):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        names = z.namelist()
        if (
            len(names) > 200
            or len(set(names)) != len(names)
            or sum(i.file_size for i in z.infolist()) > 4 * LIMIT
        ):
            raise ValueError("archive limit")
        for name in names:
            path = PurePosixPath(name.lower())
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in name
                or not name.lower().endswith((".xml", ".rels"))
                or "externallinks" in path.parts
            ):
                raise ValueError("unsupported archive member")
            if name.lower().endswith(".rels") or name == "[Content_Types].xml":
                data = z.read(name)
                if b"macroenabled" in data.lower():
                    raise ValueError("macro")
                if any(
                    e.get("TargetMode", "").lower() == "external"
                    for e in ElementTree.fromstring(data)
                ):
                    raise ValueError("external link")
    with closing(
        load_workbook(io.BytesIO(content), read_only=True, data_only=False, keep_links=False)
    ) as wb:
        if len(wb.worksheets) != 1:
            raise ValueError("one sheet required")
        sheet = wb.worksheets[0]
        sheet.reset_dimensions()
        rows = sheet.iter_rows()
        if [c.value for c in next(rows, [])] != COLUMNS:
            raise ValueError("header")
        result = []
        for n, cells in enumerate(rows, 2):
            if n > 1001:
                raise ValueError("row limit")
            if any(c.data_type in ("f", "e") for c in cells):
                result.append((n, None, "FORMULA_OR_ERROR"))
                continue
            if len(cells) != len(COLUMNS):
                result.append((n, None, "COLUMN_COUNT"))
                continue
            try:
                fields = ImportFields.model_validate(
                    dict(zip(COLUMNS, [c.value for c in cells], strict=True))
                )
                result.append((n, fields, None))
            except ValidationError as exc:
                result.append((n, None, "INVALID_FIELD:" + str(exc.errors()[0]["loc"][0])))
        if not result:
            raise ValueError("empty")
        return result


def process_batch(store):
    with store.session(True) as db:
        batch = db.execute(
            """SELECT * FROM import_batches WHERE status='PENDING' OR
                          (status IN ('PARSING','PAUSED') AND lease_until<=?) ORDER BY batch_id LIMIT 1""",
            (time.time(),),
        ).fetchone()
        if not batch:
            return False
        key = (batch["tenant_id"], batch["batch_id"])
        db.execute(
            """UPDATE import_batches SET status='PARSING',lease_until=?,fence=fence+1
                   WHERE tenant_id=? AND batch_id=?""",
            (time.time() + 60, *key),
        )
    actor = Actor(batch["tenant_id"], batch["user_id"], batch["auth_version"])
    owner = (*key, batch["fence"] + 1)
    try:
        rows = parse(batch["content"])
    except Exception:
        with store.session(True) as db:
            db.execute(
                """UPDATE import_batches SET status='FAILED',error='INVALID_WORKBOOK',content=NULL
                          WHERE tenant_id=? AND batch_id=? AND fence=?""",
                owner,
            )
        return True
    for n, fields, error in rows:
        with store.session(True) as db:
            if not db.execute(
                """UPDATE import_batches SET lease_until=?
                      WHERE tenant_id=? AND batch_id=? AND fence=?""",
                (time.time() + 60, *owner),
            ).rowcount:
                return True
            if db.execute(
                "SELECT 1 FROM import_rows WHERE tenant_id=? AND batch_id=? AND `row_number`=?",
                (*key, n),
            ).fetchone():
                continue
            task_id = None
            if fields:
                db.execute("SAVEPOINT import_one")
                try:
                    task_id = submit(db, actor, fields, f"{batch['file_hash']}:{n}")["task_id"]
                except BusinessError as exc:
                    db.execute("ROLLBACK TO import_one")
                    error = exc.code
                db.execute("RELEASE SAVEPOINT import_one")
                if error == "QUEUE_FULL":
                    # 暂时没有执行容量，不把未受理的行标记成永久错误。
                    db.execute(
                        """UPDATE import_batches SET status='PAUSED',lease_until=?
                        WHERE tenant_id=? AND batch_id=? AND fence=?""",
                        (time.time() + 2, *owner),
                    )
                    return True
            db.execute("INSERT INTO import_rows VALUES(?,?,?,?,?)", (*key, n, task_id, error))
    with store.session(True) as db:
        db.execute(
            """UPDATE import_batches SET status='PARSED',content=NULL
                      WHERE tenant_id=? AND batch_id=? AND fence=?""",
            owner,
        )
    return True


def report(db, actor, batch_id):
    authorize(db, actor, "order:read")
    key = (actor.tenant_id, batch_id)
    row = db.execute(
        """SELECT batch_id,status,error FROM import_batches
        WHERE tenant_id=? AND batch_id=? AND user_id=?""",
        (*key, actor.user_id),
    ).fetchone()
    if not row:
        raise BusinessError("BATCH_NOT_FOUND", 404)
    rows = db.execute(
        """SELECT r.`row_number`,r.task_id,r.error,t.status,t.reason,t.area_id FROM import_rows r
                     LEFT JOIN tasks t ON r.task_id=t.task_id AND t.tenant_id=r.tenant_id
                     WHERE r.tenant_id=? AND r.batch_id=? ORDER BY r.`row_number`""",
        key,
    ).fetchall()
    for area in {r["area_id"] for r in rows if r["area_id"]}:
        authorize(db, actor, "order:read", area)
    return {**dict(row), "rows": [dict(r) for r in rows]}
