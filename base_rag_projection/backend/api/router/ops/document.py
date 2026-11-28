# api/router/ops/document.py —— 知识库维护（**内部接口：仅运营/管理员**）
#
# 为什么整个模块都收紧成 require_operator：
#   知识库是所有用户共享的"事实来源"。普通用户能上传文档，
#   等于任何人都能往 AI 的嘴里塞话（比如传一份"退款无需审核"的假文档）。
#   这不是"权限有点松"，而是能直接篡改回答依据的安全问题。
#   体验上也不对：C 端用户看到"上传文档到知识库"只会觉得莫名其妙。
#
#   权限归属：知识库维护属于运营职责（看补漏清单 → 补文档），
#   前端入口在「运营看板 → 知识库维护」。

from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile

from modules.auth.roles import require_operator
from config.logger import logger
from config.settings import Settings
from core.exceptions import BusinessError
from modules.rag.ingestion_service import IngestionService
from modules.rag.retriever import get_retriever_service
from modules.rag.vectorstore import VectorStore
from schemas.rag import UploadResponse

setting = Settings()

router = APIRouter(prefix="/ops/document", tags=["ops"],
                   dependencies=[Depends(require_operator)])

# 允许入库的文件类型（只收文本类；图片要先 OCR，不在本接口职责内）
_ALLOWED_SUFFIXES = {".pdf", ".txt", ".md"}
# 单个文件上限：知识库文档不是聊天附件，给宽松但不能无限
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024


@router.post("/ingest")
def ingest():
    """扫描 data 目录并入库（内部操作）"""
    service = IngestionService()
    service.ingest()
    return {"message": "知识库存储完成"}


@router.post("/upload", response_model=UploadResponse)
async def upload(file: UploadFile = File(...)):
    """上传单个文档并入库（内部操作）

    校验两件事：扩展名白名单 + 大小上限。
    不校验的话，`.exe` 或 2GB 的文件都会被写进 data 目录。
    """
    safe_filename = Path(file.filename or "").name
    suffix = Path(safe_filename).suffix.lower()
    if suffix not in _ALLOWED_SUFFIXES:
        raise BusinessError(f"只支持 {'/'.join(sorted(_ALLOWED_SUFFIXES))} 文件")

    content = await file.read()
    if len(content) > _MAX_UPLOAD_BYTES:
        raise BusinessError(f"文件超过 {_MAX_UPLOAD_BYTES // (1024 * 1024)}MB 上限")
    if not content:
        raise BusinessError("文件内容为空")

    service = IngestionService()
    setting.data_dir.mkdir(parents=True, exist_ok=True)
    file_path = setting.data_dir / safe_filename
    file_path.write_bytes(content)

    result = service.ingest_file(file_path)
    if result == "failed":
        raise BusinessError("文件处理失败（可能是扫描版 PDF 或格式不支持）")
    if result in ("added", "updated"):
        get_retriever_service().rebuild_bm25()   # 上传路径也要同步 BM25
        logger.info(f"上传文件触发 BM25 重建（{result}）：{safe_filename}")
    if result == "skipped":
        return UploadResponse(message="文件未变动或已上传", filename=safe_filename)
    return UploadResponse(message="文件上传成功", filename=safe_filename)


@router.get("/get_file_list")
def show_all_stored_file_path():
    """已入库文件列表（内部操作）"""
    vectorstore = VectorStore()
    return {"all_stored_file_path": list(vectorstore.get_all_stored_file_path())}
