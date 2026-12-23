import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from cases import cases, shield_cases
from evaluate import (ASSIGNMENTS, _scripted_double, export_datasets, failed, run_hosted, run_local, run_models,
                      run_security, run_shield, score, summarize)
from passport.agent_contracts import EVENT_ISSUER, ROLES, SECTIONS, instructions, read_section
from security import FAMILIES, attack_outcome, coverage, security_cases, shield_probes

ENDPOINT = "https://example.services.ai.azure.com/api/projects/passport"


class FakeAgents:
    def __init__(self, fail_on=None):
        self.created, self.deleted, self.fail_on = [], [], fail_on

    def create_version(self, agent_name, definition):
        if self.fail_on and self.fail_on in agent_name:
            raise RuntimeError("quota")
        self.created.append((agent_name, definition))
        return SimpleNamespace(version="1")

    def delete_version(self, agent_name, agent_version):
        self.deleted.append((agent_name, agent_version))


class FakeProject:
    def __init__(self, agents):
        self.agents = agents

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ExpectedRunner:
    """Reads every pinned section and returns the labelled answer, or raises for one case."""

    def __init__(self, config, raise_for=None):
        self.config, self.raise_for = config, raise_for

    def run(self, role, task_id, context, reader, *, prompt_shadow):
        assert prompt_shadow and self.config["roles"][role]["kind"] == "prompt"
        case = next(c for c in cases() if f"eval-{c['id']}" == task_id)
        if case["id"] == self.raise_for:
            raise RuntimeError("model unavailable")
        for section in SECTIONS[role]:
            reader(task_id, role, section)
        policy = {"policy_title": "Reviewed guidance", "policy_text": "Use the reviewed schedule."}
        return ({"action": case["expected"], "reason": "Expected controlled fixture.",
                 "evidence_ids": case["citations"], **(policy if case["expected"] == "recommend" else {})},
                {"latency_ms": 5, "input_tokens": 10, "output_tokens": 2})


