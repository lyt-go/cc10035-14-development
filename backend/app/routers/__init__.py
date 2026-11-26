"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import coverage, cross_module, resource

# coverage 的语义别名（如 /api/downsample/coverage）必须在通用资源路由之前注册，
# 否则 /api/{module}/{entry_id} 会把 coverage 当成数字 entry_id 匹配失败。
ROUTERS = [coverage, cross_module, resource]
