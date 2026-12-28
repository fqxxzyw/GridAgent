"""显式初始化的合成环境。仅此模块可生成演示密钥和新的时间戳。"""

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from .access import Actor
from .adapters import LocalOrders
from .contracts import OutageRequest, Policy, Snapshot
from .db import Store, encode
from .service import submit, task_details

READ = ["task:read", "order:read", "qa:read"]
USERS = {
    "U001": [*READ, "outage:create", "order:import"],
    "U002": [*READ, "order:review", "order:close", "order:reconcile"],
    "INGEST": ["event:ingest", "task:read"],
    "DISPATCH": ["order:dispatch"],
}
TENANT = "ORG001"


def fixtures(now=None):
    now = now or datetime.now(UTC)

    def ago(seconds):
        return now - timedelta(seconds=seconds)

    meters = [f"M{i:03d}" for i in range(1, 6)]
    readings = [
        dict(meter_id=m, voltage=v, current=None, sampled_at=ago(sec), online=True, quality="VALID")
        for m, values in zip(meters, [(0, 0), (0, 0), (0, 0), (221, 220), (219, 220)], strict=True)
        for sec, v in zip((10, 2), values, strict=True)
    ]
    snapshot = Snapshot(
        tenant_id=TENANT,
        area_id="T001",
        topology_version="TOPO-V001",
        root_ids=["T001"],
        node_refs=["T001", "F01", "F02", "B01", "B02", "B03", *meters],
        edge_refs=[
            ("T001", "F01"),
            ("T001", "F02"),
            ("F01", "B01"),
            ("F01", "B02"),
            ("F02", "B03"),
            ("B01", "M001"),
            ("B01", "M002"),
            ("B02", "M003"),
            ("B03", "M004"),
            ("B03", "M005"),
        ],
        meters=meters,
        readings=readings,
        alarms=[
            dict(
                alarm_id="A001",
                type="OUTAGE",
                occurred_at=ago(12),
                source="METER",
                meter_ids=meters[:3],
            )
        ],
        devices={
            "F01": dict(
                open_closed="CLOSED",
                quality="VALID",
                sampled_at=ago(2),
                ownership="UTILITY",
                verified=True,
                owner_org=TENANT,
                assigned_team="TEAM007",
                version="V001",
                standard_address="T001台区F01分支箱",
                address_id="ADDR001",
            )
        },
        risk=dict(important_user=False, complaint=False, plan_adjustment=False),
        active_order_nodes=[],
    )
    policy = Policy(
        tenant_id=TENANT,
        policy_version="DEMO-V001",
        effective_from=ago(86400),
        effective_to=now + timedelta(days=30),
        clauses=[
            dict(
                doc_id="DEMO",
                clause_id="D1",
                page=1,
                scope="DISPATCH",
                keywords=[],
                text="演示派单须核对产权、设备、责任班组、地址和有效证据。高风险需双人分工审核。",
            ),
            dict(
                doc_id="DEMO",
                clause_id="Q1",
                page=2,
                scope="QA",
                keywords=["产权", "表后"],
                text="演示流程中，产权不明转人工核查，客户产权转客户服务。",
            ),
            dict(
                doc_id="DEMO",
                clause_id="Q2",
                page=2,
                scope="QA",
                keywords=["审核", "高风险", "导入"],
                text="演示流程中，重要用户、投诉标记、计划调整和批量导入都需要独立审核。",
            ),
        ],
    )
    req = OutageRequest(
        event_id="EVT001",
        area_id="T001",
        meter_ids=meters[:3],
        alarm_time=ago(12),
        alarm_type="OUTAGE",
    )
    return snapshot, policy, req


def write_json(path, model):
    tmp = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        tmp.write_text(model.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def seed(store):
    folder = store.home / TENANT
    folder.mkdir(exist_ok=True)
    snapshot, policy, req = fixtures()
    write_json(folder / "T001.json", snapshot)
    write_json(folder / "policy.json", policy)
    write_json(store.home / "request.json", req)
    return req


def init_demo(store):
    store.init()
    LocalOrders(store.home).init()
    init_keys(store)
    with store.session(True) as db:
        for user, permissions in USERS.items():
            inserted = db.execute(
                "INSERT OR IGNORE INTO users VALUES(?,?,'ACTIVE',1,?)",
                (TENANT, user, encode(permissions)),
            ).rowcount
            if inserted:
                db.execute("INSERT INTO area_acl VALUES(?,?,?)", (TENANT, user, "T001"))
    if not (store.home / TENANT / "T001.json").exists():
        seed(store)


def init_keys(store):
    private = store.home / "demo-private.pem"
    public = store.home / "public.pem"
    if not private.exists() and not public.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with private.open("xb") as f:
            private.chmod(0o600)
            f.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
        public.write_bytes(
            key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )
    if not private.exists() or not public.exists():
        raise RuntimeError("演示密钥不完整，请使用独立的新目录初始化。")


def token(store, user, auth_version=1):
    now = int(time.time())
    return jwt.encode(
        dict(
            iss="grid-auth",
            aud="grid-api",
            iat=now,
            exp=now + (300 if user == "INGEST" else 900),
            sub=user,
            tenant_id=TENANT,
            jti=uuid4().hex,
            auth_version=auth_version,
        ),
        (store.home / "demo-private.pem").read_bytes(),
        algorithm="RS256",
    )


def run_demo():
    from .runner import Runner

    with TemporaryDirectory() as folder:
        store = Store(Path(folder))
        init_demo(store)
        req = OutageRequest.model_validate_json((store.home / "request.json").read_bytes())
        actor = Actor(TENANT, "U001", 1)
        with store.session(True) as db:
            job = submit(db, actor, req, "outage-EVT001-request-01")
        Runner(store).once()
        with store.session() as db:
            result = task_details(db, actor, job["task_id"])
            result["timeline"] = [
                r[0] for r in db.execute("SELECT event_type FROM task_events ORDER BY seq")
            ]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if (
            result["status"] != "COMPLETED"
            or result.get("dispatch", {}).get("external_order_id") != "WO001"
        ):
            raise RuntimeError("演示未收到预期回执")
