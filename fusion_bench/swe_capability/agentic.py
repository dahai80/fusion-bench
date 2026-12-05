"""Agentic patch generator (issue #74 M1) — multi-turn with real repo context.

Replaces the single-shot floor: the model explores the actual repository
checkout at the instance's base commit through a minimal tool protocol
(list_dir / read_file / search / write_file / finish) and the final patch is
computed by diffing the workspace against a pristine copy — the model never
writes a diff by hand. Fail-loud: unparseable replies, unknown actions, path
escapes, and empty diffs all raise.

The gold `fix_patch` / `test_patch` dataset fields are never shown to the
model — only issue title/body.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)


def _post_json(url: str, headers: dict, payload: dict, timeout: float) -> tuple[int, bytes, float | None]:
    # POST via urllib, not httpx: the local gateway (11432) answers httpx chat
    # POSTs with 503 "Local backend not available" while byte-equivalent
    # urllib/curl requests succeed (gateway issue, repro in #95). HTTPError is
    # normalized to (status, body, retry_after); transport errors propagate to
    # the caller's retry ladder.
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={**headers, "Content-Type": "application/json"}, method="POST"
    )

    def _retry_after(resp_headers) -> float | None:
        raw = (resp_headers or {}).get("Retry-After")
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), _retry_after(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), _retry_after(exc.headers)


MAX_ROUNDS = 16
MAX_FILE_LINES = 400
MAX_OBS_CHARS = 6000
# A patch that fails `git apply` in the container kills the harness fix stage
# entirely (zero test results captured), so a corrupt patch must never ship —
# feed the git apply error back to the model for bounded repair rounds first.
MAX_APPLY_FIXES = 2
APPLY_FIX_ROUNDS = 4
# #78 item 3: per-instance generation budget (prompt + completion tokens
# reported by the gateway usage accounting), hard stop across the whole
# tool loop including repair rounds.
DEFAULT_TOKEN_BUDGET = 100_000

SYSTEM_PROMPT = (
    "You are a software engineer fixing a bug in a repository. You have tools:\n"
    '  {"action": "list_dir", "path": "<dir>"} — list a directory\n'
    '  {"action": "read_file", "path": "<file>"} — read up to 400 lines of a file\n'
    '  {"action": "search", "pattern": "<regex>"} — grep the repository\n'
    '  {"action": "write_file", "path": "<file>", "content": "<full new file content>"} — replace a file (only for small files)\n'
    '  {"action": "replace_file", "path": "<file>", "find": "<exact existing text>", "sub": "<replacement text>"} — minimal targeted edit: replaces the first exact occurrence of find\n'
    '  {"action": "finish"} — done; your file edits become the patch\n'
    "Reply with EXACTLY ONE JSON object per turn, no prose. Paths are relative to the repo root. "
    "Investigate first, then apply the minimal fix with replace_file (never echo whole large files), then finish. "
    "finish is rejected unless you have applied at least one write_file or replace_file."
)


def _chat(base_url: str, model: str, messages: list[dict]) -> tuple[str, int, int]:
    headers = {}
    api_key = os.environ.get("FUSION_MLX_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    # Transient 429/5xx and connection drops happen when parallel sessions share
    # the gateway or fusion-mlx restarts — retry with backoff. A 401 usually
    # means the gateway rotated keys mid-run (e.g. during a stress test), so it
    # gets a longer ladder: the same key goes back to working after a while.
    for attempt in range(4):
        try:
            status, body, _retry_after = _post_json(
                f"{base_url.rstrip('/')}/chat/completions",
                headers,
                {"model": model, "messages": messages, "temperature": 0.0, "max_tokens": 8192},
                900.0,
            )
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            if attempt >= 3:
                raise
            delay = 10.0 * (2**attempt)
            logger.warning("chat attempt %d transport error (%s) — retrying in %.0fs", attempt + 1, exc, delay)
            time.sleep(delay)
            continue
        # 404 belongs here: the gateway rejects with "model is not in the
        # local model set" while fusion-mlx restarts — transient, and the
        # run-level cost of killing an episode over it is a wasted workspace.
        if status in (404, 429, 500, 502, 503, 504) and attempt < 3:
            delay = _retry_after if _retry_after is not None else 10.0 * (2**attempt)
            logger.warning("chat attempt %d got %d — retrying in %.0fs", attempt + 1, status, delay)
            time.sleep(delay)
            continue
        if status == 401 and attempt < 3:
            delay = 60.0 * (2**attempt)
            logger.warning("chat attempt %d got 401 (key rotated?) — retrying in %.0fs", attempt + 1, delay)
            time.sleep(delay)
            continue
        if status >= 400:
            raise RuntimeError(f"chat failed with status {status}: {body[:200].decode('utf-8', errors='replace')}")
        data = json.loads(body)
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        tokens_in = int(usage.get("prompt_tokens") or 0)
        tokens_out = int(usage.get("completion_tokens") or 0)
        return content, tokens_in, tokens_out
    raise RuntimeError("chat retries exhausted")


def _parse_action(content: str) -> dict:
    start = content.find("{")
    if start == -1:
        raise RuntimeError(f"agent reply carries no JSON object: {content[:200]!r}")
    # Models concatenate actions ({...}{...}) — decode only the FIRST object.
    try:
        action, _ = json.JSONDecoder().raw_decode(content[start:])
    except ValueError:
        action = None
    if action is None:
        # Lenient fallback: escape-forgiving parse of the first {...last} span
        # (regex escapes like \., raw control chars).
        end = content.rfind("}")
        raw = content[start : end + 1] if end > start else content[start:]
        for candidate in (
            raw,
            re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", raw),
            re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", raw).replace("\n", "\\n").replace("\t", "\\t"),
        ):
            try:
                action = json.loads(candidate, strict=False)
                break
            except ValueError:
                continue
    if not isinstance(action, dict) or "action" not in action:
        raise RuntimeError(f"agent reply has no usable action: {content[:200]!r}")
    return action


def _safe_path(workspace: Path, rel: str) -> Path:
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        raise RuntimeError(f"agent path escapes workspace: {rel!r}")
    return workspace / rel


def _observe(text: str) -> str:
    return text if len(text) <= MAX_OBS_CHARS else text[:MAX_OBS_CHARS] + f"\n... (truncated, {len(text)} chars total)"


def _strip_line_numbers(content: str) -> str:
    """Models echo read_file's numbered lines back into write_file — strip the
    "N: " prefix when EVERY line carries it (a real file starting "1: " is not
    a plausible edit target here)."""
    lines = content.split("\n")
    if len(lines) > 1 and all(re.match(r"^\d+: ", ln) for ln in lines):
        return "\n".join(re.sub(r"^\d+: ", "", ln) for ln in lines)
    return content


def _search(workspace: Path, pattern: str) -> str:
    try:
        result = subprocess.run(
            ["grep", "-rn", "-m", "20", "-E", pattern, "."],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return "search timed out"
    return (result.stdout or "no matches")[:MAX_OBS_CHARS]


def _git_diff(pristine: Path, workspace: Path) -> str:
    result = subprocess.run(
        ["git", "diff", "--no-index", "--binary", pristine.name, workspace.name],
        cwd=pristine.parent,
        capture_output=True,
        text=True,
        timeout=120,
    )
    diff = result.stdout
    # Convert --no-index paths (a/<pristine>/..., b/<workspace>/...) to git apply format
    diff = diff.replace(f"a/{pristine.name}/", "a/").replace(f"b/{workspace.name}/", "b/")
    # git apply rejects a patch whose final line has no trailing newline
    # ("corrupt patch") — never strip it away.
    return diff.rstrip("\n") + "\n" if diff.strip() else ""


APPLY_FIX_PROMPT = (
    "[system] Your current edits do NOT apply cleanly to the pristine repository. "
    "git apply error: {error}\n"
    "The edited file is likely corrupted (leftover fragments around your edit). "
    "read_file the affected file, repair it with replace_file or write_file, then finish again."
)


def _apply_check(pristine: Path, diff: str) -> tuple[bool, str]:
    """Dry-run `git apply --check` against the pristine copy; return (ok, first error line)."""
    result = subprocess.run(
        ["git", "apply", "--check", "-"],
        input=diff,
        cwd=pristine,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode == 0:
        return True, ""
    lines = [ln for ln in (result.stderr or result.stdout).strip().splitlines() if ln.strip()]
    return False, lines[-1] if lines else f"git apply --check exited {result.returncode}"


class AgenticGenerator:
    """generate_fn-compatible generator: (prompt, row) -> patch text."""

    def __init__(
        self,
        model: str,
        base_url: str,
        workdir: Path | None = None,
        max_rounds: int = MAX_ROUNDS,
        token_budget: int = DEFAULT_TOKEN_BUDGET,
    ):
        self.model = model
        self.base_url = base_url
        self.workdir = Path(workdir) if workdir else Path("/tmp/msw-gen")
        self.max_rounds = max_rounds
        self.token_budget = token_budget

    def _workspace(self, row: dict) -> tuple[Path, Path]:
        instance_id = row["instance_id"]
        ws_root = self.workdir / instance_id
        if ws_root.exists():
            shutil.rmtree(ws_root)
        pristine = ws_root / "pristine"
        workspace = ws_root / "workspace"
        pristine.mkdir(parents=True)
        workspace.mkdir(parents=True)
        base = row["base"]
        if isinstance(base, dict):
            base = base.get("sha") or base.get("ref")
        if not base or not re.fullmatch(r"[0-9a-fA-F]{6,40}", str(base)):
            raise RuntimeError(f"instance {instance_id!r} has no usable base commit sha: {row['base']!r}")
        tarball = self.workdir / "cache" / f"{row['org']}__{row['repo']}-{base}.tar.gz"
        tarball.parent.mkdir(parents=True, exist_ok=True)
        if not tarball.exists():
            url = f"https://codeload.github.com/{row['org']}/{row['repo']}/tar.gz/{base}"
            logger.info("fetching repo snapshot: %s", url)
            request = urllib.request.Request(url, headers={"User-Agent": "fusion-bench"})
            # Atomic write: parallel generation workers can request the same
            # snapshot — a partially-written cache entry must never be visible.
            tmp = tarball.with_suffix(f".{os.getpid()}-{threading.get_ident()}.tmp")
            last_err: Exception | None = None
            for attempt in range(1, 4):
                try:
                    # 120s socket timeout: codeload can trickle-stall past a
                    # generous timeout; a per-read deadline + retry beats one
                    # 600s hang that survives socket timeouts (live repro:
                    # 55min stall on a pylint snapshot, issue #91 run).
                    with urllib.request.urlopen(request, timeout=120) as resp, open(tmp, "wb") as fh:
                        shutil.copyfileobj(resp, fh)
                    os.replace(tmp, tarball)
                    last_err = None
                    break
                except Exception as exc:  # noqa: BLE001 — retry any transport failure
                    last_err = exc
                    logger.warning("snapshot fetch attempt %d/3 failed: %s", attempt, exc)
                    tmp.unlink(missing_ok=True)
                    time.sleep(5 * attempt)
            if last_err is not None:
                raise RuntimeError(f"repo snapshot fetch failed after 3 attempts: {last_err}") from last_err
        with tarfile.open(tarball) as tar:
            # Tarball root is <repo>-<base>/; strip it for both copies. Plan the
            # strip up front — mutating TarInfo names in place would break the
            # second extraction pass (already-stripped names no longer match).
            members = tar.getmembers()
            prefix = members[0].name.split("/")[0] + "/"
            plan = [(m, m.name[len(prefix) :]) for m in members if m.name.startswith(prefix) and m.name != prefix[:-1]]
            for dest in (pristine, workspace):
                for m, rel in plan:
                    m.name = rel
                    m.path = rel
                    tar.extract(m, dest, filter="data")
        return pristine, workspace

    def _exec_action(self, action: dict, workspace: Path, row: dict) -> str:
        kind = action["action"]
        if kind == "list_dir":
            target = _safe_path(workspace, action.get("path", "."))
            if target.is_dir():
                return "\n".join(sorted(p.name for p in target.iterdir()))
            if target.is_file():
                # Models routinely list_dir a file path — degrade to file
                # contents instead of dead-ending the loop.
                return f"[file] {action.get('path')}\n" + "\n".join(
                    f"{i + 1}: {line}"
                    for i, line in enumerate(
                        target.read_text(encoding="utf-8", errors="replace").splitlines()[:MAX_FILE_LINES]
                    )
                )
            return f"no such path: {action.get('path')}"
        if kind == "read_file":
            target = _safe_path(workspace, action["path"])
            if not target.is_file():
                return f"no such file: {action['path']}"
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()[:MAX_FILE_LINES]
            return "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines))
        if kind == "search":
            return _search(workspace, action["pattern"])
        if kind == "write_file":
            target = _safe_path(workspace, action["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            obs_content = _strip_line_numbers(action.get("content", ""))
            target.write_text(obs_content, encoding="utf-8")
            return f"wrote {action['path']} ({len(obs_content)} chars)"
        if kind == "replace_file":
            target = _safe_path(workspace, action["path"])
            if not target.is_file():
                logger.warning("agent %s replace_file missed file: %s", row["instance_id"], action["path"])
                return f"no such file: {action['path']}"
            text = target.read_text(encoding="utf-8", errors="replace")
            find, sub = action.get("find", ""), action.get("sub", "")
            if not find or find not in text:
                logger.warning("agent %s replace_file find-not-found in %s", row["instance_id"], action["path"])
                return f"find text not found in {action['path']} — copy it EXACTLY from read_file output (without the 'N: ' prefix)"
            target.write_text(text.replace(find, sub, 1), encoding="utf-8")
            return f"replaced {len(find)} chars with {len(sub)} chars in {action['path']}"
        raise RuntimeError(f"unknown agent action {kind!r}")

    def generate(self, prompt: str, row: dict) -> str:
        """Public entry: run the tool loop and persist per-instance token usage
        (input/output, gateway usage accounting) for budget evidence (#78 R4) —
        recorded for both success and failure paths, never synthesized."""
        usage = {
            "instance_id": row["instance_id"],
            "model": self.model,
            "generator": "agentic",
            "base_url": self.base_url,
            "token_budget": self.token_budget,
            "tokens_in": 0,
            "tokens_out": 0,
            "rounds_used": 0,
            "apply_fixes": 0,
            "status": "error",
            "error": None,
        }
        try:
            diff = self._generate(prompt, row, usage)
            usage["status"] = "ok"
            return diff
        except BaseException as exc:
            usage["error"] = str(exc)[:500]
            raise
        finally:
            self._record_usage(usage)

    def _record_usage(self, usage: dict) -> None:
        path = self.workdir / "generation-usage.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(usage) + "\n")
        except OSError:
            logger.exception("failed to persist generation usage for %s", usage.get("instance_id"))

    def _generate(self, prompt: str, row: dict, usage: dict) -> str:
        pristine, workspace = self._workspace(row)
        issue = prompt.split("Issue:\n", 1)[-1] if "Issue:\n" in prompt else prompt
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Repository: {row['org']}/{row['repo']}\nIssue:\n{issue}\n\nStart investigating.",
            },
        ]
        exhausted = True
        prev_action_sig = None
        repeats = 0
        edited = False
        edit_nudged = False
        for round_no in range(1, self.max_rounds + 1):
            usage["rounds_used"] = round_no
            content, tokens_in, tokens_out = _chat(self.base_url, self.model, messages)
            usage["tokens_in"] += tokens_in
            usage["tokens_out"] += tokens_out
            tokens_used = usage["tokens_in"] + usage["tokens_out"]
            if tokens_used > self.token_budget:
                raise RuntimeError(
                    f"generation token budget exceeded for {row['instance_id']}: {tokens_used} > {self.token_budget}"
                )
            action = _parse_action(content)
            kind = action["action"]
            if kind == "finish":
                if not edited and not edit_nudged and round_no < self.max_rounds:
                    # Smoke finding (bench#78): dominant failure is investigate-
                    # without-edit. One forced conversion attempt instead of
                    # accepting an empty patch outright.
                    edit_nudged = True
                    logger.warning(
                        "agent %s round %d: finish with no edits — forced revision attempt",
                        row["instance_id"],
                        round_no,
                    )
                    messages.append({"role": "assistant", "content": content})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "[system] finish rejected: no file edits detected. You MUST apply the fix now — "
                                "call replace_file with the exact broken lines you found (or write_file for a "
                                "small file), then call finish again."
                            ),
                        }
                    )
                    continue
                exhausted = False
                break
            sig = json.dumps(action, sort_keys=True)
            repeats = repeats + 1 if sig == prev_action_sig else 0
            prev_action_sig = sig
            obs = self._exec_action(action, workspace, row)
            if kind in ("write_file", "replace_file") and (obs.startswith("wrote ") or obs.startswith("replaced ")):
                edited = True
            logger.info(
                "agent %s round %d: %s %s",
                row["instance_id"],
                round_no,
                kind,
                action.get("path", action.get("pattern", "")),
            )
            messages.append({"role": "assistant", "content": content})
            obs_text = _observe(str(obs))
            deadline = int(self.max_rounds * 0.6)
            if round_no == deadline:
                obs_text += (
                    f"\n\n[system] Budget check: {self.max_rounds - round_no} rounds left. "
                    "Stop investigating. Apply your fix NOW with replace_file "
                    "(or write_file for small files), then call finish."
                )
                logger.info("agent %s round %d: deadline notice issued", row["instance_id"], round_no)
            if repeats >= 1:
                obs_text += (
                    f"\n\n[system] You have repeated the same action {repeats + 1} time(s). "
                    "Try a different approach: read the relevant file with read_file, "
                    "apply your fix with write_file, or call finish if done."
                )
                logger.warning("agent %s round %d: repeated action (%s) — nudged", row["instance_id"], round_no, kind)
            messages.append({"role": "user", "content": obs_text})
        else:
            # Budget exhausted without finish — still emit whatever was edited
            # (standard agent-budget semantics); empty workspace fails below.
            logger.warning(
                "agent %s hit max_rounds=%d without finish — diffing partial edits",
                row["instance_id"],
                self.max_rounds,
            )
        diff = _git_diff(pristine, workspace)
        if not diff:
            raise RuntimeError(
                f"agent produced no file edits for {row['instance_id']} "
                f"({'max_rounds exceeded' if exhausted else 'finish with no edits'})"
            )
        apply_fixes = 0
        while True:
            ok, err = _apply_check(pristine, diff)
            if ok:
                break
            if apply_fixes >= MAX_APPLY_FIXES:
                raise RuntimeError(
                    f"agent patch for {row['instance_id']} still fails git apply after "
                    f"{apply_fixes} repair round(s): {err}"
                )
            apply_fixes += 1
            usage["apply_fixes"] = apply_fixes
            logger.warning(
                "agent %s: patch fails git apply (repair round %d/%d): %s",
                row["instance_id"],
                apply_fixes,
                MAX_APPLY_FIXES,
                err,
            )
            messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": APPLY_FIX_PROMPT.format(error=err)})
            for sub in range(APPLY_FIX_ROUNDS):
                content, tokens_in, tokens_out = _chat(self.base_url, self.model, messages)
                usage["tokens_in"] += tokens_in
                usage["tokens_out"] += tokens_out
                tokens_used = usage["tokens_in"] + usage["tokens_out"]
                if tokens_used > self.token_budget:
                    raise RuntimeError(
                        f"generation token budget exceeded for {row['instance_id']}: "
                        f"{tokens_used} > {self.token_budget}"
                    )
                action = _parse_action(content)
                if action["action"] == "finish":
                    break
                obs = self._exec_action(action, workspace, row)
                logger.info(
                    "agent %s repair %d.%d: %s %s",
                    row["instance_id"],
                    apply_fixes,
                    sub + 1,
                    action["action"],
                    action.get("path", action.get("pattern", "")),
                )
                messages.append({"role": "assistant", "content": content})
                messages.append({"role": "user", "content": _observe(str(obs))})
            diff = _git_diff(pristine, workspace)
            if not diff:
                raise RuntimeError(f"agent repair erased all edits for {row['instance_id']}")
        logger.info(
            "agent patch ready: %s (%d chars, %d apply-repair round(s), %d tokens)",
            row["instance_id"],
            len(diff),
            apply_fixes,
            usage["tokens_in"] + usage["tokens_out"],
        )
        return diff
