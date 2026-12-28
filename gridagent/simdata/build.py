"""按台区流式落盘。生成和验收在临时目录内完成，成功后才发布。"""

import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from ..adapters import FileSource
from ..demo import fixtures
from .business import organization, qa_samples, record_event
from .network import Area, snapshot
from .plan import TENANT, design, midnight

DEFAULT_DATE = date(2026, 12, 18)
DEFAULT_SEED = 20261218
DEFAULT_PATH = Path("data/scale")
DB_NAME = "gridagent.sqlite3"


def build(root, day, seed):
    start = midnight(day)
    sizes, plans = design(seed)
    policy = fixtures(start)[1]
    folder = root / "snapshots" / TENANT
    folder.mkdir(parents=True)
    (root / "cases").mkdir()
    (folder / "policy.json").write_text(policy.model_dump_json(indent=2), encoding="utf8")
    with closing(sqlite3.connect(root / DB_NAME)) as db:
        db.executescript(Path(__file__).with_name("schema.sql").read_text("utf8"))
        with db:
            organization(db, start)
            first = 1
            for i, size in enumerate(sizes, 1):
                area = Area(i, size, first, plans.get(i), seed * 1000 + i * 2)
                snap, at = snapshot(db, area, start)
                (folder / f"{area.code}.json").write_text(snap.model_dump_json(), encoding="utf8")
                record_event(db, area, snap, at, policy, root)
                first += size
            qa_samples(db, start, FileSource(root / "snapshots"), seed)
        export_tables(root, db)


def export_tables(root, db):
    folder = root / "tables"
    folder.mkdir()
    for (name,) in db.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name"
    ):
        if name in ("readings", "meter_history"):
            continue
        cursor = db.execute(f'SELECT * FROM "{name}"')
        with (folder / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as out:
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow([d[0] for d in cursor.description])
            writer.writerows([r"\N" if x is None else x for x in row] for row in cursor)


def checksums(root):
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.name != "manifest.json":
            with path.open("rb") as f:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    f, "sha256"
                ).hexdigest()
    return result


def generate(target=DEFAULT_PATH, day=DEFAULT_DATE, seed=DEFAULT_SEED):
    from .verify import audit

    target = target.resolve()
    if target.exists():
        raise FileExistsError(f"目标已存在，请指定新的 --output 目录：{target}")
    target.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(prefix=".sim-", dir=target.parent) as tmp:
        root = Path(tmp) / "bundle"
        build(root, day, seed)
        summary = audit(root)
        manifest = {
            "schema_version": "1.0.0",
            "synthetic": True,
            "local_date": day.isoformat(),
            "timezone": "UTC+08:00",
            "seed": seed,
            "summary": summary,
            "sha256": checksums(root),
        }
        (root / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
        root.rename(target)
    return summary
