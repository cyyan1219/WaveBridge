"""QA: simulation log parsing & verdict rules (src/wavebridge/logparse.py)."""
from __future__ import annotations

import pytest

from wavebridge import logparse
from wavebridge.logparse import analyze_log, is_uvm_log, summarize_uvm, verdict

RESULT_PASS_PLAIN = "TEST PASSED: 0 errors\nPASS\n"


# ---------------------------------------------------------------------------
# plain (non-UVM) logs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text,exit_code,expected",
    [
        (RESULT_PASS_PLAIN, 0, "passed"),
        (RESULT_PASS_PLAIN, 1, "failed"),
        ("", 0, "passed"),                                   # empty log, exit 0 -> passed by exit code
        ("", 1, "failed"),
        ("PASS: hello\n0 errors\n", 0, "passed"),
        ("FAIL: mismatch at t=10\n", 0, "failed"),
        ("FAILED\n", 0, "failed"),
        ("TEST FAILED\n", 0, "failed"),
        ("TEST PASSED: 0 errors\n", 0, "passed"),            # "0 errors" must not trip the FAIL heuristic
        ("PASS\n", 0, "passed"),
        ("TEST PASSED\n", 0, "passed"),
    ],
)
def test_plain_verdict(text, exit_code, expected):
    st, summary = verdict(exit_code, text, "iverilog")
    assert st == expected, (text, st, summary)
    assert isinstance(summary, str) and summary


def test_timeout_overrides_everything():
    st, summary = verdict(0, RESULT_PASS_PLAIN, "iverilog", timed_out=True)
    assert st == "timeout" and "TIMEOUT" in summary
    st, summary = verdict(124, "UVM_ERROR : 0\nUVM_FATAL : 0\n", "verilator-uvm", timed_out=True)
    assert st == "timeout"


def test_plain_log_with_real_error_text_but_exit0_and_no_fail_line_is_passed():
    # documented: plain (non-UVM) verdict is driven by exit code + explicit FAIL line
    st, _ = verdict(0, "Error: something odd happened\nbut we recovered\n", "iverilog")
    assert st == "passed"


# ---------------------------------------------------------------------------
# UVM: healthy logs
# ---------------------------------------------------------------------------

UVM_PASS = (
    "UVM_INFO @ 0: uvm_test_top.env [ENV] build phase\n"
    "UVM_INFO @ 15: uvm_test_top.drv [DRV] driving item 0\n"
    "UVM_WARNING @ 20: uvm_test_top [TEST] something odd\n"
    "UVM_INFO :    2\n"
    "UVM_WARNING :    1\n"
    "UVM_ERROR :    0\n"
    "UVM_FATAL :    0\n"
)


def test_uvm_healthy_summary_exact():
    u = summarize_uvm(UVM_PASS)
    assert u["is_uvm"] is True and u["summary_seen"] is True and u["consistent"] is True
    assert (u["infos"], u["warnings"], u["errors"], u["fatals"]) == (2, 1, 0, 0)
    assert u["tests"] == ["uvm_test_top"]
    assert u["message_counts"] == {"INFO": 2, "WARNING": 1, "ERROR": 0, "FATAL": 0}
    assert verdict(0, UVM_PASS, "verilator-uvm")[0] == "passed"
    a = analyze_log(UVM_PASS)
    assert a["error_lines"] == []
    assert a["warning_lines"] == 1 and a["line_count"] == 7


def test_uvm_error_and_fatal_fail_even_with_exit0():
    text = "UVM_ERROR @ 30: uvm_test_top.sb [SB] mismatch exp=1 got=2\nUVM_FATAL @ 40: uvm_test_top [TEST] giving up\nUVM_INFO : 0\nUVM_ERROR : 1\nUVM_FATAL : 1\n"
    u = summarize_uvm(text)
    assert (u["errors"], u["fatals"], u["consistent"]) == (1, 1, True)
    st, summary = verdict(0, text, "verilator-uvm")
    assert st == "failed" and "UVM_ERROR 1" in summary and "UVM_FATAL 1" in summary
    a = analyze_log(text)
    assert [e["text"][:30] for e in a["error_lines"]] == ["UVM_ERROR @ 30: uvm_test_top.s", "UVM_FATAL @ 40: uvm_test_top ["]


def test_uvm_summary_missing_derives_from_messages():
    text = "UVM_INFO @ 0: uvm_test_top [TEST] hello\nUVM_WARNING @ 1: uvm_test_top [W] eh\nUVM_ERROR @ 5: uvm_test_top [TEST] boom\n"
    u = summarize_uvm(text)
    assert u["summary_seen"] is False and u["is_uvm"] is True
    assert u["errors"] == 1 and u["warnings"] == 1 and u["infos"] == 1
    st, summary = verdict(0, text, "verilator-uvm")
    assert st == "failed" and "UVM_ERROR 1" in summary


