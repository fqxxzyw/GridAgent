import pytest
from fastapi.testclient import TestClient

from gridagent.api import create_app
from gridagent.db import Store
from gridagent.demo import init_demo, token


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    # 测试不读取开发者的模型凭据。
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path)
    init_demo(store)
    return store


@pytest.fixture
def client(store):
    with TestClient(create_app(store)) as c:
        c.headers.update(
            {
                "Authorization": "Bearer " + token(store, "U001"),
                "Idempotency-Key": "outage-EVT001-request-01",
            }
        )
        yield c
