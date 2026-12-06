"""OpenShellExecutor retries only when the CLI never reached the gateway (POL-01 nightly flake)."""
import subprocess

import pytest

from oslab.executors import OpenShellExecutor, is_transport_failure

HTTP2 = "Error:   × code: 'The service is currently unavailable', message: \"http2 error\"\n  ├─▶ transport error"
REFUSED = "Error:   × invalid endpoint 'pypi.org:443:bogus'"
EXISTS = "Error:   × rule 'pypi_live' already exists"


def scripted(monkeypatch, outputs):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        rc, out = outputs[min(len(calls) - 1, len(outputs) - 1)]
        return subprocess.CompletedProcess(cmd, rc, out, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ex = OpenShellExecutor(cli="openshell", image="")
    ex.sleep = lambda s: None
    return ex, calls


def test_policy_update_retries_transport_error(monkeypatch):
    ex, calls = scripted(monkeypatch, [(1, HTTP2), (0, "ok")])
    ex.policy_update("sb", "pypi_live", "/usr/bin/curl", "pypi.org:443:read-only:rest:enforce")
    assert len(calls) == 2


def test_policy_update_already_applied_after_retry_counts(monkeypatch):
    ex, calls = scripted(monkeypatch, [(1, HTTP2), (1, EXISTS)])
    ex.policy_update("sb", "r", "/b", "h:443")
    assert len(calls) == 2


def test_policy_update_real_refusal_is_not_retried(monkeypatch):
    ex, calls = scripted(monkeypatch, [(1, REFUSED)])
    with pytest.raises(RuntimeError, match="invalid endpoint"):
        ex.policy_update("sb", "r", "/b", "h:443")
    assert len(calls) == 1


def test_policy_update_gives_up_after_attempts(monkeypatch):
    ex, calls = scripted(monkeypatch, [(1, HTTP2)])
    with pytest.raises(RuntimeError, match="http2"):
        ex.policy_update("sb", "r", "/b", "h:443", attempts=3)
    assert len(calls) == 3


def test_exec_retries_transport_then_runs(monkeypatch):
    ex, calls = scripted(monkeypatch, [(1, HTTP2), (7, "curl: (7) Failed to connect")])
    r = ex.exec("sb", "curl https://example.com")
    assert (r.rc, r.infra_error, len(calls)) == (7, False, 2)


def test_workload_errors_are_not_transport():
    assert not is_transport_failure("curl: (7) Failed to connect: connection refused")