def test_uvm_no_summary_no_error_messages_passes():
    text = "UVM_INFO @ 0: uvm_test_top [TEST] hello\nUVM_WARNING @ 1: uvm_test_top [W] eh\n"
    st, summary = verdict(0, text, "verilator-uvm")
    assert st == "passed" and "no summary" in summary


# ---------------------------------------------------------------------------
# UVM: inconsistencies (QA-05 fixed behaviour)
# ---------------------------------------------------------------------------

def test_summary_zero_but_real_error_messages_fail():
    text = (
        "UVM_ERROR @ 5: uvm_test_top [SB] mismatch\n"
        "UVM_ERROR @ 6: uvm_test_top [SB] mismatch2\n"
        "UVM_INFO : 1\nUVM_ERROR : 0\nUVM_FATAL : 0\n"
    )
    u = summarize_uvm(text)
    assert u["summary_seen"] is True
    assert u["errors"] == 2, u                     # max(summary 0, messages 2)
    assert u["message_counts"]["ERROR"] == 2
    assert u["consistent"] is False
    st, summary = verdict(0, text, "verilator-uvm")
    assert st == "failed" and "UVM_ERROR 2" in summary
    a = analyze_log(text)
    assert len(a["error_lines"]) == 2


def test_summary_fatal_zero_but_fatal_message_fails():
    text = "UVM_FATAL @ 9: uvm_test_top [F] dead\nUVM_ERROR : 0\nUVM_FATAL : 0\n"
    u = summarize_uvm(text)
    assert u["fatals"] == 1 and u["consistent"] is False
    assert verdict(0, text, "verilator-uvm")[0] == "failed"


def test_malformed_summary_error_counter_is_not_a_pass():
    text = "UVM_INFO @ 0: uvm_test_top [TEST] hi\nUVM_ERROR : abc\n"
    u = summarize_uvm(text)
    assert u["is_uvm"] is True
    assert u["summary_seen"] is False
    assert u["consistent"] is False
    # QA-20: `UVM_ERROR : abc` is a malformed counter line, not an individual message
    assert u["message_counts"]["ERROR"] == 0
    assert u["errors"] == 0
    # current (lead-decided) behaviour: flagged inconsistent but verdict stays passed because no
    # real UVM_ERROR message was seen.  Documented residual risk; must stay flagged.
    st, summary = verdict(0, text, "verilator-uvm")
    assert st == "passed" and u["consistent"] is False
    a = analyze_log(text)
    assert any("UVM_ERROR : abc" in e["text"] for e in a["error_lines"])


def test_summary_smaller_than_message_count_uses_larger():
    text = "UVM_WARNING @ 1: uvm_test_top [W] a\nUVM_WARNING @ 2: uvm_test_top [W] b\nUVM_INFO : 0\nUVM_WARNING : 1\nUVM_ERROR : 0\nUVM_FATAL : 0\n"
    u = summarize_uvm(text)
    assert u["warnings"] == 2 and u["consistent"] is True  # consistent only covers ERROR/FATAL
    assert verdict(0, text, "verilator-uvm")[0] == "passed"  # warnings alone do not fail


def test_summary_only_trailing_comments_do_not_count_as_messages():
    # QA-20: a healthy report summary annotated with `// ...` must not be turned into error messages
    text = (
        "UVM_INFO @ 0: uvm_test_top [TEST] hi\n"
        "UVM_INFO :    1\n"
        "UVM_WARNING : 0  // no warnings\n"
        "UVM_ERROR :    0  // none\n"
        "UVM_FATAL :    0  // none\n"
    )
    u = summarize_uvm(text)
    assert u["message_counts"] == {"INFO": 1, "WARNING": 0, "ERROR": 0, "FATAL": 0}, u
    assert u["errors"] == 0 and u["fatals"] == 0
    st, summary = verdict(0, text, "verilator-uvm")
    assert st == "passed", summary


def test_fake_and_zero_count_mentions_are_not_errors():
    text = (
        "Error count: 0\n"
        "0 errors\n"
        "TEST PASSED: 0 errors\n"
        "All good, 0 warnings, 0 fatals\n"
        "PASS\n"
    )
    u = summarize_uvm(text)
    assert u["is_uvm"] is False
    a = analyze_log(text)
    assert a["error_lines"] == []
    assert a["warning_lines"] == 0
    assert verdict(0, text, "iverilog")[0] == "passed"


