from eliza.core.config import ElizaConfig
from eliza.doctor import (
    Check,
    check_audit,
    check_data_dir,
    check_node,
    check_python,
    format_report,
    run_checks,
)


def test_python_check_reflects_runtime():
    assert check_python().name == "python"


def test_data_dir_and_audit_checks(tmp_path):
    cfg = ElizaConfig(data_dir=tmp_path / "d")
    assert check_data_dir(cfg).ok
    assert check_audit(cfg).ok


def test_node_check_handles_missing(monkeypatch):
    monkeypatch.setattr("eliza.doctor.shutil.which", lambda _name: None)
    result = check_node()
    assert not result.ok
    assert "not found" in result.detail


def test_run_checks_reports_bad_config(monkeypatch):
    monkeypatch.setenv("ELIZA_HOST", "0.0.0.0")  # noqa: S104
    results = run_checks()
    assert len(results) == 1
    assert results[0].name == "config"
    assert not results[0].ok


def test_format_report_counts():
    text = format_report([Check("a", True, "x"), Check("b", False, "y")])
    assert "[PASS] a" in text
    assert "[FAIL] b" in text
    assert "1/2 checks passed" in text
