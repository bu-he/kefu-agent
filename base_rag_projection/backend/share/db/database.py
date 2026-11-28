# 数据库配置

from utils.filepath import get_file_path
from config.settings import Settings
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# 业务主库（用户 / 会话 / 消息 / 工单 / 审批 / 订单 / 轨迹）。
# 它和 RAG 那套存储是三回事，别混：
#   · backend/kefu.db                   ← 本文件（业务主库）
#   · backend/chroma/chroma_db          ← 向量索引
#   · backend/checkpoints/checkpoints.db← LangGraph 挂起状态
#
# 路径覆盖方式（优先级从高到低）：
#   1. 进程环境变量 DB_FILE（docker-compose 用的就是这个）
#   2. backend/.env 里的 DB_FILE
#   3. 默认 backend/kefu.db
#
# 为什么统一走 Settings 而不是 os.getenv：
#   os.getenv 只读**进程环境变量**，根本不会解析 .env 文件；
#   本项目用 pydantic-settings 加载 .env，所以从 Settings 取，两种配置方式才都生效。
_settings = Settings()
database_path = _settings.db_file or get_file_path("kefu.db").as_posix()
test_database_path = get_file_path("test_kefu.db").as_posix()

# 数据库连接配置
DATABASE_URL = f"sqlite:///{database_path}"
TEST_DATABASE_URL = f"sqlite:///{test_database_path}"

# 创建数据库引擎
engine = create_engine(DATABASE_URL,
                       connect_args={"check_same_thread": False})
test_engine = create_engine(TEST_DATABASE_URL,
                       connect_args={"check_same_thread": False})


# 创建数据库会话工厂
SessionLocal = sessionmaker(
    bind=engine, # 绑定数据库引擎，确保所有会话都使用相同的引擎，后面的会话都是基于这个引擎创建和管理
    autoflush=False, # 禁用自动刷新，避免未提交的变更影响其他会话
    autocommit=False, # 禁用自动提交，确保每个操作都是独立的
)
# 创建测试数据库会话工厂
TestSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)   # ← 加这个


# 依赖注入

def get_db():
  db=SessionLocal()
  try:
    yield db
  finally:
    db.close()

# 测试的依赖注入
def get_test_db():
  db=TestSessionLocal()
  try:
    yield db
  finally:
    db.close()
