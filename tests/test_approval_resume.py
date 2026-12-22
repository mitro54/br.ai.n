"""Phase 3 tests: Seamless approval wait + automatic single-use retry in br.ai.n chat tool calls."""

from __future__ import annotations

import json
import unittest

from fastapi import FastAPI, HTTPException

from cortex.nerves.human_adapter import HumanOrganAdapter


def _build_mock_body_app(*, decision_status: str = "approved") -> tuple[FastAPI, dict]:
    state = {"invoke_calls": 0, "wait_calls": 0, "consumed": set()}
    app = FastAPI()

    @app.post("/v1/capabilities/{capability}/invoke")
    async def invoke(capability: str, body: dict):
        if capability == "vision.confirm_prompt":
            return {"ok": True, "output": {"displayed": True}}
        state["invoke_calls"] += 1
        aid = body.get("approval_id")
        if aid == "apr-abcdef1234" and aid not in state["consumed"]:
            state["consumed"].add(aid)
            return {"ok": True, "organ_id": "hands-primary", "capability": capability, "output": {"done": True}}
        raise HTTPException(
            status_code=403,
            detail=f"Capability '{capability}' requires explicit owner approval. [approval_id=apr-abcdef1234]",
        )

    @app.get("/v1/approvals/{approval_id}/wait")
    async def wait_apr(approval_id: str, timeout_s: float = 90.0):
        _ = timeout_s
        state["wait_calls"] += 1
        return {
            "approval_id": approval_id,
            "status": decision_status,
            "timed_out": decision_status == "pending",
        }

    return app, state


class TestSeamlessApprovalResume(unittest.IsolatedAsyncioTestCase):
    async def test_approved_call_resumes_seamlessly_in_same_turn(self) -> None:
        mock_app, st = _build_mock_body_app(decision_status="approved")
        adapter = HumanOrganAdapter(bus_token="tok", asgi_app=mock_app)

        res = await adapter.invoke_organ_capability(
            "comms.send_external",
            payload={"msg": "send report"},
            wait_for_approval=True,
            approval_timeout_s=5.0,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["output"]["done"], True)
        self.assertEqual(st["wait_calls"], 1)
        self.assertEqual(st["invoke_calls"], 2)

    async def test_denied_and_timed_out_calls_stop_cleanly(self) -> None:
        mock_deny, _ = _build_mock_body_app(decision_status="denied")
        adapter_deny = HumanOrganAdapter(bus_token="tok", asgi_app=mock_deny)
        with self.assertRaises(PermissionError) as cm_deny:
            await adapter_deny.invoke_organ_capability(
                "comms.send_external",
                payload={"msg": "x"},
                wait_for_approval=True,
                approval_timeout_s=2.0,
            )
        self.assertIn("Owner denied", str(cm_deny.exception))

        mock_to, _ = _build_mock_body_app(decision_status="pending")
        adapter_to = HumanOrganAdapter(bus_token="tok", asgi_app=mock_to)
        with self.assertRaises(PermissionError) as cm_to:
            await adapter_to.invoke_organ_capability(
                "comms.send_external",
                payload={"msg": "x"},
                wait_for_approval=True,
                approval_timeout_s=1.0,
            )
        self.assertIn("Timed out waiting", str(cm_to.exception))
        # Ensure JSON serialization safety for tool result string
        self.assertTrue(json.dumps({"err": str(cm_to.exception)}))


if __name__ == "__main__":
    unittest.main()
