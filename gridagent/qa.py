"""受限的本地规程摘录。没有经过校准的向量检索器时，不做语义猜测。"""

from datetime import UTC, datetime

from .db import BusinessError


def answer(source, actor, query, llm=None, *, as_of=None):
    def response(status, text, refs=None, llm_used=False, llm_reason=None):
        payload = {"status": status, "answer": text, "references": refs or []}
        if llm is not None:
            payload["llm_used"] = llm_used
            payload["llm_reason"] = llm_reason
        return payload

    if any(w in query for w in ("帮我派单", "查询工单", "研判一下", "创建工单", "是否停电")):
        return response("CLARIFY", "请使用研判表单或工单查询，问答入口不能变更业务状态。")
    try:
        policy = source.policy(actor.tenant_id)
    except (BusinessError, OSError):
        return response("ABSTAIN", "规程不可用。")
    if not policy.active(as_of or datetime.now(UTC)):
        return response("ABSTAIN", "规程已失效或尚未生效。")
    clauses = [
        c for c in policy.clauses if c.scope == "QA" and any(w in query for w in c.keywords)
    ][:5]
    if not clauses:
        return response("ABSTAIN", "未检索到有效依据。")
    refs = [
        {
            "doc_id": c.doc_id,
            "clause_id": c.clause_id,
            "page": c.page,
            "policy_version": policy.policy_version,
        }
        for c in clauses
    ]
    if llm is not None:
        enhanced = llm.enhance_qa(query, clauses, policy.policy_version)
        return response(
            "ANSWERED",
            enhanced["answer"],
            refs,
            llm_used=enhanced["llm_used"],
            llm_reason=enhanced["llm_reason"],
        )
    return response("ANSWERED", "\n".join(c.text for c in clauses), refs)
