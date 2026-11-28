# 数据库初始化：建表 + 轻量迁移 + 种子数据
#
# 为什么不用 Alembic：
#   这个项目用的是 SQLite，表结构变更只有"加列"这一种。
#   为此引入 Alembic（迁移脚本、版本表、每次改表都要生成文件）成本过高。
#   这里用一个显式的 _ensure_columns()：读 PRAGMA 看列在不在，不在就 ALTER TABLE。
#
#   ⚠️ 它的边界要说清楚：只支持「加列」，不支持改类型/删列/加约束。
#      一旦需要这些，就该老老实实上 Alembic 了。

from sqlalchemy import text

from config.logger import logger
from config.settings import Settings
from .database import engine
from .models import Base


def _seed_accounts() -> None:
    """种子账号：一个坐席、一个管理员、一个运营账号

    为什么要种子：注册接口只允许创建普通用户（防止用户自己提权）。
    没有坐席账号就无法演示/使用审批与运营看板。
    """
    from . import repository as repo
    from modules.auth.security import get_hash_password
    from .database import SessionLocal

    settings = Settings()
    admin_seed_password= settings.admin_password
    operator_seed_password= settings.operator_password
    seater_seed_password= settings.seater_password


    db = SessionLocal()
    try:
        created = []
        for username, role ,seed_password in (("seat01", "seater",seater_seed_password), 
                               ("admin01", "admin",admin_seed_password),
                               ("operator01", "operator",operator_seed_password)):
            if repo.get_user_by_username(db, username) is None:
                user = repo.create_user(db, username, get_hash_password(seed_password))
                user.role = role
                db.commit()
                created.append(f"{username}({role})")
        if created:
            logger.info(
                "已创建种子账号：" + "、".join(created)
                + f"，初始密码取自 SEATER_PASSWORD（默认 seat123456）。"
            )
    finally:
        db.close()


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    # _ensure_columns()
    _seed_accounts()
    logger.info("数据库初始化完成")


if __name__ == "__main__":
    init_db()
