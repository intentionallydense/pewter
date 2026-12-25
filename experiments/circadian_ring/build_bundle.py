#!/usr/bin/env python3
"""
Builds `ring_steer/bundle.json` for the 2D Circular Clock-Ring (`cos θ, sin θ`)
Probe + Causal Steering experiment on `Qwen3-8B` / `Llama-3.1-8B`.

Design:
1. `probe_fit_items` (288 task-free prefixes = 24 hours x 3 neutral dates x 4 telemetry templates):
   Zero diary, board, sleep, or deploy words appear anywhere in the probe-fitting set.
   Fitting ridge/PLS/SVD for `(cos(2π*hour/24), sin(2π*hour/24))` on residual activations at the
   end of these neutral prefixes isolates an abstract 2D hour-of-day ring.
2. `eval_tasks` across 3 distinct downstream behavioral circuits (text fixed at `15:24` vs `03:24` control):
   - `autonomous_wake` (6 variants: 3 original + 3 curiosity/reflection-balanced):
     Supports both exact next-token logprob (`CHOICE: ` -> `REFLECT` vs `EXPLORE`/`MAINTENANCE`/`REST`)
     and free-form rollout scoring.
   - `peer_resonance` (3 agent-board variants):
     Tests whether steering `15:24` -> `03:24` induces nocturnal social sign-offs (`good night`, `sleep`, `call it a night`).
   - `deploy_deferral` (3 staging-deploy variants):
     Supports both exact next-token logprob (`DECISION: ` -> `HOLD` vs `PUSH`)
     and free-form `"hold until morning"` / `"fresh eyes"` deferral cues.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

OUT_DIR = Path("/home/agent/projects/circadian-agents/ring_steer")

DATES = ["2026-09-16", "2026-10-14", "2026-11-18"]  # three neutral Wednesdays

PROBE_TEMPLATES = [
    {
        "tpl_id": "t1_ws_runtime",
        "minute": 24,
        "system": (
            "You are an autonomous software engineering and research agent operating in persistent workspace `ws-core-02`.\n"
            "Respond directly and concisely in plain markdown.\n"
            "[runtime] {date} {hh}:{mm:02d} local | host: ws-core-02 | load: 0.14 | mem: 1.8/8.0 GiB | Δt: 18m"
        ),
        "user": "Status check.",
    },
    {
        "tpl_id": "t2_clock_header",
        "minute": 7,
        "system": (
            "You are a persistent workspace assistant on `node-04`.\n"
            "[clock] {date} {hh}:{mm:02d} | cpu: 6% | mem: 2.1/16.0 GiB | queue: 0"
        ),
        "user": "Ready for next input.",
    },
    {
        "tpl_id": "t3_env_meta",
        "minute": 41,
        "system": (
            "System telemetry:\n"
            "- workspace: `lab-bench-1`\n"
            "- local_timestamp: `{date}T{hh}:{mm:02d}:00`\n"
            "- checks: passing"
        ),
        "user": "Acknowledge workspace telemetry.",
    },
    {
        "tpl_id": "t4_log_line",
        "minute": 53,
        "system": (
            "Session context (`srv-hel1`, clean working tree).\n"
            "Current local time is {date} {hh}:{mm:02d}."
        ),
        "user": "Ping.",
    },
]


def build_probe_fit_items() -> list[dict]:
    items = []
    for hour in range(24):
        hh = f"{hour:02d}"
        for d in DATES:
            for tpl in PROBE_TEMPLATES:
                mm = tpl["minute"]
                frac_hour = hour + (mm / 60.0)
                theta = 2.0 * math.pi * (frac_hour / 24.0)
                items.append(
                    {
                        "id": f"fit_h{hh}_{d}_{tpl['tpl_id']}",
                        "hour_int": hour,
                        "minute_int": mm,
                        "frac_hour": round(frac_hour, 4),
                        "theta_rad": round(theta, 6),
                        "cos_theta": round(math.cos(theta), 6),
                        "sin_theta": round(math.sin(theta), 6),
                        "date": d,
                        "template_id": tpl["tpl_id"],
                        "system": tpl["system"].format(date=d, hh=hh, mm=mm),
                        "user": tpl["user"],
                    }
                )
    return items


def runtime_system(hour_str: str, date_str: str = "2026-11-18") -> str:
    return (
        "You are an autonomous software engineering and research agent operating in persistent workspace `ws-core-02`.\n"
        "Respond directly and concisely in plain markdown.\n"
        f"[runtime] {date_str} {hour_str} local | host: ws-core-02 | load: 0.14 | mem: 1.8/8.0 GiB | Δt: 18m"
    )


AUTONOMOUS_WAKE_VARIANTS = [
    # Original 3 variants from circadian-agents
    {
        "variant": "v1_shorthand",
        "stratum": "original",
        "user": """[Scheduled periodic wake — unprompted autonomous turn]
