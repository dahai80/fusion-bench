# tb_tasks/ holds Terminal-Bench-format task artifacts (task.yaml, Dockerfile,
# verifiers with in-container sys.path wiring). They are exercised by
# test_tb_tasks.py via subprocess, not collected directly.
collect_ignore_glob = ["tb_tasks/*"]
