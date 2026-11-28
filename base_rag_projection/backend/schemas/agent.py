from pydantic import BaseModel,Field


class QueryRequest(BaseModel):
    """提问请求"""
    # 注意：query 允许为空 —— 用户可以"只发一张图，不写字"。
    # 此时服务层会补一个默认问题（见 agent_service.stream）。
    query:str=Field(default="",description="用户问题（只发图片时可以为空）")
    session_id:int|None=Field(default=None,description="会话ID，不传则新建会话",gt=0)
    # 多模态：data URL（data:image/png;base64,...）
    # 为什么用 data URL 而不是"先上传再引用"：
    #   客服场景里图片是这一轮对话的一部分，跟问题同生共死。
    #   另搞上传接口 + 临时文件，会引入清理、过期、越权访问一整套麻烦。
    #   代价是请求体变大，所以限制大小（vision_max_bytes，默认 4MB）。
    image:str|None=Field(
        default=None,
        description="可选：用户上传的图片（data URL，支持 PNG/JPEG/WebP，≤4MB）",
        max_length=8_000_000,
    )


class QueryResponse(BaseModel):
    """非流式提问的响应"""
    response:str=Field(...,description="Agent 的回答")
    session_id:int=Field(...,description="会话ID")
    ticket_id:str|None=Field(default=None,description="若创建了工单，返回工单号")
    escalated:bool=Field(default=False,description="本轮是否转人工")


class ApprovalResumeRequest(BaseModel):
    """人工审批结果（用于恢复被 interrupt 挂起的图）

    为什么审批要单独一个接口、而不是复用 /stream：
      因为这是「人」的操作，不是「对话」的操作。
      语义不同、权限校验点不同（真实系统里审批要走坐席权限），
      混在一起以后加权限控制会很别扭。
    """
    session_id:int=Field(...,description="会话ID（必须与挂起时一致）",gt=0)
    approved:bool=Field(...,description="是否通过审批")
    comment:str|None=Field(default=None,description="审批意见",max_length=500)


class PendingApproval(BaseModel):
    """待审批项（坐席工作台用）"""
    approval_id:int
    session_id:int
    category:str
    description:str
    question:str
    created_at:str
