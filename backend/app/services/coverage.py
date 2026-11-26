"""覆盖核准与签发领域服务。

业务背景
--------
降采样只给出聚合结果和样本数，审查员缺少一道「按覆盖条件核准发送」的关卡。
本服务维护：

1. 采样窗口（每窗理论点数 ``expected_points=4``，覆盖门槛 ``0.75``）；
2. 覆盖签发单：审查员从页面勾选窗口并「核准发送」，签发时固化同批样本；
3. 聚合分发出站记录：只能消费签发单里不可变的那一批样本，保证
   「页面核准的样本数 == 服务端实际发出的样本数」，可按批次回查；
4. 迟到样本与旧批次组包请求冲突（乐观批次令牌），杜绝确认前后拼接两轮样本。

计数规则（题眼）
----------------
- 重复送达的同一个采样（同 sample_id / 同位置）只占一个有效位置；
- 真实的 ``0`` 是有效值，贡献一个有效位置，不能用 truthy 过滤；
- 覆盖率 = 有效采样位置数 / 该窗理论点数；
- 覆盖率低于门槛的窗口不能签出聚合值，详情中列出缺失位置；
- 值班员补齐后仍在同一张签发单上继续办理，不另开新单。

服务不依赖 FastAPI，便于直接写 pytest 调用；HTTP 编排在 routers/coverage.py。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

CST = timezone(timedelta(hours=8))

# ---- 题设固定口径 ---------------------------------------------------------
EXPECTED_POINTS = 4
COVERAGE_THRESHOLD = 0.75  # 75%
REQUIRED_POINTS = math.ceil(EXPECTED_POINTS * COVERAGE_THRESHOLD - 1e-12)  # 3

ACTIVE_TICKET_ID = "COV-0001"
DOWNSAMPLE_TASK = "DOWN-0001"
AGGREGATE_TASK = "AGGR-0001"
OUTPUT_TOPIC = "iot/downsample/DOWN-0001/window-agg"


def _now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _value_key(value: Any) -> str:
    """没有位置/采样编号时，用值本身作为「重复采样」的去重键。"""
    try:
        return "v:" + json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return f"v:{value!r}"


def coverage_of(valid_points: int, expected_points: int = EXPECTED_POINTS) -> float:
    """有效位置 / 理论点数。"""
    if expected_points <= 0:
        return 0.0
    return round(valid_points / expected_points, 6)


def is_qualified(valid_points: int, expected_points: int = EXPECTED_POINTS,
                 threshold: float = COVERAGE_THRESHOLD) -> bool:
    """达到门槛（含等于）才算具备签发资格。3/4=75% 通过，2/4=50% 不通过。"""
    required = math.ceil(expected_points * threshold - 1e-12)
    return valid_points >= required


def evaluate_deliveries(
    deliveries: Iterable[dict[str, Any] | Any],
    expected_points: int = EXPECTED_POINTS,
    threshold: float = COVERAGE_THRESHOLD,
) -> dict[str, Any]:
    """纯函数：把一批原始送达记录折算成有效位置与覆盖情况。

    接受两种元素：
    - 裸值（int/float/str…）：按首次出现顺序占位置，相同值视为重复采样；
    - dict：可带 ``sample_id`` / ``position``(或「位置」「点位」) /
      ``value``(或「样本值」「值」)。

    去重优先级：sample_id > position > 裸值签名。
    真实的 0 / False 不会被当成缺失——只看键是否存在与 value is not None。
    """
    normalized: list[dict[str, Any]] = []
    for item in deliveries or []:
        if isinstance(item, dict):
            value = item.get("value", item.get("样本值", item.get("值", None)))
            position = item.get("position", item.get("位置", item.get("点位", None)))
            sample_id = item.get("sample_id", item.get("采样编号", item.get("id", None)))
        else:
            value = item
            position = None
            sample_id = None
        normalized.append({"sample_id": sample_id, "position": position, "value": value})

    seen_ids: set[str] = set()
    occupied_positions: dict[int, dict[str, Any]] = {}
    value_only_keys: set[str] = set()
    auto_position = 0

    for sample in normalized:
        value = sample["value"]
        if value is None:
            continue  # 显式 null 才算无效；注意 0 不是 None

        sid = sample["sample_id"]
        raw_pos = sample["position"]
        pos_int: int | None
        try:
            pos_int = int(raw_pos) if raw_pos is not None else None
        except (TypeError, ValueError):
            pos_int = None

        # 1) 同一采样编号的重复送达：只占一个位置。
        if sid is not None and str(sid) in seen_ids:
            continue
        # 2) 同一理论位置已经有有效样本：重复送达不新增位置。
        if pos_int is not None and pos_int in occupied_positions:
            if sid is not None:
                seen_ids.add(str(sid))
            continue
        # 3) 没有可用位置信息的裸值：相同值按重复采样处理，
        #    并按首次出现顺序自动分配理论位置。
        if pos_int is None:
            vk = _value_key(value)
            if vk in value_only_keys:
                continue
            value_only_keys.add(vk)
            auto_position += 1
            pos_int = auto_position

        if sid is not None:
            seen_ids.add(str(sid))
        occupied_positions[pos_int] = {"sample_id": sid, "position": pos_int, "value": value}

    valid = sorted(occupied_positions.values(), key=lambda s: s["position"])
    valid_points = len(valid)
    occupied = {s["position"] for s in valid}
    missing_positions = [p for p in range(1, expected_points + 1) if p not in occupied]
    ratio = coverage_of(valid_points, expected_points)
    qualified = is_qualified(valid_points, expected_points, threshold)

    numeric_values = [s["value"] for s in valid if _is_number(s["value"])]

    def _clean(num: float) -> float | int:
        num = round(num, 4)
        return int(num) if isinstance(num, float) and num.is_integer() else num

    aggregates: dict[str, Any] = {"count": valid_points}
    if numeric_values:
        aggregates.update({
            "avg": _clean(sum(numeric_values) / len(numeric_values)),
            "sum": _clean(sum(numeric_values)),
            "max": max(numeric_values),
            "min": min(numeric_values),
        })

    return {
        "expected_points": expected_points,
        "threshold": threshold,
        "required_points": math.ceil(expected_points * threshold - 1e-12),
        "valid_points": valid_points,
        "coverage": ratio,
        "coverage_percent": round(ratio * 100),
        "qualified": qualified,
        "missing_positions": missing_positions,
        "valid_samples": valid,
        "values": [s["value"] for s in valid],
        "aggregates": aggregates,
        "aggregate_value": aggregates.get("avg"),
    }


class CoverageService:
    """覆盖签发单 + 出站记录的内存领域服务（单例 coverage_service）。"""

    MODULE = "coverage_ticket"

    def __init__(self) -> None:
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> dict[str, Any]:
        """恢复题设初始场景，方便测试/演示反复回到同一起点。"""
        self.ticket_seq = 1
        self.issuance_seq = 0
        self.dispatch_seq = 0

        self.ticket: dict[str, Any] = {
            "id": 1,
            "ticket_id": ACTIVE_TICKET_ID,
            "单号": ACTIVE_TICKET_ID,
            "downsample_task": DOWNSAMPLE_TASK,
            "aggregate_task": AGGREGATE_TASK,
            "source_module": "downsample",
            "output_topic": OUTPUT_TOPIC,
            "expected_points": EXPECTED_POINTS,
            "coverage_threshold": COVERAGE_THRESHOLD,
            "status": "待核准",
            "created_at": _now(),
            "updated_at": _now(),
            "reviewer": "",
            "remark": "",
        }

        def _s(sid: str, pos: int, value: Any, deliveries: int = 1,
               late: bool = False) -> dict[str, Any]:
            return {
                "sample_id": sid,
                "position": pos,
                "value": value,
                "deliveries": deliveries,
                "duplicate": deliveries > 1,
                "late": late,
                "received_at": _now(),
            }

        # 第一窗：P1=0（0 被重复送达一次，deliveries=2），P2=4，P3=8，P4 缺失。
        self.windows: list[dict[str, Any]] = [
            {
                "id": 1,
                "window_id": "W1",
                "code": "WIN-01",
                "窗口编号": "WIN-01",
                "name": "第一窗",
                "窗口名称": "第一窗",
                "start": "10:00",
                "end": "10:05",
                "agg_function": "avg",
                "revision": 1,
                "samples": [
                    _s("S-W1-P1", 1, 0, deliveries=2),  # 重复送一次 0
                    _s("S-W1-P2", 2, 4),
                    _s("S-W1-P3", 3, 8),
                ],
                "dispatched_revision": 0,
            },
            {
                "id": 2,
                "window_id": "W2",
                "code": "WIN-02",
                "窗口编号": "WIN-02",
                "name": "第二窗",
                "窗口名称": "第二窗",
                "start": "10:05",
                "end": "10:10",
                "agg_function": "avg",
                "revision": 1,
                "samples": [
                    _s("S-W2-P1", 1, 2),
                    _s("S-W2-P2", 2, 6),
                ],
                "dispatched_revision": 0,
            },
        ]

        self.issuances: list[dict[str, Any]] = []
        self.dispatches: list[dict[str, Any]] = []
        self.conflicts: list[dict[str, Any]] = []
        return self.state()

    # ------------------------------------------------------------- helpers
    def _find_window(self, ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        text = str(ref).strip()
        for w in self.windows:
            if text in {
                str(w.get("id")), w["window_id"], w["code"],
                w.get("窗口编号", ""), w["name"], w.get("窗口名称", ""),
                f"第{w['id']}窗",
            }:
                return w
        return None

    def _find_ticket(self, ref: Any = None) -> dict[str, Any] | None:
        if ref is None:
            return self.ticket
        text = str(ref).strip()
        if text in {str(self.ticket["id"]), self.ticket["ticket_id"], self.ticket["单号"]}:
            return self.ticket
        return None

    def _find_issuance(self, ref: Any) -> dict[str, Any] | None:
        text = str(ref)
        for iss in self.issuances:
            if text in {str(iss["id"]), iss["issuance_id"]}:
                return iss
        return None

    def _find_dispatch(self, ref: Any) -> dict[str, Any] | None:
        text = str(ref)
        for d in self.dispatches:
            if text in {str(d["id"]), d["dispatch_id"]}:
                return d
        return None

    def _evaluated(self, window: dict[str, Any]) -> dict[str, Any]:
        result = evaluate_deliveries(
            window["samples"],
            expected_points=int(self.ticket["expected_points"]),
            threshold=float(self.ticket["coverage_threshold"]),
        )
        result.update({
            "window_id": window["window_id"],
            "id": window["id"],
            "code": window["code"],
            "窗口编号": window["窗口编号"],
            "name": window["name"],
            "窗口名称": window["窗口名称"],
            "agg_function": window.get("agg_function", "avg"),
            "revision": window["revision"],
            "batch_token": self.batch_token(window),
            # 原始送达样本（含重复送达次数/迟到标记），供审核详情逐位置展示。
            "samples": copy.deepcopy(window["samples"]),
            "delivered_count": sum(int(s.get("deliveries", 1)) for s in window["samples"]),
            "duplicate_delivery_count": sum(
                max(0, int(s.get("deliveries", 1)) - 1) for s in window["samples"]),
            "dispatched_revision": window.get("dispatched_revision", 0),
            "dispatched": window.get("dispatched_revision", 0) >= window["revision"]
            and window["revision"] > 0,
        })
        # 中文键，方便按页面/题面用词直接断言。
        result["有效点数"] = result["valid_points"]
        result["有效位置数"] = result["valid_points"]
        result["理论点数"] = result["expected_points"]
        result["缺失位置"] = [f"第{p}位置" for p in result["missing_positions"]]
        result["覆盖率文本"] = f"{result['coverage_percent']}%"
        result["符合覆盖要求"] = result["qualified"]
        result["可签发"] = result["qualified"] and not result["dispatched"]
        return result

    def batch_token(self, window: dict[str, Any]) -> str:
        return f"{window['window_id']}:r{window['revision']}"

    @staticmethod
    def batch_digest(values: list[Any], sample_refs: list[str]) -> str:
        payload = json.dumps(
            {"values": values, "samples": sample_refs},
            sort_keys=True, ensure_ascii=False, default=str,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def window_views(self) -> list[dict[str, Any]]:
        return [self._evaluated(w) for w in self.windows]

    # ---- 纯计算入口（便于直接传入样本列表核对覆盖口径） ----
    @staticmethod
    def evaluate_samples(deliveries: Iterable[Any],
                         expected_points: int = EXPECTED_POINTS,
                         threshold: float = COVERAGE_THRESHOLD) -> dict[str, Any]:
        return evaluate_deliveries(deliveries, expected_points, threshold)

    calc_coverage = evaluate_samples
    calculate_coverage = evaluate_samples

    @staticmethod
    def coverage_ratio(valid_points: int,
                       expected_points: int = EXPECTED_POINTS) -> float:
        return coverage_of(valid_points, expected_points)

    @staticmethod
    def meets_threshold(valid_points: int,
                        expected_points: int = EXPECTED_POINTS,
                        threshold: float = COVERAGE_THRESHOLD) -> bool:
        return is_qualified(valid_points, expected_points, threshold)

    # --------------------------------------------------------------- reads
    def state(self) -> dict[str, Any]:
        """一站式快照：签发单 + 窗口评估 + 签发记录 + 出站记录。"""
        ticket = copy.deepcopy(self.ticket)
        views = self.window_views()
        ticket["windows"] = views
        ticket["issuances"] = copy.deepcopy(self.issuances)
        ticket["dispatches"] = copy.deepcopy(self.dispatches)
        ticket["conflicts"] = copy.deepcopy(self.conflicts[-10:])
        ticket["有效窗口"] = [w["window_id"] for w in views if w["qualified"]]
        ticket["本轮可签发窗口"] = [w["window_id"] for w in views if w["可签发"]]
        return ticket

    def review_detail(self, ticket_ref: Any = None) -> dict[str, Any]:
        ticket = self._find_ticket(ticket_ref)
        if ticket is None:
            return {"ok": False, "http_status": 404,
                    "message": f"覆盖签发单 {ticket_ref} 不存在"}
        detail = self.state()
        detail["ok"] = True
        return detail

    # 一堆语义别名，兼容不同调用习惯。
    get_ticket = review_detail
    coverage_detail = review_detail
    get_review = review_detail

    def list_tickets(self) -> dict[str, Any]:
        return {"ok": True, "items": [self.state()], "total": 1}

    # --------------------------------------------------------- sample in
    def add_sample(self, ticket_ref: Any = None, window_ref: Any = None,
                   value: Any = None, position: Any = None,
                   sample_id: str | None = None, late: bool = False,
                   **_extra: Any) -> dict[str, Any]:
        """值班员补齐 / 样本送达。真实 0 会被正常接收。"""
        ticket = self._find_ticket(ticket_ref)
        if ticket is None:
            return {"ok": False, "http_status": 404,
                    "message": f"覆盖签发单 {ticket_ref} 不存在"}
        window = self._find_window(window_ref)
        if window is None:
            return {"ok": False, "http_status": 404,
                    "message": f"采样窗口 {window_ref} 不存在"}
        if value is None:
            return {"ok": False, "message": "缺少样本值 value（真实的 0 也是有效样本）"}

        view_before = self._evaluated(window)

        # 未指定位置：优先补第一个缺失位置；没有缺失就顺序追加。
        if position is None:
            missing = view_before["missing_positions"]
            position = missing[0] if missing else len(window["samples"]) + 1
        try:
            pos_int = int(position)
        except (TypeError, ValueError):
            return {"ok": False, "message": f"位置 position={position!r} 不是整数"}

        existing = next((s for s in window["samples"] if int(s["position"]) == pos_int), None)
        duplicate = False
        if existing is not None:
            # 同位置重复送达：只累加送达次数，不新增有效位置，也不拼接第二轮值。
            existing["deliveries"] = int(existing.get("deliveries", 1)) + 1
            existing["duplicate"] = True
            if sample_id and not existing.get("sample_id"):
                existing["sample_id"] = sample_id
            duplicate = True
        else:
            sid = sample_id or f"S-{window['window_id']}-P{pos_int}-r{window['revision'] + 1}"
            window["samples"].append({
                "sample_id": sid,
                "position": pos_int,
                "value": value,
                "deliveries": 1,
                "duplicate": False,
                "late": bool(late),
                "received_at": _now(),
            })
            # 只有有效位置集合变化才推进批次版本。
            window["revision"] += 1

        ticket["updated_at"] = _now()
        view = self._evaluated(window)
        return {
            "ok": True,
            "duplicate": duplicate,
            "message": (
                f"{window['name']} 位置 P{pos_int} 的样本重复送达，仍只计 1 个有效位置"
                if duplicate else
                f"{window['name']} P{pos_int} 已录入样本 {value!r}，"
                f"有效位置 {view['valid_points']}/{view['expected_points']}"
            ),
            "ticket_id": ticket["ticket_id"],
            "window": view,
        }

    receive_sample = add_sample
    fill_position = add_sample
    supplement_sample = add_sample

    def simulate_late_sample(self, ticket_ref: Any = ACTIVE_TICKET_ID,
                             window_ref: Any = "W2",
                             value: Any = 10) -> dict[str, Any]:
        """题设脚本：审批期间第二窗第三个有效样本迟到（落到 P3）。"""
        return self.add_sample(ticket_ref, window_ref, value=value,
                               position=3, sample_id="S-W2-P3-LATE", late=True)

    add_late_sample = simulate_late_sample
    arrive_late_sample = simulate_late_sample

    # -------------------------------------------------------- approval
    def _check_tokens(self, selections: list[dict[str, Any]]) -> dict[str, Any] | None:
        """乐观批次校验：页面看到的 token/样本数与服务端当前批次不一致 => 冲突。"""
        stale: list[dict[str, Any]] = []
        for sel in selections:
            window = self._find_window(sel.get("window_id") or sel.get("window")
                                       or sel.get("window_ref") or sel.get("id"))
            if window is None:
                return {"ok": False, "http_status": 404,
                        "message": f"采样窗口 {sel} 不存在"}
            current_token = self.batch_token(window)
            token = sel.get("batch_token") or sel.get("expected_batch_token")
            revision = sel.get("expected_revision", sel.get("revision"))
            count = sel.get("sample_count", sel.get("valid_points"))
            conflict_reasons = []
            if token is not None and str(token) != current_token:
                conflict_reasons.append(
                    f"批次令牌 {token} 已过期，当前为 {current_token}（审批期间有新样本到达）")
            if revision is not None:
                try:
                    if int(revision) != int(window["revision"]):
                        conflict_reasons.append(
                            f"批次版本 r{revision} 已过期，当前为 r{window['revision']}")
                except (TypeError, ValueError):
                    pass
            if count is not None:
                view = self._evaluated(window)
                try:
                    if int(count) != view["valid_points"]:
                        conflict_reasons.append(
                            f"页面样本数 {count} 与服务端有效位置 {view['valid_points']} 不一致")
                except (TypeError, ValueError):
                    pass
            if conflict_reasons:
                stale.append({
                    "window_id": window["window_id"],
                    "code": window["code"],
                    "reasons": conflict_reasons,
                    "current_batch_token": current_token,
                    "current_revision": window["revision"],
                    "current_valid_points": self._evaluated(window)["valid_points"],
                })
        if stale:
            record = {"at": _now(), "code": "batch_conflict", "stale": stale}
            self.conflicts.append(record)
            return {
                "ok": False,
                "http_status": 409,
                "conflict": True,
                "code": "batch_conflict",
                "message": "组包批次与签发页不一致，已拒绝本次组包以避免拼接两轮样本；"
                           "请刷新为最新批次后在原单继续办理",
                "stale_windows": stale,
                "current_ticket": self.state(),
            }
        return None

    def _normalize_selection(self, window_refs: Any) -> list[dict[str, Any]]:
        """把各种入参形态归一成 [{window_id, batch_token?, sample_count?}]。"""
        if window_refs is None:
            # 默认：所有达到门槛、且当前批次尚未分发的窗口（本轮有效窗口）。
            return [
                {"window_id": w["window_id"],
                 "batch_token": self.batch_token(w),
                 "sample_count": self._evaluated(w)["valid_points"]}
                for w in self.windows
                if self._evaluated(w)["qualified"]
                and w.get("dispatched_revision", 0) < w["revision"]
            ]
        if isinstance(window_refs, str):
            refs = [part.strip() for part in window_refs.split(",") if part.strip()]
            return [{"window_id": r} for r in refs]
        if isinstance(window_refs, (int,)):
            return [{"window_id": window_refs}]
        result: list[dict[str, Any]] = []
        for item in window_refs:
            if isinstance(item, (str, int)):
                result.append({"window_id": item})
            elif isinstance(item, dict):
                result.append(dict(item))
        return result

    def approve(self, ticket_ref: Any = None, window_ids: Any = None,
                selections: Any = None, batch_tokens: dict[str, str] | None = None,
                reviewer: str = "审查员", send: bool = False,
                **_extra: Any) -> dict[str, Any]:
        """审查员核准勾选窗口。低于覆盖门槛的窗口一律不能签出聚合值。

        - 严格模式：勾选集合里只要有一个窗口不达标 / 批次过期，整单拒绝，不写签发；
        - 签发即固化不可变样本快照（同批），后续分发只准消费这份快照。
        """
        ticket = self._find_ticket(ticket_ref)
        if ticket is None:
            return {"ok": False, "http_status": 404,
                    "message": f"覆盖签发单 {ticket_ref} 不存在"}

        if selections is not None:
            chosen = self._normalize_selection(selections)
        else:
            chosen = self._normalize_selection(window_ids)

        # 允许 {W1: "W1:r1"} 形式的 token 映射。
        if batch_tokens:
            for sel in chosen:
                key = str(sel.get("window_id"))
                if key in batch_tokens:
                    sel.setdefault("batch_token", batch_tokens[key])

        if not chosen:
            return {"ok": False,
                    "message": "请至少勾选一个达到覆盖要求的采样窗口再核准发送"}

        resolved: list[tuple[dict[str, Any], dict[str, Any]]] = []
        blocked: list[dict[str, Any]] = []
        for sel in chosen:
            ref = sel.get("window_id") or sel.get("window") or sel.get("id")
            window = self._find_window(ref)
            if window is None:
                return {"ok": False, "http_status": 404,
                        "message": f"采样窗口 {ref} 不存在"}
            view = self._evaluated(window)
            if not view["qualified"]:
                blocked.append({
                    "window_id": window["window_id"],
                    "code": window["code"],
                    "name": window["name"],
                    "valid_points": view["valid_points"],
                    "expected_points": view["expected_points"],
                    "coverage_percent": view["coverage_percent"],
                    "threshold_percent": round(float(ticket["coverage_threshold"]) * 100),
                    "missing_positions": view["missing_positions"],
                    "缺失位置": view["缺失位置"],
                    "message": (
                        f"{window['name']} 有效位置 {view['valid_points']}/"
                        f"{view['expected_points']}（{view['coverage_percent']}%）"
                        f"低于 {round(float(ticket['coverage_threshold']) * 100)}% 门槛，"
                        f"缺失位置 {view['missing_positions']}，不能签出聚合值"
                    ),
                })
            resolved.append((window, sel))

        if blocked:
            return {
                "ok": False,
                "code": "coverage_below_threshold",
                "blocked_windows": blocked,
                "missing": blocked,
                "message": "；".join(b["message"] for b in blocked),
                "ticket_id": ticket["ticket_id"],
            }

        # 核准前再做乐观批次校验（若调用方带了 token）。
        conflict = self._check_tokens(chosen)
        if conflict is not None:
            return conflict

        self.issuance_seq += 1
        iss_id = self.issuance_seq
        window_snapshots = []
        all_values: list[Any] = []
        sample_refs: list[str] = []
        total_samples = 0
        for window, _sel in resolved:
            view = self._evaluated(window)
            snap_samples = copy.deepcopy(view["valid_samples"])
            refs = [str(s.get("sample_id") or f"{window['window_id']}-P{s['position']}")
                    for s in snap_samples]
            digest = self.batch_digest(view["values"], refs)
            snap = {
                "window_id": window["window_id"],
                "code": window["code"],
                "name": window["name"],
                "revision": window["revision"],
                "batch_token": self.batch_token(window),
                "valid_points": view["valid_points"],
                "sample_count": view["valid_points"],  # 签发页采用的样本数
                "expected_points": view["expected_points"],
                "coverage": view["coverage"],
                "coverage_percent": view["coverage_percent"],
                "missing_positions": view["missing_positions"],
                "samples": snap_samples,
                "sample_refs": refs,
                "values": copy.deepcopy(view["values"]),
                "agg_function": window.get("agg_function", "avg"),
                "aggregate_value": view["aggregate_value"],
                "aggregates": copy.deepcopy(view["aggregates"]),
                "digest": digest,
            }
            window_snapshots.append(snap)
            all_values.extend(snap["values"])
            sample_refs.extend(refs)
            total_samples += snap["sample_count"]

        issuance = {
            "id": iss_id,
            "issuance_id": f"ISS-{iss_id:04d}",
            "ticket_id": ticket["ticket_id"],
            "单号": ticket["ticket_id"],
            "batch_token": f"{ticket['ticket_id']}#ISS-{iss_id:04d}",
            "digest": self.batch_digest(all_values, sample_refs),
            "reviewer": reviewer or "审查员",
            "issued_at": _now(),
            "status": "已签发",
            "windows": window_snapshots,
            "sample_count": total_samples,
            "window_count": len(window_snapshots),
            "values": copy.deepcopy(all_values),
        }
        self.issuances.append(issuance)

        ticket["reviewer"] = reviewer or ticket.get("reviewer") or "审查员"
        ticket["updated_at"] = _now()
        ticket["status"] = "部分签发" if len(self.issuances) else "待核准"

        result: dict[str, Any] = {
            "ok": True,
            "message": f"已核准签发 {len(window_snapshots)} 个窗口，共 {total_samples} 个同批样本",
            "ticket_id": ticket["ticket_id"],
            "issuance": copy.deepcopy(issuance),
        }

        if send:
            dispatched = self._dispatch_issuance(issuance)
            result["dispatch"] = dispatched
            result["message"] += f"，并已组包发出 {dispatched['dispatch_id']}"
        return result

    approve_send = approve
    sign_off = approve
    signoff = approve

    # ------------------------------------------------------- dispatch out
    def _dispatch_issuance(self, issuance: dict[str, Any]) -> dict[str, Any]:
        """严格从不可变签发快照复制出站值——绝不重新读实时样本拼接。

        同一张签发单重复请求组包时幂等返回原出站记录，避免重复出站，
        也保证「先核准(send=false)再分发」与「核准并发送」不会产生两包。
        """
        for existing in self.dispatches:
            if existing["issuance_id"] == issuance["issuance_id"]:
                return copy.deepcopy(existing)

        self.dispatch_seq += 1
        dispatch = {
            "id": self.dispatch_seq,
            "dispatch_id": f"DISP-{self.dispatch_seq:04d}",
            "package_id": f"PKG-{self.dispatch_seq:04d}",
            "issuance_id": issuance["issuance_id"],
            "ticket_id": issuance["ticket_id"],
            "batch_token": issuance["batch_token"],
            "digest": issuance["digest"],
            "topic": self.ticket.get("output_topic", OUTPUT_TOPIC),
            "sent_at": _now(),
            "status": "已发出",
            # 出站窗口只来自签发快照。
            "windows": [
                {
                    "window_id": w["window_id"],
                    "code": w["code"],
                    "name": w["name"],
                    "valid_points": w["valid_points"],
                    "sample_count": w["sample_count"],
                    "values": copy.deepcopy(w["values"]),
                    "aggregate_value": w["aggregate_value"],
                    "aggregates": copy.deepcopy(w["aggregates"]),
                    "digest": w["digest"],
                    "batch_token": w["batch_token"],
                }
                for w in issuance["windows"]
            ],
            "values": copy.deepcopy(issuance["values"]),
            "sample_count": issuance["sample_count"],
            "window_count": issuance["window_count"],
            "same_batch": True,
        }
        self.dispatches.append(dispatch)

        # 标记对应窗口当前批次已出站。
        for w in issuance["windows"]:
            live = self._find_window(w["window_id"])
            if live is not None:
                live["dispatched_revision"] = int(w["revision"])

        if all(win.get("dispatched_revision", 0) >= win["revision"]
               or not self._evaluated(win)["qualified"] for win in self.windows):
            # 仍可能有未达标窗口等待补齐，因此单据保持可续办，不做归档。
            self.ticket["status"] = "部分窗口待补齐" if any(
                not self._evaluated(w)["qualified"] for w in self.windows
            ) else "已分发"
        self.ticket["updated_at"] = _now()
        return copy.deepcopy(dispatch)

    def dispatch(self, ticket_ref: Any = None, issuance_id: Any = None,
                 selections: Any = None, window_ids: Any = None,
                 reviewer: str = "聚合分发", **extra: Any) -> dict[str, Any]:
        """聚合分发消费覆盖签发单。

        三种用法：
        1. 给 ``issuance_id``：直接按不可变签发快照组包发出（同批可回查）；
        2. 给 ``selections``（可带 batch_token/sample_count）：先做乐观冲突校验，
           通过后当场签发并发出；批次过期 => 409，不发任何包；
        3. 只给 ticket：把该单最近一次已签发但未出站的签发记录发出，
           没有则按当前所有达标窗口签发并发出。
        """
        ticket = self._find_ticket(ticket_ref)
        if ticket is None and issuance_id is None:
            # 允许 /api/aggregate_sink/dispatch 不带单号，默认活动单。
            ticket = self.ticket
        if ticket is None:
            return {"ok": False, "http_status": 404,
                    "message": f"覆盖签发单 {ticket_ref} 不存在"}

        if issuance_id is not None:
            issuance = self._find_issuance(issuance_id)
            if issuance is None:
                return {"ok": False, "http_status": 404,
                        "message": f"签发记录 {issuance_id} 不存在"}
            dispatched = self._dispatch_issuance(issuance)
            return {"ok": True, "dispatch": dispatched,
                    "message": f"已按签发批次 {issuance['issuance_id']} 发出 "
                               f"{dispatched['window_count']} 窗 / "
                               f"{dispatched['sample_count']} 点"}

        if selections is not None or window_ids is not None:
            chosen = self._normalize_selection(
                selections if selections is not None else window_ids)
            conflict = self._check_tokens(chosen)
            if conflict is not None:
                return conflict
            approved = self.approve(
                ticket["ticket_id"], selections=chosen, reviewer=reviewer, send=True)
            return approved

        # 无显式窗口：优先重放最近一次签发；否则按本轮默认可签发窗口。
        undispatched = [
            iss for iss in reversed(self.issuances)
            if not any(d["issuance_id"] == iss["issuance_id"] for d in self.dispatches)
        ]
        if undispatched:
            dispatched = self._dispatch_issuance(undispatched[0])
            return {"ok": True, "dispatch": dispatched,
                    "message": f"已消费签发单并发出 {dispatched['dispatch_id']}"}

        approved = self.approve(ticket["ticket_id"], reviewer=reviewer, send=True)
        if approved.get("ok"):
            return approved
        # 没有新的达标窗口可签发时，若本轮已有出站包，则幂等返回最近一包，
        # 避免值班员/审查员重复点击「组包分发」产生第二包。
        if self.dispatches:
            latest = copy.deepcopy(self.dispatches[-1])
            return {
                "ok": True,
                "idempotent": True,
                "dispatch": latest,
                "message": f"本轮有效签发窗口均已发出，幂等返回 {latest['dispatch_id']}",
            }
        return approved

    package = dispatch
    package_dispatch = dispatch
    consume_coverage_ticket = dispatch

    # ------------------------------------------------------------ queries
    def list_dispatches(self) -> dict[str, Any]:
        return {"ok": True, "items": copy.deepcopy(self.dispatches),
                "total": len(self.dispatches)}

    def verify_batch(self, dispatch_ref: Any) -> dict[str, Any]:
        """回查：实际出站值必须与签发页那批样本一致（同批可回查）。"""
        dispatch = self._find_dispatch(dispatch_ref)
        if dispatch is None:
            return {"ok": False, "http_status": 404,
                    "message": f"出站记录 {dispatch_ref} 不存在"}
        issuance = self._find_issuance(dispatch["issuance_id"])
        if issuance is None:
            return {"ok": False, "same_batch": False,
                    "message": "找不到对应签发批次，无法回查"}

        same_values = dispatch["values"] == issuance["values"]
        same_count = int(dispatch["sample_count"]) == int(issuance["sample_count"])
        same_digest = dispatch["digest"] == issuance["digest"]
        same_batch = bool(same_values and same_count and same_digest)
        per_window = []
        for dw in dispatch["windows"]:
            iw = next((w for w in issuance["windows"]
                       if w["window_id"] == dw["window_id"]), None)
            per_window.append({
                "window_id": dw["window_id"],
                "valid_points": dw["valid_points"],
                "sample_count": dw["sample_count"],
                "values": dw["values"],
                "same_batch": bool(iw and dw["values"] == iw["values"]
                                   and dw["sample_count"] == iw["sample_count"]),
            })
        return {
            "ok": True,
            "same_batch": same_batch,
            "dispatch_id": dispatch["dispatch_id"],
            "issuance_id": issuance["issuance_id"],
            "ticket_id": dispatch["ticket_id"],
            "batch_token": dispatch["batch_token"],
            "digest": dispatch["digest"],
            "dispatch_sample_count": dispatch["sample_count"],
            "signoff_sample_count": issuance["sample_count"],
            "same_values": same_values,
            "same_count": same_count,
            "same_digest": same_digest,
            "windows": per_window,
            "message": "出站值与签发页样本同批一致，可回查" if same_batch
            else "批次不一致：存在确认前后拼接样本的风险",
        }


coverage_service = CoverageService()


# ---------------------------------------------------------------------------
# 既有通用动作通道（POST /api/{module}/{id}/actions {action, remark?}）适配
# ---------------------------------------------------------------------------

APPROVE_ACTIONS = {"核准发送", "核准", "审核通过", "批准发送", "签发", "核准签发", "同意发送"}
DETAIL_ACTIONS = {"审核详情", "覆盖审核", "覆盖签发单", " coverage", "coverage", "覆盖详情"}
LATE_ACTIONS = {"模拟迟到样本", "迟到样本", "第三点迟到", "模拟迟到", "迟到第三点"}
FILL_ACTIONS = {"补齐样本", "补齐", "录入样本", "补采样本", "补点"}
PACKAGE_ACTIONS = {"组包分发", "组包", "分发", "消费签发单", "按单分发", "核准并分发"}
RESET_ACTIONS = {"重置覆盖场景", "重置场景"}


def parse_remark(remark: str | None) -> dict[str, Any]:
    """从动作备注里解析 window/position/value，兼容 JSON 与 ``W2,3,10`` 简写。"""
    if not remark:
        return {}
    text = remark.strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except (ValueError, TypeError):
        pass
    parts = [p for p in text.replace("：", ":").replace("，", ",").replace(";", ",").split(",")]
    parts = [p.strip() for p in parts if p.strip()]
    out: dict[str, Any] = {}
    if parts:
        out["window_id"] = parts[0]
    if len(parts) >= 2:
        pos = parts[1].lstrip("Pp第").rstrip("位置点")
        out["position"] = pos
    if len(parts) >= 3:
        raw = parts[2]
        try:
            out["value"] = int(raw)
        except ValueError:
            try:
                out["value"] = float(raw)
            except ValueError:
                out["value"] = raw
    return out


def run_coverage_action(action: str, remark: str | None = None,
                        entry_id: Any = None) -> tuple[dict[str, Any] | None, str]:
    """把中文通用动作映射到覆盖领域服务，返回 BaseModuleService 约定的 (entry,message)。"""
    name = (action or "").strip()
    extra = parse_remark(remark)

    if name in RESET_ACTIONS:
        state = coverage_service.reset()
        return {"id": entry_id, "ok": True, "coverage": state}, "覆盖核准场景已重置"

    if name in DETAIL_ACTIONS:
        detail = coverage_service.review_detail(ACTIVE_TICKET_ID)
        return {"id": entry_id, "ok": True, "status": "审核中",
                "coverage": detail}, "已打开覆盖签发单审核详情"

    if name in LATE_ACTIONS:
        result = coverage_service.simulate_late_sample(
            window_ref=extra.get("window_id", "W2"),
            value=extra.get("value", 10),
        )
        if not result.get("ok"):
            return None, result["message"]
        return {"id": entry_id, "ok": True, "coverage": result["window"]}, result["message"]

    if name in FILL_ACTIONS:
        result = coverage_service.add_sample(
            window_ref=extra.get("window_id", "W2"),
            position=extra.get("position"),
            value=extra.get("value"),
        )
        if not result.get("ok"):
            return None, result["message"]
        return {"id": entry_id, "ok": True, "coverage": result["window"]}, result["message"]

    if name in PACKAGE_ACTIONS:
        result = coverage_service.dispatch(
            window_ids=extra.get("window_ids") or extra.get("windows"),
            selections=extra.get("selections"),
        )
        if not result.get("ok"):
            return None, result["message"]
        dispatched = result.get("dispatch") or {}
        entry = {
            "id": entry_id,
            "ok": True,
            "status": "已发出",
            "dispatch_id": dispatched.get("dispatch_id"),
            "issuance_id": dispatched.get("issuance_id"),
            "sample_count": dispatched.get("sample_count"),
            "coverage": result,
        }
        return entry, result["message"]

    if name in APPROVE_ACTIONS:
        # 备注里可带 JSON selections/window_ids；否则核准本轮全部达标窗口并直接发出。
        result = coverage_service.approve(
            window_ids=extra.get("window_ids") or extra.get("windows"),
            selections=extra.get("selections"),
            send=True,
        )
        if not result.get("ok"):
            return None, result["message"]
        entry = {
            "id": entry_id,
            "ok": True,
            "status": "已核准发送",
            "issuance_id": result["issuance"]["issuance_id"],
            "dispatch_id": result.get("dispatch", {}).get("dispatch_id"),
            "sample_count": result["issuance"]["sample_count"],
            "coverage": result,
        }
        return entry, result["message"]

    return None, f"动作「{name}」不属于覆盖核准可执行范围"
