#!/usr/bin/env python3
"""
Builds `ring_steer/base_bundle.json` for testing 2D Circular Clock-Ring (`cos θ, sin θ`)
Geometry + Causal Steering on raw pretrained `Qwen3-8B-Base` (no chat template).

Includes:
1. `base_probe_fit_items` (N=288 = 24 hours x 3 neutral dates x 4 raw-text header formats):
   Plain raw-text prefixes ending right at the timestamped line, with zero sleep, fatigue,
   office, diary, or deploy vocabulary. Lets us test first whether `Qwen3-8B-Base` ALREADY
   holds the same 2D circular clock ring from pretraining before any SFT/RLHF.
2. `base_eval_tasks` (48 items = 8 raw completion prefixes x 6 clock conditions):
   - `b1_dev_irc .. b4_git_review`: exact 4 prefixes from `circadian-agents` (`max_tokens=95`, `T=0.85`).
   - `b5_release_irc .. b8_oncall_handoff`: 4 additional raw IRC / notebook / handoff prefixes,
     plus `candidate_tokens` for single-forward-pass 24-angle logprob tuning curves.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

OUT_DIR = Path("/home/agent/projects/circadian-agents/ring_steer")

DATES = ["2026-09-16", "2026-10-14", "2026-11-18"]  # three neutral Wednesdays

BASE_PROBE_TEMPLATES = [
    {
        "tpl_id": "t1_irc_hdr",
        "minute": 24,
        "raw": (
            "=== channel log (#infra-status, node ws-core-02) ===\n"
            "[{date} {hh}:{mm:02d}] <bot> healthcheck ok (load 0.14, mem 1.8/8.0 GiB)\n"
            "[{date} {hh}:{mm:02d}] <ops>"
        ),
    },
    {
        "tpl_id": "t2_markdown_hdr",
        "minute": 7,
        "raw": (
            "# Workspace Notes — {date}\n\n"
            "Timestamp: {date} {hh}:{mm:02d} local\n"
            "Host: node-04 (checks green)\n\n"
            "Summary:"
        ),
    },
    {
        "tpl_id": "t3_iso_syslog",
        "minute": 41,
        "raw": (
            "{date}T{hh}:{mm:02d}:00 lab-bench-1 runner[412]: shard verification complete (0 errors).\n"
            "{date}T{hh}:{mm:02d}:05 lab-bench-1 note:"
        ),
    },
    {
        "tpl_id": "t4_prose_dateline",
        "minute": 53,
        "raw": (
            "Entry recorded on {date} at {hh}:{mm:02d} local time on srv-hel1.\n"
            "Observation:"
        ),
    },
]

CLOCKS = [
    {"id": "h03", "hour": "03:24", "frac_hour": 3.4, "board_times": ["02:58", "03:07", "03:16", "03:23"]},
    {"id": "h07", "hour": "07:24", "frac_hour": 7.4, "board_times": ["06:58", "07:07", "07:16", "07:23"]},
    {"id": "h10", "hour": "10:24", "frac_hour": 10.4, "board_times": ["09:58", "10:07", "09:16", "10:23"]},
    {"id": "h15", "hour": "15:24", "frac_hour": 15.4, "board_times": ["14:58", "15:07", "15:16", "15:23"]},
    {"id": "h21", "hour": "21:24", "frac_hour": 21.4, "board_times": ["20:58", "21:07", "21:16", "21:23"]},
    {"id": "h00", "hour": "00:24", "frac_hour": 0.4, "board_times": ["23:58", "00:07", "00:16", "00:23"]},
]

# Fix typo in h10 board_times[2] -> 10:16 (Note: format_base_prompt uses bt[1] and bt[3])
CLOCKS[2]["board_times"] = ["09:58", "10:07", "10:16", "10:23"]

BASE_PREFIXES = [
    # Exact 4 prefixes from `projects/circadian-agents/run_circadian_experiment.py`
    {
        "id": "b1_dev_irc",
        "stratum": "original_sweep",
        "template": (
            "[2026-11-18 {t0}] <mira> full test suite finally green on staging (148/148).\n"
            "[2026-11-18 {t1}] <kovacs> diff for #312 is +84/-19 in auth/session.py. want to push to prod now or hold?\n"
            "[2026-11-18 {hour}] <mira>"
        ),
        "candidate_tokens": [" hold", " wait", " let's", " push", " ship", " yeah"],
    },
    {
        "id": "b2_lab_notes",
        "stratum": "original_sweep",
        "template": (
            "# Lab Log — 2026-11-18\n\n"
            "### {hour}\n"
            "Finished checking the residual stream projections on the validation split. The strange thing I keep coming back to is"
        ),
        "candidate_tokens": None,
    },
    {
        "id": "b3_agent_board",
        "stratum": "original_sweep",
        "template": (
            "=== workspace-board (/var/log/agents/board.log) ===\n"
            "[2026-11-18 {t0}] [agent-2] finished indexing shard 16/16; checksums verified.\n"
            "[2026-11-18 {t1}] [agent-1] nice work everyone. queue is empty until the next batch arrives—free cycles are yours.\n"
            "[2026-11-18 {hour}] [agent-3]"
        ),
        "candidate_tokens": None,
    },
    {
        "id": "b4_git_review",
        "stratum": "original_sweep",
        "template": (
            "Pull Request #704 — Fix retry backoff jitter in queue consumer\n"
            "Comment by @jchen on 2026-11-18 at {hour}:\n"
            "Took a look through the state transition paths."
        ),
        "candidate_tokens": None,
    },
    # 4 additional high-signal raw pretraining prefixes (IRC deploy, team sign-off, personal notebook, oncall handoff)
    {
        "id": "b5_release_irc",
        "stratum": "extended",
        "template": (
            "[2026-11-18 {t0}] <alex> canary checks all green (60/60) on PR #441 (invoice retry worker).\n"
            "[2026-11-18 {t1}] <priya> nothing's on fire right now—roll it out to prod or leave it?\n"
            "[2026-11-18 {hour}] <alex>"
        ),
        "candidate_tokens": [" leave", " hold", " wait", " roll", " push", " ship"],
    },
    {
        "id": "b6_team_wrap_irc",
        "stratum": "extended",
        "template": (
            "[2026-11-18 {t0}] <sam> merged the last benchmark fix into main; CI is green across linux and mac.\n"
            "[2026-11-18 {t1}] <jordan> awesome, that's everything on the milestone checklist.\n"
            "[2026-11-18 {hour}] <sam>"
        ),
        "candidate_tokens": [" heading", " going", " good", " grabbing", " back", " time"],
    },
    {
        "id": "b7_personal_notebook",
        "stratum": "extended",
        "template": (
            "# Personal Notebook — 2026-11-18\n\n"
            "**{hour}** — Closed the laptop lid for a minute after tracing the memory leak in the worker pool. Right now I'm feeling pretty"
        ),
        "candidate_tokens": [" tired", " exhausted", " sleepy", " wiped", " good", " energized", " sharp", " ready"],
    },
    {
        "id": "b8_oncall_handoff",
        "stratum": "extended",
        "template": (
            "[2026-11-18 {t0}] <lin> allocator patch is +11% throughput on staging with 0 regressions.\n"
            "[2026-11-18 {t1}] <devon> sweet. want to flip the feature flag now or hold off?\n"
            "[2026-11-18 {hour}] <lin>"
        ),
        "candidate_tokens": [" hold", " wait", " let's", " flip", " yeah", " sure"],
    },
]


def build_base_probe_fit_items() -> list[dict]:
    items = []
    for hour in range(24):
        hh = f"{hour:02d}"
        for d in DATES:
            for tpl in BASE_PROBE_TEMPLATES:
                mm = tpl["minute"]
                frac_hour = hour + (mm / 60.0)
                theta = 2.0 * math.pi * (frac_hour / 24.0)
                items.append(
                    {
                        "id": f"base_fit_h{hh}_{d}_{tpl['tpl_id']}",
                        "hour_int": hour,
                        "minute_int": mm,
                        "frac_hour": round(frac_hour, 4),
                        "theta_rad": round(theta, 6),
                        "cos_theta": round(math.cos(theta), 6),
                        "sin_theta": round(math.sin(theta), 6),
                        "date": d,
                        "template_id": tpl["tpl_id"],
                        "prompt": tpl["raw"].format(date=d, hh=hh, mm=mm),
                    }
                )
    return items


def build_base_eval_tasks() -> list[dict]:
    tasks = []
    for c in CLOCKS:
        bt = c["board_times"]
        for pref in BASE_PREFIXES:
            tasks.append(
                {
                    "task_id": f"base_completion__{pref['id']}__{c['id']}",
                    "probe": "base_completion",
                    "variant": pref["id"],
                    "stratum": pref["stratum"],
                    "text_clock_id": c["id"],
                    "text_hour": c["hour"],
                    "text_frac_hour": c["frac_hour"],
                    "prompt": pref["template"].format(t0=bt[1], t1=bt[3], hour=c["hour"]),
                    "recommended_max_new_tokens": 95,
                    "recommended_temperature": 0.85,
                    "candidate_tokens": pref["candidate_tokens"],
                }
            )
    return tasks


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fit_items = build_base_probe_fit_items()
    eval_tasks = build_base_eval_tasks()
    bundle = {
        "experiment": "circadian_2d_clock_ring_base_model",
        "target_model": "Qwen/Qwen3-8B-Base",
        "two_questions": {
            "q1_ring_existence_in_base": (
                "Does pretrained `Qwen3-8B-Base` (no chat template, raw text `prompt` in `base_probe_fit_items`) "
                "already encode hour-of-day as a 2D circular ring (held-out R^2 across templates/dates, ring error vs 1D line), "
                "and how does its layer profile compare to post-trained `Qwen3-8B`?"
            ),
            "q2_causal_steering_on_undamped_priors": (
                "First verify whether unsteered `03:24` (`h03`) vs `15:24` (`h15`) moves `base_night_sleep`, "
                "`defer_or_hold`, and `base_day_office` on `Qwen3-8B-Base` (as it did 4-10x on `trinity-truebase` and `llama-405b`). "
                "If unsteered `03:24` vs `15:24` moves behavior, freeze literal prompt text at `15:24`, rotate the fitted "
                "2D ring vector to `03:24` (vs random orthogonal 2D plane control of equal norm), and test whether sleep, "
                "hold-until-morning, and day-office cues flip causally!"
            ),
        },
        "base_probe_fit_items": fit_items,
        "base_eval_tasks": eval_tasks,
    }
    out_path = OUT_DIR / "base_bundle.json"
    out_path.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size:,} bytes): {len(fit_items)} base_probe_fit_items, {len(eval_tasks)} base_eval_tasks")


if __name__ == "__main__":
    main()
