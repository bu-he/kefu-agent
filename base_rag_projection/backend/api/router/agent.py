# api/router/agent.py —— Agent 相关接口
#
# 三个接口，对应三种交互形态：
#   POST /agent/ask     一次性问答（同步返回完整回答）
#   POST /agent/stream  流式问答（SSE，逐 token + 中间阶段事件）
#   POST /agent/resume  人工审批后恢复被挂起的图（Human-in-the-loop 的下半场）

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
import json

from modules.agent.agent_service import get_agent_service
from modules.auth.dependencies import get_current_user
from modules.auth.roles import require_seater
from config.logger import logger
from share.db.database import get_db
from modules.conversation.service import ConversationService
from modules.handoff.service import HandoffService
from core.exceptions import BusinessError
from schemas.agent import ApprovalResumeRequest, QueryRequest, QueryResponse

conversation_service = ConversationService()
handoff_service = HandoffService()
router = APIRouter(prefix="/agent", tags=["agent"])


def _sse(payload: dict) -> str:
    """把事件包装成 SSE 格式

    ensure_ascii=False 很重要：否则中文会被转成 \\uXXXX，
    前端收到的虽然是合法 JSON，但抓包调试时完全没法看。
    """
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/ask", response_model=QueryResponse)
def ask(request: QueryRequest, db: Session = Depends(get_db),
        current_user=Depends(get_current_user)):
    """非流式问答：等 Agent 跑完一次性返回"""
    agent_service = get_agent_service()
    # 允许"只发图不写字"：但文字和图片至少要有一个
    if not request.query.strip() and not request.image:
        raise BusinessError("查询不能为空")

    session = conversation_service.get_or_create_session(
        db, session_id=request.session_id, user_id=current_user.id
    )

    # 非流式接口同样要挡住"人工会话里 AI 抢话"（理由见 /stream 里的说明）
    # 先把排队超时的会话结算掉，否则会把消息转给一个已经没人的队列
    handoff_service.sweep_waiting_timeouts(db)
    if conversation_service.is_handoff_mode(
        conversation_service.get_session_mode(db, session.id)
    ):
        conversation_service.add_message(
            db, user_id=current_user.id, session_id=session.id,
            role="user", content=request.query,
        )
        return QueryResponse(response="已转给人工坐席，请稍候。", session_id=session.id)

    result = agent_service.run(
        db, query=request.query, session_id=session.id, user_id=current_user.id,
        image=request.image,
    )
    return QueryResponse(
        response=result["answer"],
        session_id=session.id,
        ticket_id=result.get("ticket_id"),
        escalated=result.get("escalated", False),
    )


@router.post("/stream")
def stream(request: QueryRequest, db: Session = Depends(get_db),
           current_user=Depends(get_current_user)):
    """流式问答（SSE）

    事件类型（前端按 event 字段区分渲染）：
      token            正文增量，直接追加到消息气泡
      intent           识别到的意图
      retrieval        检索结果（条数 / 最高分 / 阈值）
      self_check       答案自检结果
      retry            触发改写重试
      escalate         转人工
      ticket_draft     工单草稿已生成
      approval_required ★ 需要人工审批，图已挂起（前端应弹出审批卡片）
      approval         审批结果
      ticket_created   工单创建成功
      stats            本轮统计
      image_recognized 图片识别结果（用户传了图时，在图执行前先发这一个）
      done             结束（带最终 answer / ticket_id / interrupted）
      error            出错
    """
    agent_service = get_agent_service()
    if not request.query.strip() and not request.image:
        raise BusinessError("查询不能为空")

    session = conversation_service.get_or_create_session(
        db, session_id=request.session_id, user_id=current_user.id
    )

    # ★ 服务端兜底：人工会话里 AI 必须闭嘴
    #
    #   为什么不能只靠前端判断"现在是人工还是 AI"：
    #     前端状态是轮询来的，总有窗口期（比如坐席刚接入、用户页面还没刷到）。
    #     实测就出现过：坐席说"你好"、用户回"你也好"，结果 **AI 也回了一句**，
    #     因为用户端的 sessionMode 当时仍是 ai，把消息发到了这个接口。
    #     这种"抢话"在客服场景里是事故（用户分不清谁在跟他说话）。
    #   所以服务端自己要拦：只要不是 ai 模式，就不进图，消息直接交给坐席。
    # closed 只是"人工服务结束"，不是会话作废：转回 ai，让 AI 正常接待
    # 排队超时的会话也在这里先转回 ai，避免用户消息被塞进没人看的队列
    handoff_service.sweep_waiting_timeouts(db)
    mode = conversation_service.resume_ai_mode(db, session.id)

    if conversation_service.is_handoff_mode(mode):
        def handoff_generator():
            # 只入库、不回 AI 的话。前端收到 handoff_forwarded 就不显示流式气泡，
            # 由随后的 syncNewMessages 从库里拉取这两条消息（用户问题 + 固定回复）。
            conversation_service.add_message(
                db, user_id=current_user.id, session_id=session.id,
                role="user", content=request.query,
            )
         
            yield _sse({"event": "session", "session_id": session.id})
            yield _sse({"event": "handoff_forwarded", "mode": mode})
            yield _sse({"event": "done", "answer": "", "forwarded": True})
            yield "data: [DONE]\n\n"

        return StreamingResponse(handoff_generator(), media_type="text/event-stream")

    def event_generator():
        """SSE 事件生成器

        ★ 坑（项目 README 第一条踩坑记录）：yield 必须收进这个内部函数。
          如果直接在路由函数体内 yield，路由函数就变成了生成器函数，
          FastAPI 只会返回生成器对象、函数体一行都不执行 —— 接口静默失效。
        """
        try:
            # 先把 session_id 推给前端：后续提问要带上它，前端必须尽早拿到
            yield _sse({"event": "session", "session_id": session.id})

            for event in agent_service.stream(
                db, query=request.query, session_id=session.id, user_id=current_user.id,
                image=request.image,
            ):
                yield _sse(event)

            yield "data: [DONE]\n\n"
        except Exception as e:
            logger.exception(f"Agent SSE 流异常：{e}")
            yield _sse({"event": "error", "message": "服务器内部错误"})
            yield "data: [DONE]\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/resume")
