# scripts/seed_demo.py —— 生成演示数据（运营看板 / 坐席工作台用）
#
# 为什么要这个脚本：
#   运营看板的价值只有数据够多才看得出来。刚建库时只有几条真实提问，
#   "Top 5 未解决问题""转人工率趋势"全是空的，没法演示也没法自测。
#
# 数据是**明确标注的演示数据**：
#   · 用户名带 demo_ 前缀
#   · 问题内容是真实客服场景里常见的那几类（出水/充电/噪音/配件/越障）
#   它不是伪造"系统很厉害"，而是给看板一个可解释的样本分布。
#
# 用法：
#   cd backend
#   python -m utils.scripts.seed_demo              # 追加演示数据
#   python -m utils.scripts.seed_demo --reset      # 先清掉演示数据再加
#   python -m utils.scripts.seed_demo --days 7     # 数据落在最近 7 天

import argparse
import json
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))

if sys.stdout.encoding is None or sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from modules.auth.security import get_hash_password          # noqa: E402
from share.db.database import SessionLocal       # noqa: E402
from share.db.models import (                    # noqa: E402
    ChatSession, Message, NoAnswerQuestion, Ticket, User,
)
from share.db.models import Feedback, RequestTrace        # noqa: E402

DEMO_PREFIX = "demo_"

# 未解决问题样本：故意做成"几个话题各出现多次"，这样聚类才有东西可聚
NO_ANSWER_QUESTIONS = [
    # 出水（4）
    "拖地的时候不出水，怎么回事",
    "水箱装了水但拖地不出水",
    "拖地不出水，是不是管子堵了",
    "喷水特别小，几乎不出水",
    # 充电（3）
    "电池充不进电，灯一直闪",
    "充了一晚上还是没电",
    "充电座没反应，机器回不去充电",
    # 噪音（2）
    "机器工作的时候声音特别大",
    "吸地的时候咔咔响，噪音很大",
    # 配件（2）
    "边刷在哪买，官方店没有",
    "滤网多久换一次，去哪买原装的",
    # 越障（1）
    "家里门槛有点高，机器老是卡住过不去",
]

# 工单样本（投诉/退款）
TICKETS = [
    ("投诉", "用户问题：买回来三天就坏了，我要投诉\n转人工原因：用户投诉", "pending"),
    ("退款", "用户问题：我要退款，这台机器我不要了\n转人工原因：用户申请退款", "processing"),
    ("投诉", "用户问题：客服态度太差，我要投诉\n转人工原因：用户投诉", "closed"),
]

# 正常问句（用来生成 qa 意图的轨迹）
NORMAL_QUESTIONS = [
    "扫地机器人连不上WiFi怎么办",
    "主刷不转了怎么处理",
    "尘盒有异味怎么清理",
    "晚上打扫吵不吵",
    "家里有猫，耗材多久换",
    "床底比较矮能钻进去吗",
]

# 意图分布：按真实客服的常见比例加权（大部分是产品咨询，投诉/退款是少数）
# 如果均匀分布，转人工率会飙到 50%+，看板看起来像"系统不太好用"，
# 也不符合真实业务（现实中 70% 以上咨询应该被自助解决）。
INTENTS = (
    ["qa"] * 12          # 产品咨询：主力
    + ["chitchat"] * 3   # 闲聊
    + ["escalate"] * 2   # 主动转人工
    + ["complaint"] * 2  # 投诉
    + ["refund"] * 1     # 退款
)


def _rand_time(days: int) -> datetime:
    """落在最近 N 天内的随机时间"""
    return datetime.now() - timedelta(
        days=random.uniform(0, days), hours=random.uniform(0, 23)
    )


