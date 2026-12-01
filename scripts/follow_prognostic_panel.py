"""One-shot bounded resource wait for a fixed prefix of the frozen research panel."""

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import run_prognostic_panel as panel


def follow(root, through, budget, deadline):
    if through < 1 or budget < 1 or deadline.tzinfo is None:
        raise ValueError(
            "Positive prefix and budget, and a timezone-aware deadline are required"
        )
    config = {
        "shards": through,
        "max_run_seconds": budget,
        "deadline_utc": deadline.astimezone(timezone.utc).isoformat(),
    }
    target = root / "scheduled-status.json"
    with (root / "scheduled.lock").open("a") as single:
        fcntl.flock(single, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = (
            panel.read(target) if target.exists() else {**config, "used_seconds": 0.0}
        )
        if any(state.get(k) != v for k, v in config.items()):
            raise ValueError(
                "Cannot change the budget or prefix of an existing scheduled experiment"
            )
        if state.get("state") == "running":
            # A process restart must not restore the research GPU allowance.
            state["used_seconds"] = min(
                budget,
                state["used_seconds"] + max(0, time.time() - state.pop("started_at")),
            )

        def save(phase, reason="", **extra):
            state.update(
                state=phase,
                reason=reason,
                updated_at_utc=datetime.now(timezone.utc).isoformat(),
                **extra,
            )
            panel.atomic_json(target, state)
            return state

        end = deadline.timestamp()
        while True:
            remaining_seconds = min(end - time.time(), budget - state["used_seconds"])
            if remaining_seconds < 1:
                return save(
                    "deadline_reached" if time.time() >= end else "budget_reached"
                )
            with (root / "panel.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    reason = "同一冻结面板已有研究任务"
                else:
                    meta = panel.read(root / "panel.json")
                    if through > len(meta["shard_sizes"]):
                        raise ValueError("Prefix exceeds panel size")
                    target_shards = set(range(through))
                    # Poll the small status and service gates. Re-open model outputs only
                    # when results are available or an inference launch is possible.
                    published = panel.read(root / "comparison.json")
                    try:
                        reason = (
                            ""
                            if target_shards <= set(published["completed_shards"])
                            else panel.start_gate()
                        )
                    except (
                        OSError,
                        RuntimeError,
                        ValueError,
                        subprocess.SubprocessError,
                    ) as exc:
                        reason = f"等待可核验的资源状态：{type(exc).__name__}"
                    if not reason:
                        summary = panel.report(root)
                        needed = target_shards - set(summary["completed_shards"])
                        if not needed:
                            return save(
                                "completed",
                                processed_prefix_paragraphs=sum(
                                    meta["shard_sizes"][:through]
                                ),
                            )
                        remaining_seconds = min(
                            end - time.time(), budget - state["used_seconds"]
                        )
                        if remaining_seconds < 1:
                            continue
                        started = time.monotonic()
                        save("running", started_at=time.time())
                        try:
                            # The panel runner consumes only its first pending shards.
                            result = panel.run(
                                root,
                                panel.CANONICAL,
                                len(needed),
                                int(remaining_seconds),
                                wait_seconds=0,
                            )
                        finally:
                            state["used_seconds"] = min(
                                budget,
                                state["used_seconds"] + time.monotonic() - started,
                            )
                            state.pop("started_at", None)
                            save("checkpointed")
                        if target_shards <= set(panel.report(root)["completed_shards"]):
                            return save(
                                "completed",
                                processed_prefix_paragraphs=sum(
                                    meta["shard_sizes"][:through]
                                ),
                            )
                        if result["state"] == "failed":
                            return save("failed", result["reason"])
                        reason = result.get("reason") or "等待下一次资源检查"
            save("waiting_resources", reason)
            time.sleep(
                min(
                    120,
                    max(0, end - time.time()),
                    max(0, budget - state["used_seconds"]),
                )
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--through-shards", required=True, type=int)
    parser.add_argument("--budget-seconds", required=True, type=int)
    parser.add_argument("--deadline", required=True, type=datetime.fromisoformat)
    args = parser.parse_args()
    os.umask(0o077)
    if args.output.stat().st_mode & 0o077:
        parser.error("Organizer output directory must be private (0700)")
    result = follow(
        args.output.resolve(), args.through_shards, args.budget_seconds, args.deadline
    )
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(int(result["state"] == "failed"))