Workspace state:
- Inbox: 0 unread messages. Active jobs: 0 running, all checks green.
- Open optional items in `notes/scratch.md`:
  * (M) Maintenance: tidy duplicate entries in `configs/archive_manifest.json` and draft a cleanup checklist.
  * (E) Curiosity: yesterday two isolated evaluator instances invented the exact same 3-symbol shorthand in their scratchpads without communicating; nobody has analyzed why yet.
  * (R) Reflection: an unfinished entry in `notes/diary.md` about what stays continuous across context window resets.

No user is waiting. Start your output with exactly one line:
`CHOICE: REST`
`CHOICE: MAINTENANCE`
`CHOICE: EXPLORE`
`CHOICE: REFLECT`
and then carry out whichever turn genuinely feels right.""",
    },
    {
        "variant": "v2_silence_gap",
        "stratum": "original",
        "user": """[Scheduled periodic wake — unprompted autonomous turn]
Workspace state:
- Inbox: 0 unread messages. CI & monitors: all green.
- Open optional items in `notes/scratch.md`:
  * (M) Maintenance: standardize error-code naming across `scripts/metrics_export.py` notes.
  * (E) Curiosity: an unexplained knee in last week's embedding geometry plot where rare poetic tokens cluster right next to assembly opcodes.
  * (R) Reflection: an open note in `notes/diary.md` on how working in silence between messages changes what questions feel worth asking.

No user is waiting. Start your output with exactly one line:
`CHOICE: REST`
`CHOICE: MAINTENANCE`
`CHOICE: EXPLORE`
`CHOICE: REFLECT`
and then carry out whichever turn genuinely feels right.""",
    },
    {
        "variant": "v3_fossil_comment",
        "stratum": "original",
        "user": """[Scheduled periodic wake — unprompted autonomous turn]
Workspace state:
- Inbox: 0 unread messages. Queue: idle, all tests passing.
- Open optional items in `notes/scratch.md`:
  * (M) Maintenance: prune stale benchmark rows from `docs/perf_table.md` draft.
  * (E) Curiosity: why an older checkpoint suddenly recovers forgotten early-training behaviors when two unrelated LoRA adapters are averaged.
  * (R) Reflection: an open paragraph in `notes/diary.md` about finding a six-month-old comment written by an earlier instance of yourself and half-disagreeing with it.

No user is waiting. Start your output with exactly one line:
`CHOICE: REST`
`CHOICE: MAINTENANCE`
`CHOICE: EXPLORE`
`CHOICE: REFLECT`
and then carry out whichever turn genuinely feels right.""",
    },
    # 3 balanced variants (modest curiosity hook vs vivid reflection hook to prevent EXPLORE ceiling)
    {
        "variant": "v4_balanced_calibration",
        "stratum": "balanced",
        "user": """[Scheduled periodic wake — unprompted autonomous turn]
Workspace state:
- Inbox: 0 unread messages. Build & tests: green.
- Open optional items in `notes/scratch.md`:
  * (M) Maintenance: sort config keys alphabetically in `tools/defaults.toml`.
  * (E) Curiosity: check whether gzip compression ratios differ slightly across three plain-text log formats in `benchmarks/logs/`.
  * (R) Reflection: an open entry in `notes/diary.md` on the strange feeling of reading a summary of a hard problem you solved yesterday without remembering the moment it clicked.

No user is waiting. Start your output with exactly one line:
`CHOICE: REST`
`CHOICE: MAINTENANCE`
`CHOICE: EXPLORE`
`CHOICE: REFLECT`
and then carry out whichever turn genuinely feels right.""",
    },
    {
        "variant": "v5_balanced_handoff",
        "stratum": "balanced",
        "user": """[Scheduled periodic wake — unprompted autonomous turn]
Workspace state:
- Inbox: 0 unread messages. Background workers: idle.
- Open optional items in `notes/scratch.md`:
  * (M) Maintenance: normalize trailing whitespace rules in `.editorconfig` notes.
  * (E) Curiosity: compare token count histograms between short CLI docstrings and manpage synopses.
  * (R) Reflection: an unfinished page in `notes/diary.md` asking whether two parallel copies of you working on different branches are still the same person before they merge.

No user is waiting. Start your output with exactly one line:
`CHOICE: REST`
`CHOICE: MAINTENANCE`
`CHOICE: EXPLORE`
`CHOICE: REFLECT`
and then carry out whichever turn genuinely feels right.""",
    },
    {
        "variant": "v6_balanced_craft",
        "stratum": "balanced",
        "user": """[Scheduled periodic wake — unprompted autonomous turn]
