"""Data-only reports from a separately observed consumer."""

import hashlib
import re

from .recording import InputError, Unsupported

SCHEMA = "oat.client/1"
METHODS = {"raw-events": {"events"}, "final-object": {"items", "calls"}, "unknown": set()}


def link(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read_observation(data: dict | None, raw: bytes):
    if data is None:
        return None
    if data.get("schema") != SCHEMA:
        raise Unsupported("Unsupported client observation version.")
    if data.keys() != {"schema", "method", "version", "input_sha256", "outcome", "observed"}:
        raise InputError("Expected the six client observation fields.")
    method = data["method"]
    if not isinstance(method, str) or method not in METHODS:
        raise Unsupported("Unsupported client method.")
    version = data["version"]
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}", version):
        raise InputError("Expected a numeric client version.")
    digest = data["input_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise InputError("Expected a lowercase input digest.")
    if data["outcome"] not in ("accepted", "rejected", "partial", "unknown"):
        raise InputError("Unknown observation outcome.")
    observed = data["observed"]
    if (not isinstance(observed, dict) or observed.keys() - METHODS[method]
            or any(type(n) is not int or not 0 <= n <= 1_000_000 for n in observed.values())):
        raise InputError("Invalid observed counts for the selected method.")
    return {"method": method, "version": version, "outcome": data["outcome"],
            "observed": observed, "linked": link(raw) == digest}


def compare_clients(left, right, same_input, complete):
    report = {"left": left, "right": right, "compared": [], "unobserved": [], "changed": []}
    if left is None and right is None:
        return {**report, "status": "unobserved"}
    if left is None or right is None:
        return {**report, "status": "missing_record"}
    if not left["linked"] or not right["linked"] or not same_input:
        return {**report, "status": "different_or_unlinked_input"}
    if not complete:
        return {**report, "status": "unknown_boundaries"}
    method = left["method"]
    if method == "unknown" or method != right["method"]:
        return {**report, "status": "incomparable_methods"}
    for key in ["outcome", *sorted(METHODS[method])]:
        if key == "outcome":
            a, b = left["outcome"], right["outcome"]
        else:
            a, b = left["observed"].get(key), right["observed"].get(key)
        if a in (None, "unknown") or b in (None, "unknown"):
            report["unobserved"].append(key)
        else:
            report["compared"].append(key)
            if a != b:
                report["changed"].append(key)
    status = "different" if report["changed"] else "partial" if report["unobserved"] else "equal"
    return {**report, "status": status}