def test_zero_count_lines_do_not_hide_real_errors():
    text = (
        "Error count: 0\n"
        "UVM_INFO @ 0: uvm_test_top [TEST] hi\n"
        "UVM_ERROR : 0  // none\n"
        "UVM_ERROR @ 5: uvm_test_top [SB] real mismatch\n"
    )
    a = analyze_log(text)
    assert [e["text"] for e in a["error_lines"]] == ["UVM_ERROR @ 5: uvm_test_top [SB] real mismatch"]
    u = summarize_uvm(text)
    assert u["errors"] >= 1
    assert u["message_counts"]["ERROR"] == 1
    assert verdict(0, text, "uvm")[0] == "failed"


def test_zero_count_lines_are_not_uvm_errors_but_real_message_is():
    text = (
        "Error count: 0\n"
        "TEST PASSED: 0 errors\n"
        "UVM_INFO @ 0: uvm_test_top [TEST] hi\n"
        "UVM_ERROR : 0  // none\n"
        "UVM_FATAL : 0\n"
        "PASS\n"
    )
    u = summarize_uvm(text)
    assert (u["errors"], u["fatals"]) == (0, 0), u
    assert u["is_uvm"] is True
    assert verdict(0, text, "verilator-uvm")[0] == "passed"


# ---------------------------------------------------------------------------
# log line classification
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "line,is_err,is_warn",
    [
        ("Error: boom", True, False),
        ("%Error: bad.sv:3: syntax error", True, False),
        ("FATAL: cannot open file", True, False),
        ("FAILED at t=10", True, False),
        ("assertion failed: q == 8", True, False),
        ("Timed out waiting for clk", True, False),
        ("Traceback (most recent call last):", True, False),
        ("No such file or directory: foo.v", True, False),
        ("UVM_ERROR @ 5: uvm_test_top [X] bad", True, False),
        ("UVM_FATAL @ 6: uvm_test_top [X] dead", True, False),
        ("Error count: 0", False, False),
        ("0 errors", False, False),
        ("TEST PASSED: 0 errors", False, False),
        ("UVM_ERROR : 0  // none", False, False),
        ("UVM_FATAL : 0", False, False),
        ("UVM_WARNING : 0  // none", False, False),
        ("Warning: width mismatch", False, True),
        ("%Warning-WIDTH: foo", False, True),
        ("UVM_WARNING @ 7: uvm_test_top [W] hmm", False, True),
        ("PASS", False, False),
        ("UVM_INFO @ 0: uvm_test_top [TEST] hi", False, False),
        ("", False, False),
    ],
)
def test_is_error_and_warning_line_classification(line, is_err, is_warn):
    assert logparse.is_error_line(line) is is_err, line
    assert logparse.is_warning_line(line) is is_warn, line


def test_analyze_log_empty_and_unicode_and_long_line():
    a = analyze_log("")
    assert a["line_count"] == 0 and a["error_lines"] == []
    assert a["uvm"]["is_uvm"] is False
    long = "x" * 20000 + " Error: at the end"
    a = analyze_log("标题\n" + long + "\r\nPASS\r\n")
    assert a["line_count"] == 3
    assert len(a["error_lines"]) == 1 and len(a["error_lines"][0]["text"]) == 500   # truncated to 500 chars
    a = analyze_log("Error: 中文错误\nPASS\n")
    assert a["error_lines"][0]["text"] == "Error: 中文错误"


def test_is_uvm_log_detection():
    assert is_uvm_log(UVM_PASS) is True
    assert is_uvm_log("no uvm here\n") is False
    assert is_uvm_log("uvm_test_top is running\n") is True
    assert is_uvm_log(RESULT_PASS_PLAIN) is False
    assert summarize_uvm(RESULT_PASS_PLAIN)["is_uvm"] is False


def test_nonexistent_and_partial_summary():
    # only some counters present: missing ones stay 0; still a summary
    text = "UVM_INFO @ 0: uvm_test_top [TEST] hi\nUVM_ERROR : 0\n"
    u = summarize_uvm(text)
    assert u["summary_seen"] is True and u["errors"] == 0 and u["fatals"] == 0
    # extra spaces / tabs around counters are accepted
    text = "UVM_INFO @ 0: uvm_test_top [TEST] hi\nUVM_ERROR\t:\t0\nUVM_FATAL :   0  \n"
    u = summarize_uvm(text)
    assert u["summary_seen"] is True and u["errors"] == 0
    # counters mentioned in prose are not treated as summary
    u = summarize_uvm("The UVM_ERROR count was 0 and UVM_FATAL count was 0\n")
    assert u["summary_seen"] is False
