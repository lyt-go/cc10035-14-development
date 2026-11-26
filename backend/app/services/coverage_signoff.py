"""覆盖签发单服务的常见命名别名。

核心实现位于 app.services.coverage；这里保留 coverage_signoff 这一语义模块名，
方便按「覆盖签发 / coverage sign-off」命名的调用方与测试导入。
"""
from __future__ import annotations

from app.services.coverage import (
    ACTIVE_TICKET_ID,
    COVERAGE_THRESHOLD,
    EXPECTED_POINTS,
    CoverageService,
    coverage_service,
    evaluate_deliveries,
    is_qualified,
    run_coverage_action,
)


class CoverageSignoffService(CoverageService):
    """与 CoverageService 完全一致，仅使用业务惯用语命名。"""


class CoverageTicketService(CoverageService):
    """覆盖签发单服务的另一常见命名。"""


coverage_signoff_service = CoverageSignoffService()
coverage_ticket_service = CoverageTicketService()

__all__ = [
    "CoverageService",
    "CoverageSignoffService",
    "CoverageTicketService",
    "coverage_service",
    "coverage_signoff_service",
    "coverage_ticket_service",
    "evaluate_deliveries",
    "is_qualified",
    "run_coverage_action",
    "ACTIVE_TICKET_ID",
    "EXPECTED_POINTS",
    "COVERAGE_THRESHOLD",
]
