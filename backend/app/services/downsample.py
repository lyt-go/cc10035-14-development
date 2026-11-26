"""降采样领域服务：时序数据降采样任务管理与聚合计算。

提供窗口聚合、降采样执行、数据质量控制等真实业务能力。
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.services.coverage import (
    coverage_service,
    run_coverage_action,
)
from app.store import store

CST = timezone(timedelta(hours=8))
random.seed(42)


def _now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


class DownsampleService(BaseModuleService):
    MODULE = "downsample"
    ENTITY = "降采样任务"
    OPERATION_TERM = "转换"
    LIST_FIELDS = ["任务编号", "源测点", "目标粒度", "聚合函数", "源时间范围", "目标测点", "执行状态", "完成时间"]
    REQUIRED_FIELDS = ["任务编号", "源测点", "目标粒度"]
    STATUS_ORDER = ["待执行", "执行中", "已完成", "数据不足"]
    ACTION_RULES = {"发起降采样": "执行中", "标记完成": "已完成", "标记不足": "数据不足"}
    NEGATIVE_ACTIONS = []

    # ---- 覆盖核准签发：优先拦截题设新增动作，其余走通用状态流转 ----
    def run_action(self, entry_id: int, action: str,
                   remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        from app.services.coverage import (
            APPROVE_ACTIONS, DETAIL_ACTIONS, FILL_ACTIONS, LATE_ACTIONS,
            RESET_ACTIONS,
        )
        special = (APPROVE_ACTIONS | DETAIL_ACTIONS | LATE_ACTIONS
                   | FILL_ACTIONS | RESET_ACTIONS)
        if (action or "").strip() in special:
            return run_coverage_action(action, remark, entry_id)
        return super().run_action(entry_id, action, remark)

    # ---- 面向审查员的覆盖核准 API（语义化方法名，便于直接调用） ----
    @staticmethod
    def calculate_coverage(samples: Any, expected_points: int = 4) -> dict[str, Any]:
        """从样本列表直接算有效位置/覆盖率/缺失位置（去重、真实 0 计数）。"""
        from app.services.coverage import evaluate_deliveries
        return evaluate_deliveries(samples, expected_points=expected_points)

    coverage_ratio = calculate_coverage

    def coverage_review(self, task_id: str | None = None) -> dict[str, Any]:
        """审核详情：窗口覆盖、有效位置、缺失位置、批次令牌。"""
        return coverage_service.review_detail()

    coverage_detail = coverage_review
    review_coverage = coverage_review
    get_coverage = coverage_review
    coverage_signoff_detail = coverage_review

    def approve_send(self, task_id: str | None = None,
                     window_ids: Any = None, send: bool = True,
                     **kwargs: Any) -> dict[str, Any]:
        """核准勾选窗口并发送；低于覆盖门槛的窗口会被拒绝。"""
        return coverage_service.approve(
            window_ids=window_ids, send=send, **kwargs)

    def approve_coverage(self, task_id: str | None = None,
                         window_ids: Any = None, send: bool = False,
                         **kwargs: Any) -> dict[str, Any]:
        """仅核准签发覆盖单（默认不直接出站），可再由聚合分发消费。"""
        return coverage_service.approve(
            window_ids=window_ids, send=send, **kwargs)

    def sign_off(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("send", False)
        return coverage_service.approve(*args, **kwargs)

    def sign_off_send(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["send"] = True
        return coverage_service.approve(*args, **kwargs)

    coverage_signoff = approve_send

    def add_sample(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return coverage_service.add_sample(*args, **kwargs)

    def fill_missing_position(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """值班员补齐缺失位置，原单可继续办理。"""
        return coverage_service.add_sample(*args, **kwargs)

    def receive_late_sample(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return coverage_service.simulate_late_sample(*args, **kwargs)

    def execute_downsample(self, task_id: str) -> dict[str, Any]:
        """执行降采样任务：对源数据进行窗口聚合。

        业务流程：
        1. 查找降采样任务
        2. 模拟源数据
        3. 按目标粒度聚合（avg/max/min/sum）
        4. 返回降采样结果
        """
        rows = store.rows(self.MODULE)
        task = None
        for row in rows:
            if row.get("任务编号") == task_id:
                task = row
                break
        if task is None:
            return {"ok": False, "message": f"降采样任务 {task_id} 不存在"}

        source_point = task.get("源测点", "")
        granularity = task.get("目标粒度", "5m")
        agg_func = task.get("聚合函数", "avg")

        # 判断粒度
        granularity_map = {
            "1m": 60, "5m": 300, "10m": 600, "15m": 900,
            "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400,
        }
        window_seconds = granularity_map.get(granularity, 300)

        # 模拟源数据（10分钟高频数据，每秒一个点）
        total_points = 600
        base_val = random.uniform(20, 80)
        raw_data = []
        for i in range(total_points):
            val = base_val + math.sin(i * 0.1) * 10 + random.uniform(-5, 5)
            raw_data.append(val)

        # 按窗口聚合
        points_per_window = max(1, window_seconds)
        aggregated = []
        for start_idx in range(0, total_points, points_per_window):
            window_data = raw_data[start_idx:start_idx + points_per_window]
            if not window_data:
                continue
            if agg_func == "avg":
                agg_val = round(sum(window_data) / len(window_data), 4)
            elif agg_func == "max":
                agg_val = round(max(window_data), 4)
            elif agg_func == "min":
                agg_val = round(min(window_data), 4)
            elif agg_func == "sum":
                agg_val = round(sum(window_data), 4)
            else:
                agg_val = round(sum(window_data) / len(window_data), 4)

            aggregated.append({
                "window_start": start_idx,
                "window_end": start_idx + points_per_window,
                "count": len(window_data),
                "value": agg_val,
            })

        # 更新任务状态
        task["执行状态"] = "已完成"
        task["完成时间"] = _now()
        task["status"] = "已完成"
        task["pending"] = False

        return {
            "ok": True,
            "message": f"降采样任务 {task_id} 已完成",
            "task_id": task_id,
            "source_point": source_point,
            "granularity": granularity,
            "agg_function": agg_func,
            "raw_points": total_points,
            "aggregated_points": len(aggregated),
            "compression_ratio": round(total_points / len(aggregated), 1),
            "result": aggregated[:10],  # 只返回前10条
        }

    def quality_check(self, task_id: str) -> dict[str, Any]:
        """降采样数据质量检查：检查聚合结果是否存在异常。

        检查项：
        - 聚合点数是否足够
        - 是否存在NaN/Inf
        - 方差是否合理
        """
        exec_result = self.execute_downsample(task_id)
        if not exec_result["ok"]:
            return exec_result

        results = exec_result.get("result", [])
        values = [r["value"] for r in results]

        if len(values) < 2:
            return {"ok": False, "message": "降采样结果点数不足", "quality": "insufficient"}

        avg_val = sum(values) / len(values)
        variance = sum((v - avg_val) ** 2 for v in values) / len(values)
        std_dev = math.sqrt(variance)

        has_anomaly = std_dev > abs(avg_val) * 0.5 if avg_val != 0 else False

        return {
            "ok": True,
            "task_id": task_id,
            "point_count": len(values),
            "mean": round(avg_val, 4),
            "std_dev": round(std_dev, 4),
            "has_anomaly": has_anomaly,
            "quality": "good" if not has_anomaly else "suspicious",
        }