def get_or_create_demo_user(db, username: str) -> User:
    user = db.query(User).filter(User.username == username).first()
    if user:
        return user
    user = User(username=username, password_hash=get_hash_password("demo123456"), role="user")
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def reset_demo(db) -> None:
    """只删演示数据，不碰真实用户"""
    demo_users = db.query(User).filter(User.username.like(f"{DEMO_PREFIX}%")).all()
    ids = [u.id for u in demo_users]
    if not ids:
        print("没有演示数据可清")
        return
    sids = [s.id for s in db.query(ChatSession).filter(ChatSession.user_id.in_(ids)).all()]
    if sids:
        db.query(Message).filter(Message.session_id.in_(sids)).delete(synchronize_session=False)
    db.query(NoAnswerQuestion).filter(NoAnswerQuestion.user_id.in_(ids)).delete(synchronize_session=False)
    db.query(Ticket).filter(Ticket.user_id.in_(ids)).delete(synchronize_session=False)
    db.query(Feedback).filter(Feedback.user_id.in_(ids)).delete(synchronize_session=False)
    db.query(RequestTrace).filter(RequestTrace.user_id.in_(ids)).delete(synchronize_session=False)
    if sids:
        db.query(ChatSession).filter(ChatSession.id.in_(sids)).delete(synchronize_session=False)
    db.query(User).filter(User.id.in_(ids)).delete(synchronize_session=False)
    db.commit()
    print(f"已清理演示数据：用户 {len(ids)} 个、会话 {len(sids)} 个")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="先清掉旧的演示数据")
    parser.add_argument("--days", type=int, default=7, help="数据落在最近 N 天")
    parser.add_argument("--traces", type=int, default=60, help="生成多少条请求轨迹")
    args = parser.parse_args()

    random.seed(42)   # 固定种子：每次生成同样的分布，方便对比截图
    db = SessionLocal()
    try:
        if args.reset:
            reset_demo(db)

        users = [get_or_create_demo_user(db, f"{DEMO_PREFIX}user{i}") for i in range(1, 4)]

        # ── 会话 ──
        sessions = []
        for user in users:
            for i in range(2):
                s = ChatSession(user_id=user.id, title=f"演示会话 {user.id}-{i+1}")
                db.add(s)
                db.commit()
                db.refresh(s)
                sessions.append(s)

        # ── 请求轨迹 ──
        for _ in range(args.traces):
            user = random.choice(users)
            session = random.choice([s for s in sessions if s.user_id == user.id])
            intent = random.choice(INTENTS)
            # 该转人工的意图一定转；qa 也有小概率因为检索不到而转人工
            escalated = intent in ("complaint", "refund", "escalate") or random.random() < 0.08
            interrupted = intent in ("complaint", "refund") and random.random() < 0.6
            latency = random.randint(3200, 13000)
            timeline = []
            t = 0
            for node in ("intent", "retrieval", "self_check"):
                t += random.randint(300, 2200)
                timeline.append({"event": node, "t_ms": t})

            db.add(RequestTrace(
                trace_id=f"demo-{random.randint(10**11, 10**12)}",
                session_id=session.id,
                user_id=user.id,
                question=random.choice(NORMAL_QUESTIONS + NO_ANSWER_QUESTIONS),
                intent=intent,
                retrieval_count=random.choice([0, 1, 2, 3, 3, 3]),
                top_score=round(random.uniform(0.55, 0.99), 4),
                retry_count=1 if escalated and random.random() < 0.3 else 0,
                self_check_ok=random.random() < 0.9,
                escalated=escalated,
                interrupted=interrupted,
                ticket_id=None,
                answer_chars=random.randint(80, 600),
                llm_calls=random.choice([2, 3, 3, 3, 4]),
                tokens_in=random.randint(400, 1600),
                tokens_out=random.randint(150, 520),
                latency_ms=latency,
                timeline=json.dumps(timeline, ensure_ascii=False),
                created_at=_rand_time(args.days),
            ))

        # ── 未解决问题 ──
        for question in NO_ANSWER_QUESTIONS:
            user = random.choice(users)
            session = random.choice([s for s in sessions if s.user_id == user.id])
            db.add(NoAnswerQuestion(
                user_id=user.id,
                session_id=session.id,
                question=question,
                created_at=_rand_time(args.days),
            ))

        # ── 工单 ──
        for idx, (category, description, status) in enumerate(TICKETS):
            user = users[idx % len(users)]
            session = random.choice([s for s in sessions if s.user_id == user.id])
            db.add(Ticket(
                ticket_id=f"TKT-DEMO-{idx+1:03d}",
                user_id=user.id,
                session_id=session.id,
                description=description,
                category=category,
                status=status,
                created_at=_rand_time(args.days),
            ))

        # ── 反馈（满意度）──
        for _ in range(14):
            user = random.choice(users)
            session = random.choice([s for s in sessions if s.user_id == user.id])
            db.add(Feedback(
                session_id=session.id,
                user_id=user.id,
                rating=random.choice([1, 1, 1, 1, -1]),
                comment=None,
                question=random.choice(NORMAL_QUESTIONS),
                answer="（演示数据）",
                created_at=_rand_time(args.days),
            ))

        db.commit()
        print(
            f"演示数据已生成：用户 {len(users)} 个、会话 {len(sessions)} 个、"
            f"轨迹 {args.traces} 条、未解决问题 {len(NO_ANSWER_QUESTIONS)} 条、"
            f"工单 {len(TICKETS)} 条、反馈 14 条（最近 {args.days} 天）"
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