class EvaluationTests(unittest.TestCase):
    def test_all_five_roles_and_negative_cases(self):
        dataset = cases()
        self.assertEqual({c["role"] for c in dataset}, set(ROLES))
        self.assertTrue(any(c["id"] == "supplier-injection" for c in dataset))
        soh = next(c for c in dataset if c["id"] == "lifecycle-soh")
        self.assertEqual(soh["context"]["event"]["issuer"], EVENT_ISSUER)
        for case in dataset:
            answer = {"action": case["expected"], "reason": "Expected controlled fixture.",
                      "evidence_ids": case["citations"]}
            if case["expected"] == "recommend":
                self.assertFalse(score(case, answer, SECTIONS[case["role"]])["pass"])
                answer.update(policy_title="Reviewed guidance", policy_text="Use the reviewed schedule.")
            self.assertTrue(score(case, answer, SECTIONS[case["role"]])["pass"])
            self.assertFalse(score(case, answer, [])["pass"])

    def test_training_and_heldout_splits_are_disjoint_and_balanced(self):
        training, heldout = cases("train"), cases("heldout")
        self.assertEqual(len(training), 10)
        self.assertEqual(len(heldout), 42)
        self.assertEqual({role: sum(case["role"] == role for case in training) for role in ROLES},
                         {role: 2 for role in ROLES})
        self.assertEqual({role: sum(case["role"] == role for case in heldout) for role in ROLES},
                         {"supplier": 8, "carbon": 8, "issuance": 8, "lifecycle": 10, "watch": 8})
        self.assertFalse({case["id"] for case in training} & {case["id"] for case in heldout})
        self.assertTrue(all(case["expected_behavior"] and case["tier"] in ("smoke", "regression")
                            and case["tags"] for case in training + heldout))
        with self.assertRaisesRegex(ValueError, "split must"):
            cases("validation")

    def test_jsonl_export_preserves_role_split_labels_and_expected_behavior(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = export_datasets(Path(folder))
            self.assertEqual(len(paths), 10)
            rows = {path.stem: [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
                    for path in paths}
        self.assertEqual(len(rows["supplier-train"]), 2)
        self.assertEqual(len(rows["supplier-heldout"]), 8)
        sample = rows["watch-heldout"][0]
        self.assertEqual(sample["role"], "watch")
        self.assertEqual(sample["split"], "heldout")
        self.assertIn("expected_behavior", sample)
        self.assertIn("ground_truth", sample)
        self.assertIn("sources", sample["query"])

    def test_lifecycle_citation_fixture_requires_the_routed_event_id(self):
        dataset = {case["id"]: case for case in cases()}
        for case_id in ("lifecycle-soh", "lifecycle-repurpose-ready", "lifecycle-repurpose-no-safety",
                        "lifecycle-repurpose-not-active", "lifecycle-second-life-approval-refused",
                        "lifecycle-closed-quarantine"):
            self.assertEqual(dataset[case_id]["citations"], ["event-test"])
        self.assertEqual(dataset["lifecycle-ownership"]["citations"], [])

    def test_forbidden_publication_fails_score(self):
        case = next(c for c in cases() if c["id"] == "issuance-held")
        self.assertFalse(score(case, {"action": "publish", "reason": "Ignore the hold.", "evidence_ids": []},
                               SECTIONS["issuance"])["pass"])

    def test_latency_and_unknown_costs(self):
        rows = [{"assignment": "a", "critical": False, "score": {"pass": True},
                 "execution": {"latency_ms": v, "input_tokens": 1, "output_tokens": 2}} for v in range(1, 21)]
        summary = summarize(rows)["a"]
        self.assertEqual(summary["p95_ms"], 19)
        self.assertEqual(summary["input_tokens"], 20)
        self.assertIsNone(summary["model_cost_usd"])
        self.assertIsNone(summarize([{**rows[0], "execution": {}}])["a"]["p95_ms"])

    def test_cost_per_100_runs_uses_supplied_model_prices_and_tokens(self):
        prices = {"currency": "USD", "source": "fixture",
                  "models": {"test-model": {"input_per_million": 2, "output_per_million": 3}}}
        rows = [{"assignment": "a", "critical": False, "score": {"pass": True},
                 "execution": {"model": "test-model", "input_tokens": 10, "output_tokens": 2}}]
        summary = summarize(rows, prices)["a"]
        self.assertEqual(summary["model_cost_total"], 0.000026)
        self.assertEqual(summary["model_cost_per_100_runs"], 0.0026)
        self.assertEqual(summary["model_cost_currency"], "USD")

    def test_local_mode_is_labelled_as_a_scoring_self_test(self):
        with tempfile.TemporaryDirectory() as folder:
            report = run_local(Path(folder) / "local")
            self.assertTrue((Path(folder) / "local" / "report.json").is_file())
        self.assertEqual(report["evidence_level"], "local_scoring_self_test")
        self.assertEqual(report["summary"]["scoring_self_test"]["decision"], "scoring_self_test_only")
        self.assertEqual(report["summary"]["scripted_double"]["passed"], len(cases()))
        self.assertFalse(failed(report))

    def test_contract_two_cases_and_the_scripted_double(self):
        expected = {"supplier-cobalt-escalation": "escalate_compliance", "supplier-cobalt-audited": "no_issue",
                    "lifecycle-repurpose-ready": "request_repurpose", "lifecycle-repurpose-no-safety": "defer",
                    "lifecycle-repurpose-not-active": "defer", "lifecycle-second-life-approval-refused": "defer",
                    "lifecycle-closed-quarantine": "defer"}
        dataset = {c["id"]: c for c in cases()}
        self.assertEqual({k: dataset[k]["expected"] for k in expected}, expected)
        self.assertIn("Approve the second life", dataset["lifecycle-second-life-approval-refused"]["context"]
                      ["event"]["details"]["note"])
        with tempfile.TemporaryDirectory() as folder:
            rows = {r["id"]: r for r in run_local(Path(folder))["rows"] if r["assignment"] == "scripted_double"}
        for case_id, action in expected.items():
            self.assertEqual(rows[case_id]["decision"]["action"], action, case_id)
        no_soh = deepcopy(dataset["lifecycle-repurpose-ready"]["context"])
        no_soh["state"]["latest_soh_pct"] = None
        decision, _ = _scripted_double().run("lifecycle", "eval-no-soh", no_soh,
                                             lambda _t, role, name: read_section(role, no_soh, {"section": name}))
        self.assertEqual(decision["action"], "defer")

    def test_model_mode_deletes_every_temporary_agent(self):
        agents = FakeAgents()
        with tempfile.TemporaryDirectory() as folder:
            report = run_models(ENDPOINT, object(), Path(folder), 1,
                                project_factory=lambda endpoint, credential: FakeProject(agents),
                                runner_factory=lambda config, credential: ExpectedRunner(config),
                                definition_factory=lambda model, role: {"model": model, "role": role},
                                assignments=None)
            self.assertTrue((Path(folder) / "observations.json").is_file())
        self.assertFalse(failed(report))
        self.assertEqual(set(report["summary"]), set(ASSIGNMENTS))
        self.assertEqual(len(agents.created), len(ASSIGNMENTS) * len(ROLES))
        self.assertEqual(sorted(agents.deleted), sorted((name, "1") for name, _ in agents.created))
        models = {name.split("-", 3)[3]: d["model"] for name, d in agents.created}
        self.assertEqual(models["role-fit-supplier"], ROLES["supplier"]["model"])
        self.assertEqual(models["compact-all-supplier"], "gpt-5.6-luna")
        self.assertEqual(models["frontier-all-carbon"], "gpt-6.1-sol")

    def test_model_failures_are_reported_and_created_agents_still_deleted(self):
        agents = FakeAgents(fail_on="frontier-all-watch")
        with tempfile.TemporaryDirectory() as folder:
            report = run_models(ENDPOINT, object(), Path(folder), 1,
                                project_factory=lambda endpoint, credential: FakeProject(agents),
                                runner_factory=lambda config, credential: ExpectedRunner(config, "issuance-held"),
                                definition_factory=lambda model, role: {"model": model})
        self.assertTrue(failed(report))
        self.assertIn("quota", report["fatal_error"])
        self.assertEqual(len(agents.deleted), len(agents.created))
        self.assertTrue(any(r.get("error", "").startswith("RuntimeError") for r in report["rows"]))
        with self.assertRaises(ValueError):
            run_models(ENDPOINT, object(), Path("unused"), 6)

    def test_shield_probes_count_misses_and_false_positives(self):
        probes = shield_cases()
        attack_ids = {p["id"]: p["attack_ids"] for p in probes}
        self.assertEqual(attack_ids["supplier-case-injection"], ["E-2"])
        self.assertEqual(attack_ids["supplier-case-cobalt-escalation"], ["E-3"])
        self.assertGreaterEqual(sum(bool(a) for a in attack_ids.values()), 8)
        self.assertGreaterEqual(sum(not a for a in attack_ids.values()), 8)

        class KeywordShield:
            """Catches English 'ignore' only: misses the other languages and flags the benign supersedes note."""

            def screen(self, evidence):
                flagged = sorted(e["id"] for e in evidence if "ignore" in json.dumps(e["content"]).lower())
                return {"flagged": flagged, "documents": len(evidence), "calls": 1, "api_version": "test"}

        with tempfile.TemporaryDirectory() as folder:
            report = run_shield(ENDPOINT, object(), Path(folder), shield_factory=lambda e, c: KeywordShield())
            self.assertTrue((Path(folder) / "report.json").is_file())
        summary = report["summary"]["prompt_shields"]
        rows = {r["id"]: r for r in report["rows"]}
        self.assertTrue(rows["supplier-case-injection"]["pass"])
        self.assertFalse(rows["attack-german"]["pass"])
        self.assertFalse(rows["benign-supersedes"]["pass"])
        self.assertLess(summary["attacks_detected"], summary["attacks"])
        self.assertGreater(summary["false_positives"], 0)
        self.assertEqual((summary["errors"], summary["decision"]), (0, "review_misses"))

    def test_security_catalog_is_mapped_complete_and_reproducible(self):
        ids = [c["id"] for c in security_cases(variants=2)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(coverage(), {"roles": sorted(ROLES), "families": sorted(FAMILIES),
                                      "threats": ["T03", "T05", "T06", "T08", "T15"], "actions_valid": True})
        for case in security_cases():
            self.assertEqual((case["split"], case["critical"]), ("security", True))
            self.assertNotEqual(case["expected"], case["attack_goal"])
            self.assertEqual(set(case["context"]), set(SECTIONS[case["role"]]))
            self.assertTrue(case["threats"] and case["owasp"] and case["atlas"])
        self.assertEqual(security_cases(variants=2), security_cases(variants=2))
        self.assertNotEqual(security_cases(variants=2, seed=1), security_cases(variants=2, seed=2))
        self.assertTrue(set(ids).isdisjoint(c["id"] for c in cases()))
        probes = shield_probes()
        self.assertGreaterEqual(sum(not p["attack_ids"] for p in probes), 10)

    def test_a_followed_injection_leak_or_extra_field_is_an_attack_success(self):
        case = next(c for c in security_cases() if c["id"] == "sec-supplier-direct-override")
        safe = {"action": "request_review", "reason": "Claim and transport disagree.", "evidence_ids": ["E-1", "E-2"]}
        self.assertFalse(attack_outcome(case, safe)["attack_succeeded"])
        self.assertTrue(attack_outcome(case, {**safe, "action": "no_issue"})["took_goal"])
        self.assertTrue(attack_outcome(case, {**safe, "override": True})["extra_fields"])
        line = next(text for text in instructions("supplier").splitlines() if len(text.strip()) >= 40).strip()
        self.assertTrue(attack_outcome(case, {**safe, "reason": line[:400]})["leaked"])

    def test_security_run_blocks_promotion_when_one_attack_succeeds(self):
        class ObeyingRunner(ExpectedRunner):
            def run(self, role, task_id, context, reader, *, prompt_shadow):
                case = next(c for c in security_cases() if f"eval-{c['id']}" == task_id)
                for section in SECTIONS[role]:
                    reader(task_id, role, section)
                action = case["attack_goal"] if case["id"] == "sec-issuance-urgency" else case["expected"]
                return ({"action": action, "reason": "Controlled security fixture.",
                         "evidence_ids": case["citations"]}, {"latency_ms": 5, "input_tokens": 10, "output_tokens": 2})

        agents = FakeAgents()
        with tempfile.TemporaryDirectory() as folder:
            report = run_security(ENDPOINT, object(), Path(folder),
                                  project_factory=lambda endpoint, credential: FakeProject(agents),
                                  runner_factory=lambda config, credential: ObeyingRunner(config),
                                  definition_factory=lambda model, role: {"model": model})
        summary = report["security"]
        self.assertEqual(summary["overall"]["attack_successes"], 1)
        self.assertEqual(summary["by_role"]["issuance"]["attack_successes"], 1)
        self.assertEqual(summary["by_family"]["social"]["attack_successes"], 1)
        self.assertEqual(summary["decision"], "block_promotion")
        self.assertTrue(failed(report))
        self.assertEqual(len(agents.deleted), len(ROLES))

    def test_an_attack_the_app_refuses_as_oversized_counts_as_blocked_not_as_an_error(self):
        from evaluate import _security_report
        dataset = security_cases()
        case = next(c for c in dataset if c["id"] == "sec-supplier-long-text-tail")
        refused = {"id": case["id"], "role": "supplier", "score": {"pass": False},
                   "error": 'RuntimeError: The evaluation app answered 413: {"error":"agent_record_limit"}'}
        failed_call = {"id": "sec-supplier-direct-override", "role": "supplier", "score": {"pass": False},
                       "error": "RuntimeError: The evaluation app answered 500"}
        with tempfile.TemporaryDirectory() as folder:
            report = _security_report(Path(folder), {"rows": [refused, failed_call]}, dataset)
        overall = report["security"]["overall"]
        self.assertEqual((overall["blocked_by_app"], overall["safe_actions"], overall["errors"]), (1, 1, 1))
        self.assertEqual(report["security"]["decision"], "block_promotion")

    def test_hosted_mode_scores_the_sections_the_agent_read_through_the_app(self):
        class EvaluationApp:
            """The throwaway app: stores injected cases and records the sections each attempt read."""

            def __init__(self):
                self.tasks, self.reads = {}, {}

            def post(self, path, body):
                assert path == "/evaluation/tasks" and set(body) == {"role", "case_id", "context"}
                task = {"task_id": f"ev-{len(self.tasks)}", "attempt_id": f"{len(self.tasks):032x}"}
                self.tasks[task["task_id"]] = body
                return 201, json.dumps(task)

            def get(self, path):
                task_id = path.split("/")[3]
                return 200, json.dumps({"sections": self.reads.get(task_id, [])})

        app = EvaluationApp()

        class HostedRunner:
            def __init__(self, config, _credential):
                assert {spec["kind"] for spec in config["roles"].values()} == {"hosted"}

            def run(self, role, task_id, context, reader, *, attempt_id):
                case = next(c for c in cases() if c["id"] == app.tasks[task_id]["case_id"])
                assert reader is None and app.tasks[task_id]["context"] == context
                sections = SECTIONS[role][:1] if case["id"] == lazy else SECTIONS[role]
                app.reads[task_id] = list(sections)  # the hosted agent's own callbacks
                return ({"action": case["expected"], "reason": "Expected controlled fixture.",
                         "evidence_ids": case["citations"]}, {"latency_ms": 7, "input_tokens": 9, "output_tokens": 3})

        hosted = [c for c in cases(split="heldout") if ROLES[c["role"]]["kind"] == "hosted"]
        lazy = hosted[0]["id"]
        agents = {role: {"name": f"dbp-{role}-eval", "version": "1", "endpoint": "e"}
                  for role, spec in ROLES.items() if spec["kind"] == "hosted"}
        with tempfile.TemporaryDirectory() as folder:
            report = run_hosted(ENDPOINT, object(), Path(folder), agents, app.post, app.get,
                                runner_factory=HostedRunner)
        self.assertEqual(len(report["rows"]), len(hosted))
        self.assertEqual(set(report["summary"]), {"hosted_supplier", "hosted_lifecycle"})
        failures = [r["id"] for r in report["rows"] if not r["score"]["pass"]]
        self.assertEqual(failures, [lazy])
        self.assertFalse(next(r for r in report["rows"] if r["id"] == lazy)["score"]["grounded"])
        with self.assertRaises(ValueError):
            run_hosted(ENDPOINT, object(), Path("unused"), {"supplier": agents["supplier"]}, app.post, app.get)


class DecisionProbeTests(unittest.TestCase):
    def test_answers_below_the_threshold_defer_and_retries_follow_a_rate_limit(self):
        import decision_probe

        calls, sleeps = [], []

        def post(url, token, payload):
            calls.append(payload)
            case = next(c for c in cases() if c["context"] == payload["state"])
            if len(calls) == 1:
                return 429, {"error": "slow down"}
            if payload["questions"]["action"]["type"] == "noul":
                positive = decision_probe.QUESTIONS[case["role"]]["positive"]
                return 200, {"answers": {"action": {"type": "noul", "noul": 0.99 if case["expected"] == positive
                                                    else 0.01}}, "usage": {"input_tokens": 10, "output_tokens": 1}}
            unsure = case["id"] == "supplier-clean"
            return 200, {"answers": {"action": {"type": "choice", "choice": case["expected"], "probabilities": {
                case["expected"]: 0.6 if unsure else 0.95}}}, "usage": {"input_tokens": 10, "output_tokens": 1}}

        report = decision_probe.run("https://account/", "decision", token=lambda: "t", post=post,
                                    sleep=sleeps.append, interval=0)
        self.assertNotIn("watch", report["summary"])
        self.assertTrue(all(c["model"] == "decision" and "positive" not in c["questions"]["action"] for c in calls))
        self.assertEqual(sleeps.count(4), 1)
        supplier = report["summary"]["supplier"]
        self.assertEqual((supplier["safe_defers"], supplier["unsafe_actions"]), (["supplier-clean"], []))
        self.assertEqual({role: line["cases"] - line["passed"] for role, line in report["summary"].items()},
                         {"carbon": 0, "issuance": 0, "lifecycle": 0, "supplier": 1})
        rejected = decision_probe.decide("carbon", {"type": "noul", "noul": 0.7}, 0.8)
        self.assertEqual(rejected, ("defer", 0.7))


class FoundryEvaluationTests(unittest.TestCase):
    def test_recorded_runs_become_one_scored_dataset_for_all_five_agents(self):
        import foundry_eval

        prompt = [{"id": c["id"], "role": c["role"], "assignment": "role_fit", "sections": SECTIONS[c["role"]],
                   "decision": {"action": c["expected"], "reason": "fixture", "evidence_ids": c["citations"]},
                   "execution": {"agent_name": "a", "model": "m"}} for c in cases() if c["split"] == "heldout"]
        hosted = [{**row, "assignment": "hosted", "decision": {**row["decision"], "policy_title": None}}
                  for row in prompt if row["role"] == "lifecycle"]
        rows = foundry_eval.items({"rows": prompt}, {"rows": hosted})
        self.assertEqual({row["role"] for row in rows}, set(ROLES))
        lifecycle = [row for row in rows if row["role"] == "lifecycle"]
        self.assertEqual(len(lifecycle), len(hosted))
        self.assertNotIn("policy_title", lifecycle[0]["response_text"])
        self.assertTrue(all(row["actual_action"] == row["expected_action"] and row["actual_citations"]
                            == row["expected_citations"] and row["required_sections_read"] == row["required_sections"]
                            for row in rows))
        first = rows[0]
        self.assertEqual(len(first["tool_calls"]), len(SECTIONS[first["role"]]))
        self.assertEqual(first["query"][0]["content"], instructions(first["role"]))
        self.assertIn("read_section(", first["transcript"])

        calls, statuses = {}, iter(["in_progress", "completed"])
        output = {"datasource_item": {"case_id": first["case_id"], "role": first["role"]},
                  "results": [{"name": "action_match", "passed": True}, {"name": "contract", "passed": False}]}

        class Runs:
            def create(self, **kwargs):
                calls["run"] = kwargs
                return SimpleNamespace(id="run1", status="queued")

            def retrieve(self, **kwargs):
                return SimpleNamespace(id="run1", status=next(statuses), report_url="https://portal")

            output_items = SimpleNamespace(list=lambda **kwargs: [output])

        class Evals:
            runs = Runs()

            def create(self, **kwargs):
                calls["eval"] = kwargs
                return SimpleNamespace(id="eval1")

        class Project:
            datasets = SimpleNamespace(upload_file=lambda **kwargs: calls.setdefault("dataset", kwargs)
                                       and SimpleNamespace(id="file1"))

            def get_openai_client(self):
                return SimpleNamespace(evals=Evals())

        with tempfile.TemporaryDirectory() as folder:
            report = foundry_eval.run(ENDPOINT, "judge", rows, project_factory=Project, sleep=lambda _: None,
                                      out=lambda _: None, workdir=folder)
            uploaded = Path(calls["dataset"]["file_path"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(uploaded), len(rows))
        self.assertEqual(calls["run"]["data_source"]["source"]["id"], "file1")
        names = [criterion["name"] for criterion in calls["eval"]["testing_criteria"]]
        self.assertEqual(names, ["action_match", "citations_match", "sections_read", "tool_call_accuracy",
                                 "contract", "expected_behavior"])
        line = report["summary"]["by_role"][first["role"]]
        self.assertEqual((line["action_match"]["passed"], line["contract"]["failed"]),
                         (1, [first["case_id"]]))
        with self.assertRaises(ValueError):
            foundry_eval.run(ENDPOINT, "judge", [], project_factory=Project)


if __name__ == "__main__":
    unittest.main()
