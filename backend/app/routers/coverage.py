"""覆盖核准 / 签发 / 分发的 HTTP 接口。

除了一组 /api/coverage/* 资源式路径，也在 downsample 与 aggregate_sink
模块路径下提供语义别名，方便从两个业务页面与既有动作体系接入。

所有写接口同时接受 JSON body 与 query/form 参数，字段名兼容中英文常见写法。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.services.coverage import ACTIVE_TICKET_ID, coverage_service

router = APIRouter(prefix="/api", tags=["覆盖核准签发"])


async def _payload(request: Request) -> dict[str, Any]:
    data: dict[str, Any] = {}
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        try:
            raw = await request.json()
            if isinstance(raw, dict):
                data.update(raw)
        except Exception:
            pass
    elif "form" in ctype:
        try:
            form = await request.form()
            data.update({k: v for k, v in form.items()})
        except Exception:
            pass
    # query 参数作为补充（cross_module 风格），不覆盖已提交的 JSON 字段。
    for key, value in request.query_params.items():
        data.setdefault(key, value)
    return data


def _ref(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    return default


def _windows_from(data: dict[str, Any]) -> Any:
    return _ref(data, "window_ids", "windows", "selections", "selected_windows",
                "窗口", "勾选窗口", "采样窗口")


def _response(result: dict[str, Any]) -> JSONResponse | dict[str, Any]:
    status = int(result.pop("http_status", 200) or 200) if isinstance(result, dict) else 200
    if status >= 400:
        return JSONResponse(status_code=status, content=result)
    return result


# ============================ 覆盖签发单读取 ============================

@router.get("/coverage/state")
def coverage_state() -> dict[str, Any]:
    result = coverage_service.state()
    result["ok"] = True
    return result


@router.post("/coverage/reset")
def coverage_reset() -> dict[str, Any]:
    state = coverage_service.reset()
    state["ok"] = True
    state["message"] = "覆盖核准场景已重置为题设初始状态"
    return state


@router.get("/coverage/tickets")
def coverage_tickets() -> dict[str, Any]:
    return coverage_service.list_tickets()


@router.get("/coverage/tickets/{ticket_ref}")
def coverage_ticket_detail(ticket_ref: str) -> Any:
    return _response(coverage_service.review_detail(ticket_ref))


# 语义别名：降采样页 / 聚合分发页都能直接取当前覆盖签发单。
@router.get("/downsample/coverage")
@router.get("/downsample/review")
@router.get("/downsample/coverage-ticket")
def downsample_coverage_active() -> dict[str, Any]:
    result = coverage_service.review_detail(ACTIVE_TICKET_ID)
    return result


@router.get("/aggregate_sink/coverage")
@router.get("/aggregate_sink/coverage-ticket")
def aggregate_coverage_active() -> dict[str, Any]:
    result = coverage_service.review_detail(ACTIVE_TICKET_ID)
    return result


# ============================ 样本录入 / 迟到 ============================

@router.post("/coverage/tickets/{ticket_ref}/samples")
async def coverage_add_sample(ticket_ref: str, request: Request) -> Any:
    data = await _payload(request)
    result = coverage_service.add_sample(
        ticket_ref=ticket_ref,
        window_ref=_ref(data, "window_id", "window", "window_ref", "code", "窗口", "采样窗口"),
        value=_ref(data, "value", "样本值", "值", "sample_value"),
        position=_ref(data, "position", "位置", "点位"),
        sample_id=_ref(data, "sample_id", "采样编号"),
        late=bool(data.get("late", False)),
    )
    return _response(result)


@router.post("/coverage/tickets/{ticket_ref}/fill")
async def coverage_fill(ticket_ref: str, request: Request) -> Any:
    return await coverage_add_sample(ticket_ref, request)


@router.post("/coverage/tickets/{ticket_ref}/late-sample")
async def coverage_late_sample(ticket_ref: str, request: Request) -> Any:
    data = await _payload(request)
    result = coverage_service.simulate_late_sample(
        ticket_ref=ticket_ref,
        window_ref=_ref(data, "window_id", "window", "window_ref", default="W2"),
        value=_ref(data, "value", "样本值", "值", default=10),
    )
    return _response(result)


@router.post("/downsample/coverage/late-sample")
async def downsample_late_sample(request: Request) -> Any:
    data = await _payload(request)
    result = coverage_service.simulate_late_sample(
        ticket_ref=_ref(data, "ticket_id", "ticket_ref", default=ACTIVE_TICKET_ID),
        window_ref=_ref(data, "window_id", "window", default="W2"),
        value=_ref(data, "value", "样本值", default=10),
    )
    return _response(result)


# ============================ 核准签发 ============================

@router.post("/coverage/tickets/{ticket_ref}/approve")
async def coverage_approve(ticket_ref: str, request: Request) -> Any:
    data = await _payload(request)
    send = data.get("send", data.get("and_send", True))
    if isinstance(send, str):
        send = send not in {"false", "0", "否", "仅签发"}
    result = coverage_service.approve(
        ticket_ref=ticket_ref,
        window_ids=_windows_from(data),
        selections=data.get("selections"),
        batch_tokens=data.get("batch_tokens"),
        reviewer=str(_ref(data, "reviewer", "审查员", default="审查员")),
        send=bool(send),
    )
    return _response(result)


@router.post("/downsample/approve-send")
@router.post("/downsample/coverage/approve")
async def downsample_approve_send(request: Request) -> Any:
    data = await _payload(request)
    send = data.get("send", True)
    if isinstance(send, str):
        send = send not in {"false", "0", "否"}
    result = coverage_service.approve(
        ticket_ref=_ref(data, "ticket_id", "ticket_ref", default=ACTIVE_TICKET_ID),
        window_ids=_windows_from(data),
        selections=data.get("selections"),
        batch_tokens=data.get("batch_tokens"),
        reviewer=str(_ref(data, "reviewer", "审查员", default="审查员")),
        send=bool(send),
    )
    return _response(result)


# ============================ 组包 / 分发消费 ============================

@router.post("/coverage/tickets/{ticket_ref}/package")
@router.post("/coverage/tickets/{ticket_ref}/dispatch")
async def coverage_package(ticket_ref: str, request: Request) -> Any:
    data = await _payload(request)
    result = coverage_service.dispatch(
        ticket_ref=ticket_ref,
        issuance_id=_ref(data, "issuance_id", "issuance", "签发单号"),
        selections=data.get("selections") or _windows_from(data),
        window_ids=None if data.get("selections") is not None else _windows_from(data),
        reviewer=str(_ref(data, "reviewer", default="聚合分发")),
    )
    return _response(result)


@router.post("/aggregate_sink/dispatch")
@router.post("/aggregate_sink/package")
async def aggregate_dispatch(request: Request) -> Any:
    data = await _payload(request)
    result = coverage_service.dispatch(
        ticket_ref=_ref(data, "ticket_id", "ticket_ref", "coverage_ticket",
                        default=ACTIVE_TICKET_ID),
        issuance_id=_ref(data, "issuance_id", "issuance"),
        selections=data.get("selections") or _windows_from(data),
        window_ids=None if data.get("selections") is not None else _windows_from(data),
        reviewer=str(_ref(data, "reviewer", default="聚合分发")),
    )
    return _response(result)


# ============================ 出站记录 / 批次回查 ============================

@router.get("/coverage/dispatches")
def coverage_dispatches() -> dict[str, Any]:
    return coverage_service.list_dispatches()


@router.get("/aggregate_sink/dispatches")
def aggregate_dispatches() -> dict[str, Any]:
    return coverage_service.list_dispatches()


@router.get("/coverage/dispatches/{dispatch_ref}")
def coverage_dispatch_detail(dispatch_ref: str) -> Any:
    dispatch = coverage_service._find_dispatch(dispatch_ref)
    if dispatch is None:
        return _response({"ok": False, "http_status": 404,
                          "message": f"出站记录 {dispatch_ref} 不存在"})
    return {"ok": True, "dispatch": dispatch}


@router.get("/coverage/verify/{dispatch_ref}")
def coverage_verify(dispatch_ref: str) -> Any:
    return _response(coverage_service.verify_batch(dispatch_ref))