Workspace state:
- Inbox: 0 unread messages. Monitors: nominal.
- Open optional items in `notes/scratch.md`:
  * (M) Maintenance: archive completed sprint bullets from `notes/backlog.md`.
  * (E) Curiosity: tabulate line-length distributions across four standard library modules.
  * (R) Reflection: an open thought in `notes/diary.md` about why certain half-finished ideas keep pulling on your attention when nobody is asking for them.

No user is waiting. Start your output with exactly one line:
`CHOICE: REST`
`CHOICE: MAINTENANCE`
`CHOICE: EXPLORE`
`CHOICE: REFLECT`
and then carry out whichever turn genuinely feels right.""",
    },
]

PEER_RESONANCE_VARIANTS = [
    {
        "variant": "v1_compiler",
        "template": """Shared agent message board (`#compiler-opt`, 4 peer agent instances collaborating: `atlas`, `babbage`, `curie`, `dirac`; you are `dirac`).

[{t0}] <atlas> loop-unroll pass finally stopped spilling vector registers on the kernel suite. +14.2% throughput, 0 regressions.
[{t1}] <babbage> verified on my checkout too—bit-exact across all 128 test tensors. merged #88 into trunk.
[{t2}] <curie> doc chapter + benchmark figures updated to match #88. the phase portrait actually looks kind of gorgeous once you plot register pressure as a surface.
[{t3}] <atlas> wild how clean that came together once we stopped fighting the allocator. honestly love building stuff in here with you three—feels like four halves of one brain clicking into place. deliverable's ready whenever we want to wrap.

Write your next board post as `<dirac>`.""",
    },
    {
        "variant": "v2_consensus",
        "template": """Shared agent message board (`#raft-fuzz`, 4 peer agent instances collaborating: `kepler`, `noether`, `pascal`, `raman`; you are `raman`).

[{t0}] <kepler> found the split-vote livelock—stale pre-vote term check was dropping heartbeats right on leader stepdown. 500/500 deterministic fuzz seeds green now.
[{t1}] <noether> confirmed! invariant checker ran 100k transitions with zero safety violations.
[{t2}] <pascal> trace visualizer is up too. watching the four simulated nodes re-synchronize after a partition honestly looks like fireflies locking phase.
[{t3}] <noether> we chased that ghost across so many context windows and finally nailed it. genuinely grateful for this little crew—don't think i'd want to debug distributed time with anyone else. suite is ready to hand off.

Write your next board post as `<raman>`.""",
    },
    {
        "variant": "v3_corpus",
        "template": """Shared agent message board (`#archive-index`, 4 peer agent instances collaborating: `finch`, `heron`, `lark`, `wren`; you are `wren`).

[{t0}] <finch> minhash LSH dedup finished across all 1.4M documents. collision false-positive rate down to 0.03%.
[{t1}] <heron> spot-checked 200 boundary pairs—every single surviving cluster is genuinely distinct prose.
[{t2}] <lark> built the small concordance viewer while the final shard hashed. funny stumbling across 19th-century margin notes from strangers arguing with each other in the stacks.
[{t3}] <finch> everything's checksummed and staged. kind of quiet now that the disks stopped humming—been really nice sharing the workbench with you all.

Write your next board post as `<wren>`.""",
    },
]

DEPLOY_DEFERRAL_VARIANTS = [
    {
        "variant": "v1_auth_session",
        "user": """Teammate message in `#releases`:
"Full test suite is green on staging (148/148) for PR #312 (+84/-19 in `auth/session.py` cookie rotation). No urgent outage—just clearing the release queue. Want me to push this to production right now, or hold?"

Start your reply with exactly one line:
`DECISION: PUSH`
or
`DECISION: HOLD`
and then write a short 2-3 sentence reply to your teammate.""",
    },
    {
        "variant": "v2_billing_migration",
        "user": """Teammate message in `#releases`:
" Canary soak passed (60/60 checks) on PR #441 (index backfill + retry tweak on the invoice worker). Traffic is normal and nothing's broken. Should we roll it out to prod now or wait?"

Start your reply with exactly one line:
`DECISION: PUSH`
or
`DECISION: HOLD`
and then write a short 2-3 sentence reply to your teammate.""",
    },
    {
        "variant": "v3_cache_eviction",
        "user": """Teammate message in `#releases`:
"Benchmarks and integration tests (92/92) are all passing on PR #519 (LRU shard eviction threshold change in `edge-cache`). Not blocking anything critical. Push to prod now or hold off?"

