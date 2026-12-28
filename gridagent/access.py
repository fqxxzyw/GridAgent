"""API 只持有验签公钥。所有授权用数据库中的当前权限复核。"""

import json
import re
from dataclasses import dataclass

import jwt

from .db import BusinessError


@dataclass(frozen=True)
class Actor:
    tenant_id: str
    user_id: str
    auth_version: int


def verify(public_key, token):
    try:
        payload = jwt.decode(
            token,
            public_key,
            algorithms=["RS256"],
            issuer="grid-auth",
            audience="grid-api",
            options={"require": ["sub", "iat", "exp", "jti", "tenant_id", "auth_version"]},
        )
        if (
            not isinstance(payload["tenant_id"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", payload["tenant_id"])
            or type(payload["auth_version"]) is not int
            or type(payload["exp"]) is not int
            or type(payload["iat"]) is not int
            or not 0
            < payload["exp"] - payload["iat"]
            <= (300 if payload["sub"] == "INGEST" else 900)
        ):
            raise ValueError()
        return Actor(payload["tenant_id"], payload["sub"], payload["auth_version"])
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError) as exc:
        raise BusinessError("INVALID_TOKEN", 401) from exc


def authorize(db, actor, permission, area=None):
    identity = (actor.tenant_id, actor.user_id)
    user = db.execute("SELECT * FROM users WHERE tenant_id=? AND user_id=?", identity).fetchone()
    if not user or user["status"] != "ACTIVE" or actor.auth_version != user["auth_version"]:
        raise BusinessError("IDENTITY_REVOKED", 403)
    if permission not in json.loads(user["permissions"]):
        raise BusinessError("FORBIDDEN", 403)
    if (
        area
        and not db.execute(
            "SELECT 1 FROM area_acl WHERE tenant_id=? AND user_id=? AND area_id=?",
            (*identity, area),
        ).fetchone()
    ):
        raise BusinessError("AREA_DENIED", 403)
