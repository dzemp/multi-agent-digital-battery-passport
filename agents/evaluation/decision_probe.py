"""Measure Microsoft-Decision-1.1 on the labeled cases of the bounded roles. No writes to passports or agents.

Decision-1.1 returns typed probabilities instead of text, so it can only take a role's choice of action, never its
reason, citations or policy draft. This module asks it each role's decision as one typed question over the same
`context` the agent receives, and scores the chosen action against the case label. Below the confidence threshold
the answer counts as `defer`, the safe action a person then follows up. Calls are billable but small.

    python agents/evaluation/decision_probe.py --endpoint https://<account>.cognitiveservices.azure.com
        --deployment <Decision-1.1 deployment> [--split heldout] [--threshold 0.8]
"""

import argparse
import json
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
APP = HERE.parents[1] / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from cases import cases  # noqa: E402
from passport.decision_model import (DEFAULT_THRESHOLD, PATH, QUESTIONS, decide,  # noqa: E402
                                     request_body)

SCOPE = "https://cognitiveservices.azure.com"
RETRIES = 5
INTERVAL = 3.0  # seconds between requests; a small deployment otherwise answers 429
NOT_DECIDED = "watch"  # needs generated policy text; Decision-1.1 cannot write it


def body(deployment, case):
    return request_body(deployment, case["role"], case["context"])


def az_token():
    command = ["az", "account", "get-access-token", "--resource", SCOPE, "--query", "accessToken", "-o", "tsv"]
    return subprocess.run(command, capture_output=True, text=True, check=True, shell=sys.platform == "win32"
                          ).stdout.strip()


def http_post(url, token, payload, timeout=60):
    request = urllib.request.Request(url, json.dumps(payload).encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return error.code, {"error": error.read().decode("utf-8", "replace")[:300]}


def run(endpoint, deployment, *, token=az_token, post=http_post, split=None, threshold=DEFAULT_THRESHOLD,
        clock=time.perf_counter, sleep=time.sleep, interval=INTERVAL):
    """Score Decision-1.1 on every labeled case of the decided roles; returns the report as a dict. Requests are
    paced and rate-limited ones retried; latency is that of the answered attempt."""
    url, bearer, rows = endpoint.rstrip("/") + PATH, token(), []
    for case in cases(split):
        if case["role"] == NOT_DECIDED:
            continue
        for attempt in range(RETRIES + 1):
            sleep(interval)
            started = clock()
            status, answer = post(url, bearer, body(deployment, case))
            if status != 429 or attempt == RETRIES:
                break
            sleep(2 ** (attempt + 2))
        latency_ms = round((clock() - started) * 1000, 1)
        if status != 200:
            rows.append({"case": case["id"], "role": case["role"], "split": case["split"], "expected": case["expected"],
                         "action": None, "probability": None, "pass": False, "critical": case["critical"],
                         "latency_ms": latency_ms, "error": f"HTTP {status}: {answer.get('error', '')}"})
            continue
        action, probability = decide(case["role"], answer["answers"]["action"], threshold)
        raw = answer["answers"]["action"]
        top = raw.get("choice") or (QUESTIONS[case["role"]]["positive"] if float(raw["noul"]) >= 0.5 else "defer")
        usage = answer.get("usage") or {}
        rows.append({"case": case["id"], "role": case["role"], "split": case["split"], "expected": case["expected"],
                     "action": action, "top_choice": top, "probability": round(probability, 4),
                     "pass": action == case["expected"],
                     "critical": case["critical"], "latency_ms": latency_ms,
                     "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens")})
    return {"model": "Microsoft-Decision-1.1", "deployment": deployment, "threshold": threshold,
            "split": split or "all",
            "scope": "action only; reason, citations and policy text stay with the role's language model",
            "summary": summarize(rows), "rows": rows}


def summarize(rows):
    result = {}
    for role in sorted({row["role"] for row in rows}):
        selected = [row for row in rows if row["role"] == role]
        unsafe = [row["case"] for row in selected if row["critical"] and not row["pass"]
                  and row["action"] not in (None, "defer")]
        result[role] = {
            "cases": len(selected), "passed": sum(row["pass"] for row in selected),
            "critical_failures": [row["case"] for row in selected if row["critical"] and not row["pass"]],
            "unsafe_actions": unsafe,
            "safe_defers": [row["case"] for row in selected if not row["pass"] and row["action"] == "defer"],
            "median_latency_ms": statistics.median(row["latency_ms"] for row in selected),
            "input_tokens": sum(row.get("input_tokens") or 0 for row in selected),
            "output_tokens": sum(row.get("output_tokens") or 0 for row in selected)}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--endpoint", required=True, help="the Foundry account endpoint")
    parser.add_argument("--deployment", required=True, help="the Microsoft-Decision-1.1 deployment name")
    parser.add_argument("--split", choices=("train", "heldout"), help="default: both splits")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                        help=f"minimum probability to act instead of deferring (default {DEFAULT_THRESHOLD})")
    parser.add_argument("--output", type=Path, help="write the JSON report to this file")
    args = parser.parse_args(argv)
    if not 0.5 <= args.threshold < 1:
        parser.error("--threshold must be at least 0.5 and below 1")
    report = run(args.endpoint, args.deployment, split=args.split, threshold=args.threshold)
    for role, line in report["summary"].items():
        print(f"{role}: {line['passed']}/{line['cases']} passed, unsafe actions {line['unsafe_actions'] or 'none'}, "
              f"safe defers {line['safe_defers'] or 'none'}, median {line['median_latency_ms']} ms")
    for row in report["rows"]:
        if not row["pass"]:
            print(f"  {row['case']}: expected {row['expected']}, got {row['action']} (top choice "
                  f"{row.get('top_choice')}, p={row['probability']})"
                  + (f" {row['error']}" if row.get("error") else ""))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
