"""覆盖核准签发与聚合分发同批消费的领域测试。

锁定题设口径：每窗 4 个理论点、门槛 75%；第一窗 0/4/8 且 0 重复一次
=> 3 个有效位置（75%，可签发）；第二窗初始 2 点（50%，不可签发），
第三点迟到后与旧批次组包冲突（409 语义），但可在原单继续办理。
"""
from __future__ import annotations

import pytest

from app.services.coverage import (
    CoverageService,
    evaluate_deliveries,
    coverage_service,
)
from app.services.downsample import DownsampleService
from app.services.aggregate_sink import AggregateSinkService


@pytest.fixture
def svc():
    """每个用例一份独立内存场景，避免单例顺序污染。"""
    return CoverageService()


class TestCoverageMath:
    def test_duplicate_zero_occupies_single_position(self):
        result = evaluate_deliveries([0, 4, 8, 0], expected_points=4)
        assert result["valid_points"] == 3
        assert result["coverage_percent"] == 75
        assert result["qualified"] is True
        assert result["missing_positions"] == [4]
        assert result["values"] == [0, 4, 8]
        assert result["aggregate_value"] == 4

    def test_real_zero_is_valid_not_truthiness_filtered(self):
        result = evaluate_deliveries([0], expected_points=4)
        assert result["valid_points"] == 1
        assert result["values"] == [0]
        assert 0 in result["values"]

    def test_two_points_below_threshold(self):
        result = evaluate_deliveries([2, 6], expected_points=4)
        assert result["valid_points"] == 2
        assert result["coverage_percent"] == 50
        assert result["qualified"] is False
        assert result["missing_positions"] == [3, 4]

    def test_position_dedup_keeps_one_slot(self):
        deliveries = [
            {"sample_id": "a", "position": 1, "value": 0},
            {"sample_id": "a", "position": 1, "value": 0},  # 同编号重复
            {"sample_id": "b", "position": 2, "value": 4},
        ]
        result = evaluate_deliveries(deliveries)
        assert result["valid_points"] == 2


class TestScriptedScenario:
    def test_seed_windows_match_prompt(self, svc):
        state = svc.state()
        w1, w2 = state["windows"]
        assert (w1["window_id"], w1["valid_points"], w1["qualified"]) == ("W1", 3, True)
        assert (w2["window_id"], w2["valid_points"], w2["qualified"]) == ("W2", 2, False)
        # 0 的重复送达被标记为两次投递但只占一个位置。
        p1 = next(s for s in w1["samples"] if s["position"] == 1)
        assert p1["value"] == 0 and p1["deliveries"] == 2 and p1["duplicate"] is True

    def test_below_threshold_window_cannot_sign(self, svc):
        result = svc.approve(window_ids=["W2"])
        assert result["ok"] is False
        assert result["code"] == "coverage_below_threshold"
        assert result["blocked_windows"][0]["missing_positions"] == [3, 4]
        assert svc.list_dispatches()["total"] == 0

    def test_approve_w1_dispatches_exact_same_batch(self, svc):
        result = svc.approve_send(window_ids=["W1"], send=True)
        assert result["ok"] is True
        dispatch = result["dispatch"]
        assert dispatch["sample_count"] == 3
        win = dispatch["windows"][0]
        assert win["window_id"] == "W1"
        assert win["valid_points"] == 3
        assert win["values"] == [0, 4, 8]
        verify = svc.verify_batch(dispatch["dispatch_id"])
        assert verify["same_batch"] is True

    def test_late_sample_conflicts_with_stale_package(self, svc):
        svc.approve_send(window_ids=["W1"], send=True)
        late = svc.simulate_late_sample()
        assert late["window"]["valid_points"] == 3
        assert late["window"]["batch_token"] == "W2:r2"

        conflict = svc.dispatch(selections=[
            {"window_id": "W2", "batch_token": "W2:r1", "sample_count": 2},
        ])
        assert conflict["ok"] is False
        assert conflict["http_status"] == 409
        assert conflict["conflict"] is True
        # 冲突请求不得产生第二包，也不得拼接迟到样本。
        dispatches = svc.list_dispatches()["items"]
        assert len(dispatches) == 1
        assert [(w["window_id"], w["valid_points"])
                for w in dispatches[0]["windows"]] == [("W1", 3)]

    def test_w2_continues_on_same_ticket_after_refresh(self, svc):
        svc.approve_send(window_ids=["W1"], send=True)
        svc.simulate_late_sample()
        ok = svc.approve_send(selections=[
            {"window_id": "W2", "batch_token": "W2:r2", "sample_count": 3},
        ], send=True)
        assert ok["ok"] is True
        assert ok["issuance"]["ticket_id"] == "COV-0001"
        ids = [d["dispatch_id"] for d in svc.list_dispatches()["items"]]
        assert ids == ["DISP-0001", "DISP-0002"]
        assert svc.verify_batch("DISP-0002")["same_batch"] is True

    def test_duty_fill_missing_position(self, svc):
        result = svc.add_sample(window_ref="W2", position=3, value=5)
        assert result["ok"] is True
        assert result["window"]["valid_points"] == 3
        approved = svc.approve_send(window_ids=["W2"], send=True)
        assert approved["ok"] is True
        assert approved["issuance"]["ticket_id"] == "COV-0001"

    def test_duplicate_redelivery_does_not_add_position(self, svc):
        before = svc.review_detail()["windows"][0]["valid_points"]
        result = svc.add_sample(window_ref="W1", position=1, value=0)
        assert result["duplicate"] is True
        after = svc.review_detail()["windows"][0]["valid_points"]
        assert before == after == 3

    def test_dispatch_same_issuance_is_idempotent(self, svc):
        approved = svc.approve(window_ids=["W1"], send=False)
        iss = approved["issuance"]["issuance_id"]
        d1 = svc.dispatch(issuance_id=iss)["dispatch"]["dispatch_id"]
        d2 = svc.dispatch(issuance_id=iss)["dispatch"]["dispatch_id"]
        assert d1 == d2
        assert svc.list_dispatches()["total"] == 1


class TestGenericActions:
    @pytest.fixture(autouse=True)
    def _reset_global(self):
        coverage_service.reset()
        yield
        coverage_service.reset()

    def test_downsample_generic_approve_action(self):
        service = DownsampleService()
        entry, message = service.run_action(1, "核准发送")
        assert entry is not None and entry["dispatch_id"] == "DISP-0001"
        assert "3" in message

    def test_generic_approve_blocks_w2_only_selection_in_remark(self):
        service = DownsampleService()
        entry, message = service.run_action(
            1, "核准发送", '{"window_ids": ["W2"]}')
        assert entry is None
        assert "75" in message or "门槛" in message

    def test_aggregate_consume_ticket_method(self):
        DownsampleService().run_action(1, "核准发送")
        result = AggregateSinkService().consume_coverage_ticket(
            issuance_id="ISS-0001")
        assert result["ok"] is True
        assert result["dispatch"]["sample_count"] == 3
