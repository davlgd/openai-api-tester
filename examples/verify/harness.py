"""An existing suite can run its own converter and pipe its output to the verifier."""

from pathlib import Path
import json
import subprocess
import sys

HERE = Path(__file__).resolve().parent
CLI = sys.argv[1] if len(sys.argv) > 1 else "openai-api-tester"
MATRIX = {
    "collision": (1, "fail"), "lost": (1, "fail"), "swapped": (1, "fail"),
    "cut": (3, "inconclusive"), "ambiguous": (3, "inconclusive"),
    "final": (1, "fail"), "fixed": (0, "pass"),
}


def run(args, data, expected, operation):
    answer = subprocess.run([CLI, *args, "--json"], cwd=HERE, input=data, capture_output=True, timeout=15)
    result = json.loads(answer.stdout)
    if (answer.returncode, result["outcome"]) != expected or result["operation"] != operation:
        raise SystemExit("Unexpected result from " + operation)
    if result["profile"] != "responses-sse/1" or result["ruleset"] != "responses/1":
        raise SystemExit("Unexpected profile or rule set")
    return result


if __name__ == "__main__":
    replay = run(["replay", "archive.json"], b"", (0, "pass"), "replay")
    if replay["schema"] != "oat.report/1" or replay["finding"]["rule"] != "index.collision":
        raise SystemExit("Missing archived collision")
    print("archive", replay["outcome"])
    for variant, expected in MATRIX.items():
        fresh = subprocess.check_output([sys.executable, "convert.py", variant], cwd=HERE, timeout=15)
        result = run(["verify", "-", "--expect", "expected.json"], fresh, expected, "verify")
        if result["schema"] != "oat.verification/1" or result["definition"] != "oat.expect/1":
            raise SystemExit("Unexpected verifier contract")
        required = {"structure", "mapping", "arguments", "completed-output"}
        if set(result["checks"]) != required:
            raise SystemExit("Missing or unexpected check")
        if expected[0] == 0 and any(row["outcome"] != "pass" for row in result["checks"].values()):
            raise SystemExit("Not every check passed")
        print(variant, result["outcome"])
