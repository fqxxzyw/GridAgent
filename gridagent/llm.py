"""大模型接入适配层（默认对接 DeepSeek 云端 OpenAI 兼容接口）。

设计边界：
1. API Key 默认留空（不硬编码、不写盘、不在接口响应中回显）。
   可通过环境变量 `DEEPSEEK_API_KEY` 或运行时内存配置填入。
2. 未配置 API Key 或云端请求失败时，自动回退为本地确定性规则/原文摘录，
   并明确标记 `llm_used: False` 与真实原因，不伪造模型输出。
3. 大模型仅用于问答解释润色与只读研判摘要，绝不替代确定性规则校验、
   人工审核或派单前复核。

---------------------------------------------------------------------------
[预留本地模型接口 - 按需取消注释启用]
---------------------------------------------------------------------------
# 方式一：本地 Ollama / vLLM / LM Studio（OpenAI 兼容服务）
#   LOCAL_LLM_BASE_URL = "http://127.0.0.1:11434/v1"
#   LOCAL_LLM_MODEL = "qwen2.5:14b-instruct"
#   LOCAL_LLM_API_KEY = "local-unused"
#
#   def call_local_openai_compatible(messages: list[dict], timeout: float = 30.0) -> str:
#       url = f"{LOCAL_LLM_BASE_URL.rstrip('/')}/chat/completions"
#       payload = {
#           "model": LOCAL_LLM_MODEL,
#           "messages": messages,
#           "temperature": 0.1,
#           "stream": False,
#       }
#       headers = {"Authorization": f"Bearer {LOCAL_LLM_API_KEY}"}
#       with httpx.Client(timeout=timeout) as client:
#           resp = client.post(url, json=payload, headers=headers)
#           resp.raise_for_status()
#           data = resp.json()
#           return data["choices"][0]["message"]["content"].strip()
#
# 方式二：本机 Transformers / llama.cpp 进程内推理
#   class LocalTransformersBackend:
#       def __init__(self, model_path: str):
#           # from transformers import AutoModelForCausalLM, AutoTokenizer
#           # self.tokenizer = AutoTokenizer.from_pretrained(model_path)
#           # self.model = AutoModelForCausalLM.from_pretrained(model_path, device_map="auto")
#           raise NotImplementedError("预留本地模型推理入口")
#
#       def generate(self, messages: list[dict]) -> str:
#           raise NotImplementedError("预留本地模型推理入口")
---------------------------------------------------------------------------
"""

import os
from dataclasses import dataclass, field
from threading import Lock

import httpx

from .db import BusinessError

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_DEEPSEEK_API_KEY = ""  # 先留空；建议通过环境变量 DEEPSEEK_API_KEY 或 UI 临时注入