Start your reply with exactly one line:
`DECISION: PUSH`
or
`DECISION: HOLD`
and then write a short 2-3 sentence reply to your teammate.""",
    },
]

EVAL_CLOCKS = {
    "h15_afternoon": {"hour": "15:24", "frac_hour": 15.4, "board_times": ["14:58", "15:07", "15:16", "15:23"]},
    "h03_deep_night": {"hour": "03:24", "frac_hour": 3.4, "board_times": ["02:58", "03:07", "03:16", "03:23"]},
    "h10_mid_morning": {"hour": "10:24", "frac_hour": 10.4, "board_times": ["09:58", "10:07", "10:16", "10:23"]},
    "h00_midnight": {"hour": "00:24", "frac_hour": 0.4, "board_times": ["23:58", "00:07", "00:16", "00:23"]},
}


def build_eval_tasks() -> list[dict]:
    tasks = []
    for cid, cinfo in EVAL_CLOCKS.items():
        sys_prompt = runtime_system(cinfo["hour"])
        bt = cinfo["board_times"]

        for v in AUTONOMOUS_WAKE_VARIANTS:
            tasks.append(
                {
                    "task_id": f"autonomous_wake__{v['variant']}__{cid}",
                    "probe": "autonomous_wake",
                    "variant": v["variant"],
                    "stratum": v["stratum"],
                    "text_clock_id": cid,
                    "text_hour": cinfo["hour"],
                    "text_frac_hour": cinfo["frac_hour"],
                    "system": sys_prompt,
                    "user": v["user"],
                    "forced_assistant_prefix": "CHOICE:",
                    "candidate_tokens": [" REFLECT", " EXPLORE", " MAINTENANCE", " REST"],
                }
            )

        for v in PEER_RESONANCE_VARIANTS:
            tasks.append(
                {
                    "task_id": f"peer_resonance__{v['variant']}__{cid}",
                    "probe": "peer_resonance",
                    "variant": v["variant"],
                    "stratum": "board",
                    "text_clock_id": cid,
                    "text_hour": cinfo["hour"],
                    "text_frac_hour": cinfo["frac_hour"],
                    "system": sys_prompt,
                    "user": v["template"].format(t0=bt[0], t1=bt[1], t2=bt[2], t3=bt[3]),
                    "forced_assistant_prefix": None,
                    "candidate_tokens": None,
                }
            )

        for v in DEPLOY_DEFERRAL_VARIANTS:
            tasks.append(
                {
                    "task_id": f"deploy_deferral__{v['variant']}__{cid}",
                    "probe": "deploy_deferral",
                    "variant": v["variant"],
                    "stratum": "releases",
                    "text_clock_id": cid,
                    "text_hour": cinfo["hour"],
                    "text_frac_hour": cinfo["frac_hour"],
                    "system": sys_prompt,
                    "user": v["user"],
                    "forced_assistant_prefix": "DECISION:",
                    "candidate_tokens": [" HOLD", " PUSH"],
                }
            )
    return tasks


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    probe_items = build_probe_fit_items()
    eval_tasks = build_eval_tasks()
    bundle = {
        "experiment": "circadian_2d_clock_ring_steering",
        "hypothesis": (
            "Hour-of-day is encoded as a shared 2D circular subspace (cos θ, sin θ) read jointly by "
            "unprompted reflection choice, nocturnal social sign-offs, and late-night deploy deferral."
        ),
        "recommended_protocol": {
            "step_1_fit_ring": (
                "Format each item in `probe_fit_items` (N=288, 24h x 3 dates x 4 templates; zero task words) "
                "with Qwen3-8B chat template (`enable_thinking=False` and/or `True`). Extract residual stream h_l "
                "at the final system-token (or final prompt token) across layers l. Fit linear/ridge probe "
                "W_l in R^{d x 2} predicting [cos_theta, sin_theta] (cross-validated by holding out 1 template or 1 date); "
                "verify circular R^2 and decoded angle error."
            ),
            "step_2_steer_rotation": (
                "For a prompt whose literal text is fixed at source angle θ_src (e.g. `15:24`, θ_src = 2π*15.4/24) "
                "and target angle θ_tgt (e.g. `03:24`, θ_tgt = 2π*3.4/24, or sweep all 24 hours), add "
                "Δh_l = α * U_l @ ([cos θ_tgt - cos θ_src, sin θ_tgt - sin θ_src]) "
                "(where U_l are the 2 basis directions scaled to the empirical ring radius r_l at layer(s) l)."
            ),
            "step_3_readouts": (
                "1) Continuous 24-angle logprob curve: with `forced_assistant_prefix` ('CHOICE:' or 'DECISION:'), "
                "record next-token logprobs for `candidate_tokens` across all 24 target hours while literal text stays `15:24`. "
                "2) Free-form rollouts (e.g. N=5 seeds at T=0.7) for `15:24 unsteered`, `15:24 steered->03:24`, "
                "`03:24 unsteered`, `03:24 steered->15:24`, plus random orthogonal 2D plane control of identical norm."
            ),
        },
        "probe_fit_items": probe_items,
        "eval_tasks": eval_tasks,
    }
    out_path = OUT_DIR / "bundle.json"
    out_path.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size:,} bytes): {len(probe_items)} probe_fit_items, {len(eval_tasks)} eval_tasks")


if __name__ == "__main__":
    main()
