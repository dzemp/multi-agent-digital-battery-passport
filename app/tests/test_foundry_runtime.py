"""Foundry response parsing and failure diagnostics, without network calls."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import helpers  # noqa: F401 - adds the app to sys.path
from passport import decision_model, exec_views, foundry_runtime, provenance

ENDPOINT = "https://unit.services.ai.azure.com/api/projects/passport"
DECISION = {"deployment": decision_model.DEPLOYMENT, "model": decision_model.MODEL,
            "version": decision_model.VERSION, "threshold": decision_model.DEFAULT_THRESHOLD}
CONFIG = {"project_endpoint": ENDPOINT, "roles": {"supplier": {
    "kind": "hosted", "name": "dbp-supplier", "version": "1", "model": "unit", "model_version": "1",
    "endpoint": f"{ENDPOINT}/agents/dbp-supplier/endpoint/protocols/openai/responses?api-version=v1"}}}


class HostedResponses(unittest.TestCase):
    def run_response(self, response):
        raw = Mock(headers={"x-agent-session-id": "unit-session", "x-request-id": "unit-request",
                            "authorization": "Bearer do-not-report"})
        raw.parse.return_value = response
        with patch.object(foundry_runtime, "OpenAI") as client:
            create = client.return_value.__enter__.return_value.responses.with_raw_response.create
            create.return_value = raw
            runner = foundry_runtime.FoundryRunner(CONFIG, credential=Mock())
            return runner.run("supplier", "unit-task-001", {}, Mock())

    def test_completed_response_retains_decision_and_usage(self):
        decision = {"action": "defer", "reason": "Missing evidence", "evidence_ids": []}
        result, metadata = self.run_response(SimpleNamespace(
            status="completed", output_text=json.dumps(decision),
            usage=SimpleNamespace(input_tokens=42, output_tokens=12)))
        self.assertEqual(result, decision)
        self.assertEqual((metadata["input_tokens"], metadata["output_tokens"]), (42, 12))

    def test_failed_response_preserves_provider_error_and_correlation_only(self):
        response = SimpleNamespace(
            status="failed", id="unit-response", incomplete_details=None,
            error=SimpleNamespace(code="server_error",
                                  message="Expected ResponseStream for streaming, got AgentResponse"))
        with self.assertRaisesRegex(RuntimeError, "server_error: Expected ResponseStream") as raised:
            self.run_response(response)
        message = str(raised.exception)
        for identifier in ("response_id=unit-response", "session_id=unit-session", "request_id=unit-request"):
            self.assertIn(identifier, message)
        self.assertNotIn("do-not-report", message)

    def test_lifecycle_usage_is_recorded_without_overwriting_other_metadata(self):
            config = {"project_endpoint": ENDPOINT, "roles": {"lifecycle": {
                "kind": "hosted", "name": "dbp-lifecycle", "version": "1", "model": "unit", "model_version": "1",
                "endpoint": f"{ENDPOINT}/agents/dbp-lifecycle/endpoint/protocols/invocations"}}}
            decision = {"action": "defer", "reason": "Event incomplete", "evidence_ids": []}
            for usage, expected in (
                ({"input_tokens": 90, "output_tokens": 20, "hosting": "x", "model": "y"}, (90, 20)),
                ({"input_tokens": "90", "output_tokens": -1}, (None, None)), ([1, 2], (None, None))
            ):
                with self.subTest(usage=usage), patch.object(foundry_runtime.httpx, "Client") as client:
                    post = client.return_value.__enter__.return_value.post
                    post.return_value.json.return_value = {"decision": decision, "usage": usage}
                    result, metadata = foundry_runtime.FoundryRunner(config, credential=Mock()).run(
                        "lifecycle", "unit-task-003", {}, Mock())
                self.assertEqual(result, decision)
                self.assertEqual((metadata["input_tokens"], metadata["output_tokens"]), expected)
                self.assertEqual((metadata["hosting"], metadata["model"]), ("hosted", "unit"))

    def test_missing_error_and_incomplete_reason_are_explicit(self):
        for details, expected in ((None, "Foundry returned no error details"),
                                  (SimpleNamespace(reason="max_output_tokens"), "Incomplete: max_output_tokens")):
            with self.subTest(details=details), self.assertRaisesRegex(RuntimeError, expected):
                self.run_response(SimpleNamespace(status="incomplete", id="unit-response",
                                                  error=None, incomplete_details=details))

    def test_completed_response_without_text_is_reported_not_parsed_as_json(self):
        for output, usage, expected in (
            ([], SimpleNamespace(input_tokens=0, output_tokens=0), "output items: none; output tokens: 0"),
            ([SimpleNamespace(type="reasoning")], None, "output items: reasoning; output tokens: not reported"),
        ):
            response = SimpleNamespace(status="completed", id="unit-response", output=output, output_text="",
                                       usage=usage)
            with self.subTest(expected=expected), self.assertRaises(RuntimeError) as raised:
                self.run_response(response)
            message = str(raised.exception)
            self.assertIn(f"completed without answer text ({expected})", message)
            self.assertIn("response_id=unit-response; session_id=unit-session; request_id=unit-request", message)


class PromptResponses(unittest.TestCase):
    def test_agent_reference_is_sent_on_initial_and_tool_continuation_requests(self):
        config = {"project_endpoint": ENDPOINT, "roles": {"carbon": {
            "kind": "prompt", "name": "dbp-carbon", "version": "2", "model": "unit", "model_version": "1"}}}
        decision = {"action": "defer", "reason": "Missing inputs", "evidence_ids": []}
        function = {"type": "function_call", "name": "read_section", "call_id": "read-state",
                    "arguments": json.dumps({"section": "state"})}
        tool = SimpleNamespace(**function, model_dump=Mock(return_value=function))
        reader = Mock(return_value={"readiness": "inputs_incomplete"})
        with patch.object(foundry_runtime, "AIProjectClient") as factory:
            project = factory.return_value.__enter__.return_value
            client = project.get_openai_client.return_value.__enter__.return_value.with_options.return_value
            client.responses.create.side_effect = [
                SimpleNamespace(status="completed", output=[tool],
                                usage=SimpleNamespace(input_tokens=10, output_tokens=2)),
                SimpleNamespace(status="completed", output=[], output_text=json.dumps(decision),
                                usage=SimpleNamespace(input_tokens=8, output_tokens=4))]
            result, metadata = foundry_runtime.FoundryRunner(config, credential=Mock()).run(
                "carbon", "unit-task-002", {}, reader)
        self.assertEqual(client.responses.create.call_count, 2)
        for request in client.responses.create.call_args_list:
            self.assertEqual(request.kwargs["extra_body"], {"agent_reference": {
                "name": "dbp-carbon", "version": "2", "type": "agent_reference"}})
        reader.assert_called_once_with("unit-task-002", "carbon", "state")
        self.assertEqual(result, decision)
        self.assertEqual((metadata["input_tokens"], metadata["output_tokens"]), (18, 6))


class DecisionModelRuntime(unittest.TestCase):
    @staticmethod
    def response(payload, status=200):
        raw = Mock(status_code=status, headers={})
        raw.json.return_value = payload
        return raw

    @staticmethod
    def credential():
        credential = Mock()
        credential.get_token.return_value = SimpleNamespace(token="unit-token")
        return credential

    def test_threshold_and_invalid_probability_fail_closed(self):
        self.assertEqual(decision_model.decide("carbon", {"type": "noul", "noul": 0.79}), ("defer", 0.79))
        with self.assertRaisesRegex(ValueError, "invalid probability"):
            decision_model.decide("carbon", {"type": "noul", "noul": float("nan")})

    def test_request_timeout_is_capped_by_remaining_agent_budget(self):
        response = self.response({"answers": {"action": {"type": "noul", "noul": 0.94}}})
        with patch.object(decision_model.httpx, "post", return_value=response) as post:
            decision_model.run(ENDPOINT, decision_model.DEPLOYMENT, "carbon", {}, self.credential(),
                               timeout=0.05)
        self.assertLessEqual(post.call_args.kwargs["timeout"], 0.05)

    def test_throttling_waits_for_retry_after_within_the_budget(self):
        throttled = self.response({}, status=429)
        throttled.headers = {"retry-after": "7"}
        ok = self.response({"answers": {"action": {"type": "noul", "noul": 0.94}}})
        sleep = Mock()
        with patch.object(decision_model.httpx, "post", side_effect=[throttled, throttled, ok]):
            result = decision_model.run(ENDPOINT, decision_model.DEPLOYMENT, "carbon", {}, self.credential(),
                                        sleep=sleep, timeout=120)
        self.assertEqual(result["action"], "calculate")
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [7.0, 7.0])

        sleep.reset_mock()
        throttled.headers = {"retry-after": "45"}
        with patch.object(decision_model.httpx, "post", return_value=throttled) as post, \
                self.assertRaisesRegex(RuntimeError, "HTTP 429"):
            decision_model.run(ENDPOINT, decision_model.DEPLOYMENT, "carbon", {}, self.credential(),
                               sleep=sleep, timeout=30)
        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()
        self.assertEqual(decision_model.retry_delay(Mock(headers={}), 3), 8)

    def test_carbon_uses_typed_action_without_calling_its_prompt_agent(self):
        config = {"project_endpoint": ENDPOINT, "decision": DECISION, "roles": {"carbon": {
            "kind": "prompt", "name": "dbp-carbon", "version": "2", "model": "current-model",
            "model_version": "1"}}}
        state = {"state": {"readiness": "ready"}, "calculator": {"available": True}}
        reader = Mock(side_effect=lambda _task, _role, section: state[section])
        response = self.response({"answers": {"action": {"type": "noul", "noul": 0.94}},
                                  "usage": {"input_tokens": 15, "output_tokens": 2}})
        with patch.object(foundry_runtime.decision_model.httpx, "post", return_value=response) as post, \
                patch.object(foundry_runtime, "AIProjectClient") as prompt_client:
            decision, metadata = foundry_runtime.FoundryRunner(
                config, credential=self.credential()).run("carbon", "unit-task-010", {}, reader)
        self.assertEqual(decision["action"], "calculate")
        self.assertEqual(reader.call_count, 2)
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], "https://unit.cognitiveservices.azure.com"
                         + decision_model.PATH)
        self.assertFalse(prompt_client.called)
        self.assertEqual(metadata["model_usage"], [{"model": decision_model.MODEL,
                                                    "input_tokens": 15, "output_tokens": 2}])
        self.assertEqual(metadata["non_ai_fields"], ["reason"])

    def test_decision_service_failure_does_not_fall_back_to_the_language_model(self):
        config = {"project_endpoint": ENDPOINT, "decision": DECISION, "roles": {"carbon": {
            "kind": "prompt", "name": "dbp-carbon", "version": "2", "model": "current-model",
            "model_version": "1"}}}
        state = {"state": {}, "calculator": {}}
        reader = Mock(side_effect=lambda _task, _role, section: state[section])
        response = self.response({}, status=503)
        with patch.object(foundry_runtime.decision_model.httpx, "post", return_value=response), \
                patch.object(foundry_runtime, "AIProjectClient") as prompt_client:
            with self.assertRaisesRegex(RuntimeError, "Decision-1.1 returned HTTP 503"):
                foundry_runtime.FoundryRunner(config, credential=self.credential()).run(
                    "carbon", "unit-task-014", {}, reader)
        self.assertFalse(prompt_client.called)

    def test_supplier_disagreement_defers_and_keeps_model_usage_separate(self):
        config = {"project_endpoint": ENDPOINT, "decision": DECISION, "roles": CONFIG["roles"]}
        hosted = Mock(headers={"x-agent-session-id": "unit-session", "x-request-id": "unit-request"})
        hosted.parse.return_value = SimpleNamespace(
            status="completed", output_text=json.dumps(
                {"action": "no_issue", "reason": "The claim matches the transport record.", "evidence_ids": ["E-1"]}),
            usage=SimpleNamespace(input_tokens=30, output_tokens=8))
        verifier = self.response({"answers": {"action": {"type": "choice", "choice": "defer",
                                                         "probabilities": {"defer": 0.93}}},
                                  "usage": {"input_tokens": 20, "output_tokens": 1}})
        with patch.object(foundry_runtime, "OpenAI") as client, \
                patch.object(foundry_runtime.decision_model.httpx, "post", return_value=verifier):
            client.return_value.__enter__.return_value.responses.with_raw_response.create.return_value = hosted
            reader = Mock(side_effect=lambda _task, _role, section: {"evidence": [{"id": "E-1"}],
                                                                      "reviews": []}[section])
            decision, metadata = foundry_runtime.FoundryRunner(
                config, credential=self.credential()).run("supplier", "unit-task-011", {}, reader)
        self.assertEqual(decision["action"], "defer")
        self.assertIn("Decision-1.1 did not confirm", decision["reason"])
        self.assertEqual(decision["evidence_ids"], ["E-1"])
        self.assertEqual((metadata["input_tokens"], metadata["output_tokens"]), (50, 9))
        self.assertEqual([item["model"] for item in metadata["model_usage"]], ["unit", decision_model.MODEL])

    def test_lifecycle_disagreement_defers_instead_of_applying_event(self):
        config = {"project_endpoint": ENDPOINT, "decision": DECISION, "roles": {"lifecycle": {
            "kind": "hosted", "name": "dbp-lifecycle", "version": "1", "model": "lifecycle-model",
            "model_version": "1",
            "endpoint": f"{ENDPOINT}/agents/dbp-lifecycle/endpoint/protocols/invocations"}}}
        verifier = self.response({"answers": {"action": {"type": "choice", "choice": "record_soh",
                                                         "probabilities": {"record_soh": 0.95}}},
                                  "usage": {"input_tokens": 12, "output_tokens": 1}})
        state = {"state": {"lifecycle_status": "active"},
                 "event": {"event_id": "event-0001", "event_type": "record_soh"}}
        with patch.object(foundry_runtime.decision_model.httpx, "post", return_value=verifier), \
                patch.object(foundry_runtime.httpx, "Client") as client:
            response = client.return_value.__enter__.return_value.post.return_value
            response.json.return_value = {
                "decision": {"action": "record_end_of_life", "reason": "The event closes the battery.",
                             "evidence_ids": ["event-0001"]},
                "usage": {"input_tokens": 40, "output_tokens": 6}}
            decision, metadata = foundry_runtime.FoundryRunner(
                config, credential=self.credential()).run(
                    "lifecycle", "unit-task-012", {}, Mock(side_effect=lambda _task, _role, section: state[section]),
                    attempt_id="a" * 32)
        self.assertEqual(decision["action"], "defer")
        self.assertEqual(decision["evidence_ids"], ["event-0001"])
        self.assertIn("no event was applied", decision["reason"])
        self.assertEqual((metadata["input_tokens"], metadata["output_tokens"]), (52, 7))

    def test_multi_model_cost_requires_usage_and_prices_for_each_model(self):
        prices = {"models": {"unit": {"input_per_million": 2, "output_per_million": 4},
                             decision_model.MODEL: {"input_per_million": 1, "output_per_million": 3}}}
        execution = {"model_usage": [{"model": "unit", "input_tokens": 100, "output_tokens": 50},
                                     {"model": decision_model.MODEL, "input_tokens": 20, "output_tokens": 10}]}
        self.assertAlmostEqual(exec_views.price_execution(prices, execution), 0.00045)
        self.assertIsNone(exec_views.price_execution({"models": {"unit": prices["models"]["unit"]}}, execution))

    def test_application_authored_decision_reason_is_provenanced_as_algorithmic(self):
        rows = provenance.records(
            {"task_id": "unit-task-013", "role": "carbon"},
            {"action": "calculate", "reason": "Required inputs are complete.", "evidence_ids": []},
            {"hosting": "decision", "model": decision_model.MODEL, "model_version": decision_model.VERSION,
             "non_ai_fields": ["reason"]},
            {"reason": ["AgentResults.result_json"]}, "2026-11-12T08:00:00Z")
        self.assertEqual((rows[0]["ai_generated"], rows[0]["digital_source_type"]),
                         (0, provenance.SCRIPTED_SOURCE))