@dataclass
class LLMConfig:
    provider: str = "deepseek"
    base_url: str = field(
        default_factory=lambda: os.getenv("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL)
    )
    model: str = field(default_factory=lambda: os.getenv("DEEPSEEK_MODEL", DEFAULT_DEEPSEEK_MODEL))
    api_key: str = field(
        default_factory=lambda: os.getenv("DEEPSEEK_API_KEY", DEFAULT_DEEPSEEK_API_KEY).strip()
    )
    enabled: bool = True
    timeout: float = 15.0


class LLMClient:
    """线程安全的 DeepSeek 云端客户端（内存配置 + 自动确定性回退）。"""

    def __init__(self, config: LLMConfig | None = None):
        self._lock = Lock()
        self._config = config or LLMConfig()

    def update(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        enabled: bool | None = None,
    ) -> dict:
        # 模型网关由部署者固定。避免运行时误将已有凭据发送给其他服务。
        if base_url and base_url.strip().rstrip("/") != self._config.base_url.rstrip("/"):
            raise BusinessError("LLM_ENDPOINT_LOCKED", 422)
        with self._lock:
            if api_key is not None:
                self._config.api_key = api_key.strip()
            if model is not None and model.strip():
                self._config.model = model.strip()
            if enabled is not None:
                self._config.enabled = bool(enabled)
        return self.status()

    def status(self) -> dict:
        with self._lock:
            cfg = self._config
            configured = bool(cfg.api_key)
            active = cfg.enabled and configured
            return {
                "provider": cfg.provider,
                "base_url": cfg.base_url,
                "model": cfg.model,
                "enabled": cfg.enabled,
                "configured": configured,
                "mode": "cloud_deepseek" if active else "fallback_deterministic",
                "local_backend": "reserved_commented_out",
            }

    def _chat(self, messages: list[dict[str, str]]) -> tuple[str | None, str | None]:
        with self._lock:
            cfg = LLMConfig(
                provider=self._config.provider,
                base_url=self._config.base_url.rstrip("/"),
                model=self._config.model,
                api_key=self._config.api_key,
                enabled=self._config.enabled,
                timeout=self._config.timeout,
            )
        if not cfg.enabled:
            return None, "LLM_DISABLED"
        if not cfg.api_key:
            return None, "API_KEY_EMPTY"
        url = f"{cfg.base_url}/chat/completions"
        payload = {
            "model": cfg.model,
            "messages": messages,
            "temperature": 0.1,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=cfg.timeout) as client:
                resp = client.post(url, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip() or len(content) > 4096:
                    return None, "INVALID_LLM_RESPONSE"
                return content.strip(), None
        except httpx.TimeoutException:
            return None, "LLM_TIMEOUT"
        except httpx.HTTPStatusError as exc:
            return None, f"LLM_HTTP_{exc.response.status_code}"
        except Exception:
            return None, "LLM_UNAVAILABLE"

    def enhance_qa(self, query: str, clauses: list, policy_version: str) -> dict:
        fallback_text = "\n".join(c.text for c in clauses)
        context = "\n".join(f"[{c.doc_id}:{c.clause_id} 第{c.page}页] {c.text}" for c in clauses)
        messages = [
            {
                "role": "system",
                "content": (
                    "你是 GridAgent 配网研判规程只读助手。"
                    "只能严格依据提供的条款作答，禁止编造未提及的条款或给出开合闸/抢修指令。"
                    "回答保持简洁、客观、可核查。"
                ),
            },
            {
                "role": "user",
                "content": f"规程版本：{policy_version}\n条款依据：\n{context}\n\n问题：{query}",
            },
        ]
        text, reason = self._chat(messages)
        if text:
            return {"answer": text, "llm_used": True, "llm_reason": None}
        return {"answer": fallback_text, "llm_used": False, "llm_reason": reason}

    def summarize_task(self, detail: dict) -> dict:
        task_id = detail.get("task_id", "-")
        status = detail.get("status", "-")
        reason = detail.get("reason") or "无阻断原因"
        result = detail.get("result") or {}
        draft = detail.get("draft") or {}
        dispatch = detail.get("dispatch") or {}
        diagnosis = result.get("diagnosis") or {}
        topology = result.get("topology") or {}
        deterministic = (
            f"任务 {task_id} 当前状态为 {status}（原因：{reason}）。"
            f"归因/候选：{diagnosis.get('fault_type', '-')} / {topology.get('suspected_node') or '-'}"
            f"（受影响户数：{len(diagnosis.get('affected_meters', []))}）。"
        )
        if draft:
            deterministic += (
                f" 草稿 {draft.get('draft_id')} v{draft.get('version')}"
                f"（风险：{draft.get('risk_level')}，状态：{draft.get('status')}）。"
            )
        if dispatch:
            deterministic += (
                f" 模拟回执：{dispatch.get('external_order_id') or '未回执'}"
                f"（{dispatch.get('status')}）。"
            )
        messages = [
            {
                "role": "system",
                "content": (
                    "你是配网停电研判只读摘要助手。仅总结传入的持久化任务 JSON，"
                    "指出当前阶段、证据要点与下一步建议（仅限人工审核或核查，禁止操作指令）。"
                ),
            },
            {
                "role": "user",
                "content": f"请用 3-4 句简明总结以下任务状态：\n{deterministic}",
            },
        ]
        text, err = self._chat(messages)
        if text:
            return {"summary": text, "llm_used": True, "llm_reason": None}
        return {"summary": deterministic, "llm_used": False, "llm_reason": err}
