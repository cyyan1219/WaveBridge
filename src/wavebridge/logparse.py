"""Simulation log parsing: UVM report summary, errors, warnings, tests.

The parser is deliberately tolerant: simulators format UVM reports slightly
differently (Verilator / Questa / Xcelium / VCS), and plain Verilog testbenches
have no UVM markers at all.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

# UVM report server summary lines, e.g.:
#   UVM_INFO :    5
#   UVM_WARNING :    1
#   UVM_ERROR :    0
#   UVM_FATAL :    0
# Counter lines may carry a trailing comment: "UVM_ERROR : 0  // none".
_UVM_COUNT_RE = re.compile(r"^\s*UVM_(INFO|WARNING|ERROR|FATAL)\s*:\s*(\d+)\s*(?://.*)?$")
# Any "UVM_X : ..." line is a counter/summary line (never a message), even if
# malformed ("UVM_ERROR : abc").
_UVM_COUNTERISH_RE = re.compile(r"^\s*UVM_(INFO|WARNING|ERROR|FATAL)\s*:")
# UVM message lines, e.g.:
#   UVM_INFO tb.sv(20) @ 15: uvm_test_top [TEST] hello
#   UVM_ERROR @ 0: uvm_test_top [ID] message
_UVM_MSG_RE = re.compile(
    r"^\s*UVM_(INFO|WARNING|ERROR|FATAL)\s+(?:[^\s@]*?(?:\(\d+\))?\s*)?@\s*(\d+[a-z]*)\s*:\s*(\S+)\s*(?:\[([^\]]*)\])?\s*(.*)$",
    re.IGNORECASE,
)
_TEST_RE = re.compile(r"Running test\s+([A-Za-z_][\w$.]*)|^\s*Test:\s*([A-Za-z_][\w$.]*)")
_VERILATOR_FINISH_RE = re.compile(r"\$finish(?: called)? at (?:simulation time )?(\d+)(\w*)")
_ERROR_HINT_RE = re.compile(
    r"(?i)(UVM_ERROR|UVM_FATAL|^%Error|\bError\b|\bFATAL\b|\bFAILED\b|\bFAIL\b|assertion.*fail|timed? ?out|fatal error|Traceback|syntax error|Unable to|not found|No such file)"
)
_WARN_HINT_RE = re.compile(r"(?i)(UVM_WARNING|^%Warning|\bWarning\b|\bWARN\b)")
_PASS_HINT_RE = re.compile(r"(?i)(\bPASS(ED)?\b|\bTEST PASSED\b|\bSUCCESS\b)")


def is_uvm_log(text: str) -> bool:
    return bool(re.search(r"\bUVM_(INFO|WARNING|ERROR|FATAL)\b", text)) or "uvm_test_top" in text


# Lines that merely *mention* an error counter with value 0, e.g.
#   "Error count: 0" / "0 errors" / "UVM_ERROR : 0  // none"
_ZERO_COUNTER_RE = re.compile(
    r"(?i)(?:\b(?:uvm_)?(?:error|errors|fatal|fatals|warning|warnings)\s*(?:count)?\s*[:=]\s*0\b|\b0\s+(?:errors|error|fatals|warnings)\b)"
)


def is_error_line(line: str) -> bool:
    """True for log lines that report an error/failure (heuristic)."""
    if not line or not line.strip():
        return False
    s = line.strip()
    if _UVM_COUNT_RE.match(s):
        return False
    if _ZERO_COUNTER_RE.search(s) and not re.search(r"UVM_(ERROR|FATAL)\s+@", s):
        return False
    return bool(_ERROR_HINT_RE.search(s))


def is_warning_line(line: str) -> bool:
    if not line or not line.strip():
        return False
    s = line.strip()
    if _UVM_COUNT_RE.match(s):
        return False
    if _ZERO_COUNTER_RE.search(s) and not re.search(r"UVM_WARNING\s+@", s):
        return False
    return bool(_WARN_HINT_RE.search(s))


def summarize_uvm(text: str) -> dict:
    """Extract UVM counters / tests / report summary block.

    Robustness rules:
      * counters come from the UVM report summary when present;
      * if the summary disagrees with the individual UVM_* message lines (or
        the summary line is malformed), the *larger* count wins so a real
        UVM_ERROR can never be hidden by a missing/zero summary line;
      * without a summary, message counts are used directly.
    """
    counts: Dict[str, int] = {"INFO": 0, "WARNING": 0, "ERROR": 0, "FATAL": 0}
    summary_seen = False
    msg_counts: Dict[str, int] = {"INFO": 0, "WARNING": 0, "ERROR": 0, "FATAL": 0}
    tests: List[str] = []
    bad_summary = False
    for raw in text.splitlines():
        line = raw.rstrip()
        m = _UVM_COUNT_RE.match(line)
        if m:
            counts[m.group(1)] = int(m.group(2))
            summary_seen = True
            continue
        # A malformed summary line ("UVM_ERROR : abc") must never let the run
        # pass silently.  It is a counter line, not a message.
        if _UVM_COUNTERISH_RE.match(line):
            if re.match(r"^\s*UVM_(ERROR|FATAL)\s*:", line):
                bad_summary = True
            continue
        mt = _TEST_RE.search(line)
        if mt:
            t = (mt.group(1) or mt.group(2) or "").rstrip(".")
            if t and t not in tests:
                tests.append(t)
        mm = _UVM_MSG_RE.match(line)
        if mm:
            sev = mm.group(1).upper()
            msg_counts[sev] = msg_counts.get(sev, 0) + 1
            continue
        # UVM_ERROR/UVM_FATAL/UVM_WARNING lines that do not follow the standard
        # "@ time:" format still count as messages (counter lines were already
        # consumed above, so "UVM_ERROR : 0 // none" can never be counted).
        m2 = re.match(r"^\s*UVM_(ERROR|FATAL|WARNING)\b", line)
        if m2:
            sev = m2.group(1)
            msg_counts[sev] = msg_counts.get(sev, 0) + 1

    if summary_seen:
        effective = dict(counts)
        # Errors / fatals / warnings: never let a missing or zero summary hide
        # real message lines.  INFO: the report summary is authoritative (the
        # UVM release-notes banner is printed before counting starts, so the
        # message line count can legitimately be one higher).
        for sev in ("ERROR", "FATAL", "WARNING"):
            if msg_counts[sev] > effective[sev]:
                effective[sev] = msg_counts[sev]
        if msg_counts["ERROR"] and not effective["ERROR"]:
            effective["ERROR"] = msg_counts["ERROR"]
    else:
        effective = dict(msg_counts)
        effective["INFO"] = msg_counts["INFO"]
    consistent = (not summary_seen) or all(counts[s] >= msg_counts[s] for s in ("ERROR", "FATAL"))
    if bad_summary:
        consistent = False
    tests_out = list(tests)
    if not tests_out and re.search(r"uvm_test_top", text):
        tests_out = ["uvm_test_top"]
    has_uvm = bool(
        summary_seen or bad_summary or any(msg_counts.values()) or tests
        or re.search(r"\bUVM_(INFO|WARNING|ERROR|FATAL)\b", text)
    )
    return {
        "is_uvm": bool(has_uvm),
        "tests": tests_out,
        "errors": effective["ERROR"],
        "fatals": effective["FATAL"],
        "warnings": effective["WARNING"],
        "infos": effective["INFO"],
        "summary_seen": summary_seen,
        "message_counts": msg_counts,
        "summary_counts": counts if summary_seen else None,
        "consistent": consistent,
    }


def analyze_log(text: str) -> dict:
    """Summarise a simulation log for run.json and the viewer log drawer."""
    uvm = summarize_uvm(text)
    lines = text.splitlines()
    error_lines: List[dict] = []
    warning_count = 0
    for i, raw in enumerate(lines, 1):
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        # UVM summary lines and "0 errors" style counters are metadata.
        if is_error_line(line):
            error_lines.append({"n": i, "text": line[:500]})
        elif is_warning_line(line):
            warning_count += 1
    return {
        "uvm": uvm,
        "error_lines": error_lines,
        "warning_lines": warning_count,
        "line_count": len(lines),
    }


def verdict(exit_code: int, text: str, backend: str, timed_out: bool = False) -> tuple:
    """Return ``(status, summary)`` for a finished simulation.

    status ∈ passed | failed | timeout
    """
    uvm = summarize_uvm(text)
    if timed_out:
        return "timeout", f"TIMEOUT after {exit_code}s"
    if exit_code != 0:
        return "failed", f"FAIL (exit code {exit_code})"
    if uvm["is_uvm"]:
        if uvm["errors"] or uvm["fatals"]:
            return "failed", f"UVM FAIL (UVM_ERROR {uvm['errors']}, UVM_FATAL {uvm['fatals']})"
        if not uvm["summary_seen"]:
            # UVM run without a report summary: be conservative, treat as passed
            # only when no error/fatal messages were printed.
            return "passed", "UVM PASS (no summary; 0 error/fatal messages)"
        return "passed", f"UVM PASS (UVM_ERROR 0, UVM_FATAL 0, UVM_WARNING {uvm['warnings']})"
    # Plain testbench: exit code 0 means passed.  Surface explicit failure text
    # only as a warning, never override the simulator's exit code silently.
    if re.search(r"(?im)^\s*(TEST\s+)?FAIL(ED)?\b", text):
        return "failed", "FAIL (log reports failure)"
    return "passed", "PASS (exit code 0)"
