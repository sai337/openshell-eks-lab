"""How the runner talks to sandboxes. The real one shells out to the
`openshell` CLI; the fake one lets unit tests run without a cluster."""
from __future__ import annotations

import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Protocol


@dataclass(frozen=True)
class ExecResult:
    rc: int
    output: str
    seconds: float
    infra_error: bool = False  # the command never ran (sandbox not ready, gateway down)


# The OpenShell CLI reports its own failures as `Error:  × ...` (miette). Only those
# mean "the command did not run"; a workload's own errors (curl: (7) Failed to
# connect ...) are real results and must be scored.
def is_cli_failure(output: str) -> bool:
    return "Error:" in output and "\u00d7" in output


# Gateway/transport errors: the request may never have reached the gateway.
TRANSPORT_MARKERS = ("transport error", "http2 error", "service is currently unavailable",
                     "connection refused", "connection reset", "broken pipe", "deadline has elapsed")


def is_transport_failure(output: str) -> bool:
    low = output.lower()
    return is_cli_failure(output) and any(m in low for m in TRANSPORT_MARKERS)


def is_already_applied(output: str) -> bool:
    low = output.lower()
    return "already exists" in low or "already present" in low or "duplicate" in low


class Executor(Protocol):
    def create(self, name: str, policy_path: str) -> None: ...
    def exec(self, name: str, command: str) -> ExecResult: ...
    def policy_update(self, name: str, rule_name: str, binary: str, endpoint: str) -> None: ...
    def delete(self, name: str) -> None: ...


class OpenShellExecutor:
    """Drives a live OpenShell gateway through the CLI.

    The CLI must already be registered with a gateway (OPENSHELL_GATEWAY or the
    active gateway). The sandbox image comes from OSLAB_SANDBOX_IMAGE.
    """

    def __init__(self, cli: str | None = None, image: str | None = None, timeout: int = 300):
        self.cli = cli or os.environ.get("OPENSHELL_BIN", "openshell")
        self.image = image if image is not None else os.environ.get("OSLAB_SANDBOX_IMAGE", "")
        self.timeout = timeout
        self.sleep = time.sleep  # tests swap this out

    def _run(self, args: list[str], check: bool = True, timeout: int | None = None) -> ExecResult:
        t0 = time.monotonic()
        env = {**os.environ, "OPENSHELL_TELEMETRY_ENABLED": "false"}
        p = subprocess.run(
            [self.cli, *args], capture_output=True, text=True, timeout=timeout or self.timeout, env=env
        )
        res = ExecResult(p.returncode, (p.stdout + p.stderr)[-4000:], time.monotonic() - t0)
        if check and p.returncode != 0:
            raise RuntimeError(f"{shlex.join([self.cli, *args])} failed ({p.returncode}): {res.output}")
        return res

    def create(self, name: str, policy_path: str) -> None:
        args = ["sandbox", "create", "--name", name, "--policy", policy_path, "--no-auto-providers", "--no-tty"]
        if self.image:
            args += ["--from", self.image]
        driver_cfg = os.environ.get("OSLAB_DRIVER_CONFIG", "")
        if driver_cfg:  # path to a JSON file, e.g. e2e/eks-driver-config.json
            with open(driver_cfg) as fh:
                args += ["--driver-config-json", fh.read().strip()]
        # --detach keeps a long-running main process; `-- true` would exit and the
        # sandbox would go to phase Completed, where every exec fails.
        self._run([*args, "--detach", "--", "sleep", "infinity"], timeout=600)
        self.wait_ready(name)

    def wait_ready(self, name: str, timeout: float = 240) -> None:
        """Canary: the sandbox counts as ready only when a trivial exec succeeds."""
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            last = self.exec(name, "true")
            if last.rc == 0:
                return
            time.sleep(3)
        raise RuntimeError(f"sandbox {name} never became ready: {last.output if last else ''}")

    def exec(self, name: str, command: str, attempts: int = 5) -> ExecResult:
        r = None
        for attempt in range(attempts):
            try:
                r = self._run(
                    ["sandbox", "exec", "-n", name, "--no-login-shell", "--", "/bin/bash", "-c", command],
                    check=False,
                    timeout=90,
                )
            except subprocess.TimeoutExpired:
                return ExecResult(124, "timed out", 90.0)
            if not (r.rc != 0 and is_cli_failure(r.output)):
                return ExecResult(r.rc, r.output, r.seconds, False)
            # The CLI failed before the command ran (e.g. a gateway keep-alive timeout or a
            # dropped port-forward that e2e/up.sh restarts): safe to retry.
            self.sleep(2 * (attempt + 1))
        return ExecResult(r.rc, r.output, r.seconds, True)

    def policy_update(self, name: str, rule_name: str, binary: str, endpoint: str, attempts: int = 5) -> None:
        """Apply a live policy update, retrying only when the CLI never reached the gateway.

        A transport error (`http2 error`, `service is currently unavailable`) means the
        request may not have arrived, so a retry is safe. If an earlier attempt did land,
        the retry answers that the rule already exists: that counts as applied, and the
        case's own steps still prove the rule is live and read-only.
        """
        args = ["policy", "update", name, "--rule-name", rule_name, "--binary", binary,
                "--add-endpoint", endpoint, "--wait"]
        r = None
        for attempt in range(attempts):
            r = self._run(args, check=False, timeout=180)
            if r.rc == 0:
                return
            if attempt > 0 and is_already_applied(r.output):
                return
            if not is_transport_failure(r.output):
                break  # a real refusal (bad rule, unknown sandbox): report it, never retry
            self.sleep(2 * (attempt + 1))
        raise RuntimeError(f"{shlex.join([self.cli, *args])} failed ({r.rc}): {r.output}")

    def delete(self, name: str) -> None:
        self._run(["sandbox", "delete", name], check=False, timeout=180)


class FakeExecutor:
    """Scripted executor for tests. `behaviour(policy, command, state)` returns an rc."""

    def __init__(self, behaviour: Callable[[str, str, dict], int]):
        self.behaviour = behaviour
        self.sandboxes: dict[str, dict] = {}
        self.log: list[tuple] = []

    def create(self, name: str, policy_path: str) -> None:
        self.sandboxes[name] = {"policy": os.path.basename(policy_path).removesuffix(".yaml"), "rules": []}
        self.log.append(("create", name, policy_path))

    def exec(self, name: str, command: str) -> ExecResult:
        sb = self.sandboxes[name]
        self.log.append(("exec", name, command))
        rc = self.behaviour(sb["policy"], command, sb)
        if rc == -1:  # test hook: the command never ran
            return ExecResult(1, "Error:   \u00d7 sandbox 'x' is not ready (phase: Completed)", 0.01, True)
        return ExecResult(rc, "", 0.01)

    def policy_update(self, name: str, rule_name: str, binary: str, endpoint: str) -> None:
        self.sandboxes[name]["rules"].append((rule_name, binary, endpoint))
        self.log.append(("policy_update", name, rule_name))

    def delete(self, name: str) -> None:
        self.sandboxes.pop(name, None)
        self.log.append(("delete", name))
