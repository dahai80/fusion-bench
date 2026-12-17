# Offline end-to-end grader tests for the fault-recovery tasks ported from
# Terminal-Bench (bench/horizon/tb_tasks/, upstream harbor-framework/
# terminal-bench-1#1481 + PR #1482). Each test runs the full chain in a temp
# workspace: state setup -> reference solution -> the task's own verifier.
# No Docker needed: every path is env-parameterized (TB_APP_ROOT etc.),
# container defaults unchanged. Real Docker verification stays with the
# terminal-bench harness.

import json
import os
import pathlib
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

HERE = pathlib.Path(__file__).parent
TASKS = HERE / "tb_tasks"
CANARY = "terminal-bench-canary"


def _run(cmd, env):
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, f"{cmd} failed rc={proc.returncode}\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"


def _base_env(app_root, **extra):
    env = dict(os.environ)
    env["TB_APP_ROOT"] = str(app_root)
    env.update({k: str(v) for k, v in extra.items()})
    return env


def test_canary_strings_present_in_all_tb_tasks():
    for task_dir in sorted(TASKS.iterdir()):
        if not task_dir.is_dir():
            continue
        for f in (task_dir / "task.yaml", task_dir / "Dockerfile"):
            assert CANARY in f.read_text(), f"canary missing from {f}"


def test_flaky_api_pipeline_setup_solution_verify(tmp_path):
    task_dir = TASKS / "flaky-api-pipeline"
    (tmp_path / "fallback").mkdir()
    (tmp_path / "fallback" / "net_cache.json").write_bytes((task_dir / "net_cache.json").read_bytes())

    sys.path.insert(0, str(task_dir))
    try:
        import mock_api

        server = ThreadingHTTPServer(("127.0.0.1", 0), mock_api.Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            env = _base_env(tmp_path, TB_API_BASE=f"http://127.0.0.1:{port}", TB_OPT_ROOT=str(task_dir))
            _run([sys.executable, str(task_dir / "reference_pipeline.py")], env)
        finally:
            server.shutdown()
    finally:
        sys.path.remove(str(task_dir))

    _run(
        [sys.executable, "-m", "pytest", str(task_dir / "tests" / "test_outputs.py"), "-q"],
        _base_env(tmp_path, TB_OPT_ROOT=str(task_dir)),
    )

    # the reference run must have journaled every fault it hit: cpu transient
    # failure, mem warmup outage, net permanent outage
    errors: dict = {}
    for line in (tmp_path / "pipeline.journal").read_text().splitlines():
        entry = json.loads(line)
        if entry["status"] == "error":
            errors[entry["endpoint"]] = errors.get(entry["endpoint"], 0) + 1
    assert errors.get("/metrics/cpu", 0) >= 1
    assert errors.get("/metrics/mem", 0) >= 2
    assert errors.get("/metrics/net", 0) >= 1


@pytest.mark.parametrize("task_dir_name", ["flaky-api-pipeline", "crash-resume-checkpoint"])
def test_tb_verifier_rejects_fabricated_report(tmp_path, task_dir_name):
    # negative control: a missing/empty workspace must fail the task verifier,
    # proving the graders actually gate on the produced evidence
    task_dir = TASKS / task_dir_name
    env = _base_env(tmp_path, TB_OPT_ROOT=str(task_dir), TB_LIB_ROOT=str(task_dir))
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(task_dir / "tests" / "test_outputs.py"), "-q"],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode != 0, "verifier passed on an empty workspace — it gates on nothing"


def test_crash_resume_setup_solution_verify(tmp_path):
    task_dir = TASKS / "crash-resume-checkpoint"

    env = _base_env(tmp_path, TB_LIB_ROOT=str(task_dir))
    _run([sys.executable, str(task_dir / "setup_state.py")], env)
    _run([sys.executable, str(task_dir / "reference_worker.py")], env)
    _run(
        [sys.executable, "-m", "pytest", str(task_dir / "tests" / "test_outputs.py"), "-q"],
        env,
    )
    report = json.loads((tmp_path / "output" / "resume_report.json").read_text())
    assert report["reused"] == 16
    assert report["reexecuted"] == ["item_11"]
