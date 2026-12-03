#!/usr/bin/env python3
"""Antigravity CLI Quota Gatekeeper (Cross-platform: Windows / macOS / Linux).

Subcommands:
  statusline      Cache live quota JSON from statusLine stdin and print a compact badge.
  pre-invocation  Inject a one-time summarize-and-schedule systemMessage when 5h quota is low.
  pre-tool-use    Auto-approve `schedule` (enforcing minimum wait) and block heavy tools while waiting.
  post-tool-use   Mark conversation as `scheduled` after `schedule` succeeds.
  stop            Prevent premature exit before `schedule` is called (respects continuationActive).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure UTF-8 I/O on Windows (cmd /c defaults to GBK/CP936 otherwise)
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

CACHE_DIR = Path(os.environ.get("AGY_QUOTA_CACHE_DIR", str(Path.home() / ".cache" / "agy-quota-gate"))).expanduser()
SNAPSHOT_FILE = CACHE_DIR / "quota_snapshot.json"
SESSIONS_DIR = CACHE_DIR / "sessions"

LOW_QUOTA_THRESHOLD = float(os.environ.get("AGY_QUOTA_THRESHOLD", "0.10"))
RESUME_QUOTA_THRESHOLD = float(os.environ.get("AGY_QUOTA_RESUME_THRESHOLD", "0.25"))
BUFFER_SECONDS = int(os.environ.get("AGY_QUOTA_BUFFER_SEC", "45"))
MIN_WAIT_SECONDS = int(os.environ.get("AGY_QUOTA_MIN_WAIT_SEC", "60"))
MAX_SNAPSHOT_AGE_SEC = int(os.environ.get("AGY_QUOTA_MAX_AGE_SEC", "1800"))
STRICT_BLOCK = os.environ.get("AGY_QUOTA_STRICT_BLOCK", "1") == "1"

ALLOWED_DURING_SUMMARY = {"schedule", "read_file"}
STOP_BYPASS_REASONS = {
    "USER_CANCELED",
    "ERROR",
    "MAX_INVOCATIONS",
    "MAX_FORCED_INVOCATIONS",
    "MAX_TOKEN_BUDGET_EXCEEDED",
}


def read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def emit_json(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


def parse_iso_utc(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def pick_5h_bucket(quota: dict[str, Any], model_name: str = "") -> tuple[str | None, dict[str, Any] | None]:
    if not isinstance(quota, dict) or not quota:
        return None, None

    lower_model = (model_name or "").lower()
    is_3p = any(tok in lower_model for tok in ("claude", "opus", "sonnet", "haiku", "gpt", "o3", "o4"))

    preferred = ["3p-5h", "gemini-5h"] if is_3p else ["gemini-5h", "3p-5h"]
    for key in preferred:
        bucket = quota.get(key)
        if isinstance(bucket, dict) and bucket.get("remaining_fraction") is not None:
            return key, bucket

    for key, bucket in quota.items():
        if isinstance(bucket, dict) and bucket.get("remaining_fraction") is not None:
            k_low = key.lower()
            if "5h" in k_low or "five" in k_low:
                return key, bucket

    return None, None


def get_active_5h_status(model_name: str = "") -> dict[str, Any] | None:
    snap = load_json(SNAPSHOT_FILE)
    if not snap:
        return None

    updated_at = float(snap.get("updated_at") or 0)
    age = now_ts() - updated_at
    if updated_at <= 0 or age > MAX_SNAPSHOT_AGE_SEC:
        return None

    quota = snap.get("quota") or {}
    effective_model = model_name or (snap.get("model") or {}).get("id") or ""
    bucket_id, bucket = pick_5h_bucket(quota, effective_model)
    if not bucket_id or not bucket:
        return None

    try:
        remaining = float(bucket["remaining_fraction"])
    except (KeyError, TypeError, ValueError):
        return None

    reset_time_str = bucket.get("reset_time")
    reset_epoch = parse_iso_utc(reset_time_str)

    if reset_epoch is not None:
        wait_seconds = max(MIN_WAIT_SECONDS, int(reset_epoch - now_ts()) + BUFFER_SECONDS)
    elif bucket.get("reset_in_seconds") is not None:
        raw_reset = int(bucket["reset_in_seconds"])
        adjusted = raw_reset - int(max(0, age))
        wait_seconds = max(MIN_WAIT_SECONDS, adjusted + BUFFER_SECONDS)
        reset_epoch = now_ts() + max(0, adjusted)
    else:
        wait_seconds = 300
        reset_epoch = now_ts() + wait_seconds

    return {
        "bucket_id": bucket_id,
        "remaining_fraction": remaining,
        "remaining_pct": round(remaining * 100, 1),
        "reset_time": reset_time_str or datetime.fromtimestamp(reset_epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reset_epoch": reset_epoch,
        "wait_seconds": wait_seconds,
    }


def session_path(conversation_id: str) -> Path:
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in (conversation_id or "default"))
    return SESSIONS_DIR / f"{safe_id}.json"


def load_session(conversation_id: str) -> dict[str, Any]:
    state = load_json(session_path(conversation_id))
    reset_epoch = state.get("reset_epoch")
    if reset_epoch and now_ts() >= float(reset_epoch) + BUFFER_SECONDS:
        return {"phase": "idle"}
    return state or {"phase": "idle"}


def save_session(conversation_id: str, state: dict[str, Any]) -> None:
    state["updated_at"] = now_ts()
    atomic_write_json(session_path(conversation_id), state)


def fmt_duration(seconds: int | None) -> str:
    if seconds is None or seconds < 0:
        return "--"
    h, rem = divmod(int(seconds), 3600)
    m = rem // 60
    return f"{h}h{m:02d}m" if h > 0 else f"{m}m"


def handle_statusline() -> None:
    payload = read_stdin_json()
    if not payload:
        return

    quota = payload.get("quota")
    model = payload.get("model") or {}
    model_id = model.get("id") or model.get("display_name") or ""

    if isinstance(quota, dict) and quota:
        try:
            atomic_write_json(
                SNAPSHOT_FILE,
                {
                    "updated_at": now_ts(),
                    "conversation_id": payload.get("conversation_id") or payload.get("session_id") or "",
                    "agent_state": payload.get("agent_state") or "",
                    "model": model,
                    "quota": quota,
                },
            )
        except OSError:
            pass

    bucket_id, bucket = pick_5h_bucket(quota or {}, model_id)
    if not bucket:
        return

    frac = float(bucket.get("remaining_fraction", 1.0))
    pct = int(round(frac * 100))
    reset_str = fmt_duration(bucket.get("reset_in_seconds"))
    tag = "LOW-WAIT" if frac <= LOW_QUOTA_THRESHOLD else "OK"
    color = "\033[31m" if frac <= LOW_QUOTA_THRESHOLD else "\033[36m"
    print(f"{color}[QuotaGate {tag}]\033[0m {bucket_id}: {pct}% (reset {reset_str})")


def handle_pre_invocation() -> None:
    payload = read_stdin_json()
    conv_id = payload.get("conversationId") or "default"
    model_name = payload.get("modelName") or ""

    status = get_active_5h_status(model_name)
    if not status:
        emit_json({})
        return

    session = load_session(conv_id)
    phase = session.get("phase", "idle")
    remaining = status["remaining_fraction"]

    if remaining >= RESUME_QUOTA_THRESHOLD and phase != "idle":
        save_session(conv_id, {"phase": "idle"})
        emit_json({})
        return

    if remaining > LOW_QUOTA_THRESHOLD:
        emit_json({})
        return

    if phase in ("awaiting_schedule", "scheduled") and session.get("reset_time") == status["reset_time"]:
        emit_json({})
        return

    wait_sec = status["wait_seconds"]
    reset_time = status["reset_time"]
    pct = status["remaining_pct"]
    bucket_id = status["bucket_id"]

    save_session(
        conv_id,
        {
            "phase": "awaiting_schedule",
            "bucket_id": bucket_id,
            "reset_time": reset_time,
            "reset_epoch": status["reset_epoch"],
            "wait_seconds": wait_sec,
        },
    )

    instruction = (
        f"[QuotaGate 自动暂停协议] 当前 5 小时配额桶 `{bucket_id}` 仅剩 {pct}% "
        f"（预计于 {reset_time} 刷新，约 {wait_sec} 秒后恢复）。\n"
        "请严格按以下两步执行，刷新前不要再执行耗时命令或大规模改码：\n"
        "1. 先输出一份精炼的任务进度总结（包含：已完成事项、当前改动文件/卡点、恢复后的下一步清单）。\n"
        f"2. 总结完成后，立即调用内置 `schedule` 工具设置一次性定时器："
        f"`DurationSeconds` 设为 `{wait_sec}`，`TimerCondition` 设为 `\"never\"`，"
        "`Prompt` 填写：\"5小时额度已刷新，请根据上一条进度总结继续执行剩余任务，无需重复已完成步骤。\"\n"
        "设置完定时器后即可结束本回合，等待系统自动唤醒。"
    )

    emit_json(
        {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": instruction,
                        "metadata": {"source": "agy-quota-schedule"},
                    }
                }
            ]
        }
    )


def handle_pre_tool_use() -> None:
    payload = read_stdin_json()
    conv_id = payload.get("conversationId") or "default"
    tool_call = payload.get("toolCall") or {}
    tool_name = tool_call.get("name") or ""

    session = load_session(conv_id)
    if session.get("phase") != "awaiting_schedule":
        emit_json({"decision": "allow"})
        return

    if tool_name == "schedule":
        wait_sec = session.get("wait_seconds")
        out: dict[str, Any] = {
            "decision": "allow",
            "reason": "QuotaGate 自动批准配额刷新定时器",
        }
        args = tool_call.get("args") or {}
        try:
            current_dur = int(args.get("DurationSeconds", 0))
        except (TypeError, ValueError):
            current_dur = 0
        if wait_sec and current_dur < int(wait_sec):
            out["overwrite"] = {"DurationSeconds": int(wait_sec)}
        emit_json(out)
        return

    if STRICT_BLOCK and tool_name not in ALLOWED_DURING_SUMMARY:
        wait_sec = session.get("wait_seconds", 300)
        emit_json(
            {
                "decision": "deny",
                "reason": (
                    f"5小时配额过低，已拦截 `{tool_name}`。请先输出进度总结，然后调用 `schedule` 工具"
                    f"（DurationSeconds={wait_sec}）等待配额刷新后再继续。"
                ),
            }
        )
        return

    emit_json({"decision": "allow"})


def handle_post_tool_use() -> None:
    payload = read_stdin_json()
    conv_id = payload.get("conversationId") or "default"
    if payload.get("error"):
        emit_json({})
        return

    session = load_session(conv_id)
    if session.get("phase") == "awaiting_schedule":
        session["phase"] = "scheduled"
        save_session(conv_id, session)

    emit_json({})


def handle_stop() -> None:
    payload = read_stdin_json()
    conv_id = payload.get("conversationId") or "default"
    reason = payload.get("terminationReason") or ""
    continuation_active = bool(payload.get("continuationActive", False))

    if continuation_active or reason in STOP_BYPASS_REASONS:
        emit_json({"decision": "allow"})
        return

    session = load_session(conv_id)
    if session.get("phase") == "awaiting_schedule":
        wait_sec = session.get("wait_seconds", 300)
        emit_json(
            {
                "decision": "continue",
                "reason": (
                    f"你尚未调用内置 `schedule` 工具设置配额刷新唤醒定时器。"
                    f"请立即调用 `schedule`（DurationSeconds={wait_sec}, TimerCondition=\"never\"），"
                    "设置唤醒 Prompt 后再结束当前回合。"
                ),
            }
        )
        return

    emit_json({"decision": "allow"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Antigravity Quota Gatekeeper")
    parser.add_argument(
        "mode",
        choices=["statusline", "pre-invocation", "pre-tool-use", "post-tool-use", "stop"],
    )
    args = parser.parse_args()

    handlers = {
        "statusline": handle_statusline,
        "pre-invocation": handle_pre_invocation,
        "pre-tool-use": handle_pre_tool_use,
        "post-tool-use": handle_post_tool_use,
        "stop": handle_stop,
    }
    handlers[args.mode]()


if __name__ == "__main__":
    main()