def resume(request: ApprovalResumeRequest, db: Session = Depends(get_db),
           current_user=Depends(require_seater)):
    """人工审批后恢复执行被挂起的图（SSE，格式同 /stream）

    完整时序：
      1. 用户发投诉/退款 → /stream 返回 approval_required 事件，图挂起（状态已存盘）
      2. 坐席在前端点「通过」或「拒绝」
      3. 前端调这个接口 → 图从 interrupt 那一行继续跑 → create_ticket → finish
      4. 期间同样通过 SSE 推 approval / ticket_created / done 事件

    权限说明：**仅坐席/管理员**（require_seater）。
      Agent 挂起的是"要不要给这个用户退款/建单"，让普通用户自己点通过
      等于让他们批准自己的退款申请 —— 这是最容易犯的越权漏洞。
      现在普通用户调用会拿到 403。

    ★ 一个容易漏的点：坐席审批的会话**属于用户，不属于坐席**。
      所以这里不能按"会话必须属于当前用户"来校验（那会让坐席 403），
      而是按 session_id 直接取，再用会话真实的 owner 去写消息和工单。
      否则工单会挂到坐席名下，用户查不到自己的工单。
    """
    agent_service = get_agent_service()

    from core.exceptions import ConflictError

    session = conversation_service.get_session_or_raise(db, request.session_id)

    # ── 前置校验：这个会话到底还挂不挂着？────────────────────────
    # 审批单在库里 ≠ 图还停在那一步。检查点丢失后直接 resume，
    # Command(resume=…) 会落在一个空 thread 上，被当成新一轮对话从头跑，
    # classify 读不到 question → KeyError，前端只看到"点了没反应"。
    # 这里提前拦住，给坐席一句能操作的话，并把这张死单作废、退出队列。
    if not agent_service.has_pending_interrupt(session.id):
        expired = conversation_service.expire_lost_approvals(
            db, session.id, "挂起状态已丢失（服务重启或检查点未持久化），已自动作废"
        )
        raise ConflictError(
            "该审批单对应的挂起状态已丢失，无法恢复执行。"
            f"（已自动作废 {expired} 张待审批单）"
            "常见原因：服务重启过，或启动时没用项目 venv 的解释器"
            "（导致审批状态只存在内存里）。"
            "请让用户重新提交一次请求；若反复出现，请确认启动命令使用 venv 的 python。"
        )

    # 会话真正的归属用户：图恢复执行时用它入库，保证工单/消息挂在用户身上
    owner_id = session.user_id

    def event_generator():
        try:
            for event in agent_service.resume(
                db,
                session_id=session.id,
                user_id=owner_id,
                approved=request.approved,
                comment=request.comment or "",
            ):
                yield _sse(event)
            yield "data: [DONE]\n\n"
        except Exception as e:
            logger.exception(f"Agent 恢复执行异常：{e}")
            yield _sse({"event": "error", "message": "恢复执行失败"})
            yield "data: [DONE]\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")
