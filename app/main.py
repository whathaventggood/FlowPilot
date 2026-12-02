"""FlowPilot API入口；历史全局/练习工单路由已下线。"""

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from app.api.auth import handle_auth_validation_error
from app.api.auth import router as auth_router
from app.api.diagnoses import router as diagnoses_router
from app.api.projects import router as projects_router
from app.api.resources import router as resources_router
from app.api.tickets import router as tickets_router

app = FastAPI(title="FlowPilot", version="0.2.0")
app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(tickets_router)
app.include_router(resources_router)
app.include_router(diagnoses_router)
app.add_exception_handler(RequestValidationError, handle_auth_validation_error)


@app.get("/health")
def health() -> dict[str, str]:
    """检查进程响应；不代表数据库就绪。"""
    return {"status": "ok"}


@app.get("/version")
def version() -> dict[str, str]:
    """返回当前API版本。"""
    return {"version": "0.2.0"}
