from fastapi import APIRouter, Depends
from share.db.database import get_db
from modules.auth.dependencies import get_current_user
from modules.auth.service import AuthService
from schemas.auth import RegisterRequest, TokenResponse, UserResponse, RegisterResponse
from sqlalchemy.orm import Session
from fastapi.security import OAuth2PasswordRequestForm


router=APIRouter(prefix="/auth",tags=["auth"])

auth_service = AuthService()

@router.post("/register", response_model=RegisterResponse)
def register(request:RegisterRequest, db: Session = Depends(get_db)):
    """注册"""
    
    user = auth_service.register(db, request.username, request.password)
    # 注意：注册接口**不接受** role 参数，新用户一律是 user。
    # 允许前端传 role 就等于允许任何人注册成坐席、自己批自己的退款。
    return RegisterResponse(
        message="注册成功",
        user=UserResponse(user_id=user.id, username=request.username,
                          role=getattr(user, "role", "user") or "user"),
    )
  
    
@router.post("/login", response_model=TokenResponse)
def login( db: Session = Depends(get_db),  form: OAuth2PasswordRequestForm = Depends(),):
    """登录"""
    
    token = auth_service.login(db, form.username, form.password)
    return TokenResponse(access_token=token,token_type="Bearer")


@router.get("/me", response_model=UserResponse)
def me(current_user=Depends(get_current_user)):
    """当前登录用户（含角色）

    前端为什么需要它：
      JWT 是无状态的，刷新页面后前端只有 token、没有用户信息。
      而"要不要显示坐席工作台/运营看板入口"取决于 role，
      所以必须有个接口把 token 换成"我是谁、我是什么角色"。
    """
    from modules.auth.roles import role_of
    return UserResponse(
        user_id=current_user.id,
        username=current_user.username,
        role=role_of(current_user),
    )
   


