# Benchmarks

Produced by `python -m cuaboss.bench` (use `--only <scenario>` to run one at a time).

**What this measures.** The runtime's own overhead and failure handling against a *simulated* notes app
(`cuaboss/mock.py`): 50 ms render delay, 10 ms per OS action, 10 ms per capture, scripted model with 50 ms per call.
**What it does not measure.** A real OS, a real accessibility tree, OCR or OmniParser accuracy, or real model latency
(real calls take seconds, so the llm_calls column matters far more than these timings suggest). Task success of a real
model on real apps is untested.

The baseline replays what the original server asked of a model: one model round trip per action, a fixed 0.4 s wait,
a full screenshot after every action, coordinates only, no postconditions. "runtime" is plan once, run steps with
postconditions, verify each milestone with the reasoning model. "final verify only" verifies just the end result.
Task success is judged from the mock's real state (the right notes exist, no duplicates), not from the agent's claim.
Scenario sizes: 8 notes for clean, flaky and dialog; 20 for long horizon and restart (each note is 5-7 actions).

| scenario | variant | ok | elapsed_s | actions | llm_calls | failures | recoveries | replans | action_p50_ms | action_p95_ms | screenshot_p50_ms | settle_p50_ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| clean | baseline | True | 26.5 | 56 | 56 | 0 | 0 | 0 | 410.16 | 410.23 | 12.69 |  |
| clean | runtime | True | 10.26 | 40 | 10 | 0 | 0 | 0 | 168.68 | 337.42 | 1.21 | 133.81 |
| clean | runtime, final verify only | True | 9.57 | 40 | 2 | 0 | 0 | 0 | 168.8 | 338.17 | 1.07 | 133.87 |
| flaky clicks (15% dropped) | baseline | False | 26.55 | 56 | 56 | 0 | 0 | 0 | 410.14 | 410.48 | 13.2 |  |
| flaky clicks (15% dropped) | runtime | True | 20.75 | 47 | 11 | 7 | 6 | 0 | 168.9 | 1442.39 | 1.03 | 133.9 |
| flaky clicks (15% dropped) | runtime, final verify only | True | 20.1 | 47 | 3 | 7 | 6 | 0 | 178.22 | 1443.89 | 1.02 | 133.8 |
| blocking dialog mid-task | baseline | False | 26.49 | 56 | 56 | 0 | 0 | 0 | 410.14 | 410.23 | 12.58 |  |
| blocking dialog mid-task | runtime | True | 10.73 | 43 | 11 | 2 | 1 | 0 | 169.13 | 339.41 | 1.06 | 134.01 |
| blocking dialog mid-task | runtime, final verify only | True | 9.99 | 43 | 3 | 2 | 1 | 0 | 168.49 | 337.92 | 1.1 | 133.87 |
| long horizon (20 notes) | baseline | True | 66.25 | 140 | 140 | 0 | 0 | 0 | 410.15 | 410.22 | 12.65 |  |
| long horizon (20 notes) | runtime | True | 25.46 | 100 | 22 | 0 | 0 | 0 | 168.87 | 338.21 | 1.15 | 133.98 |
| long horizon (20 notes) | runtime, final verify only | True | 23.73 | 100 | 2 | 0 | 0 | 0 | 168.79 | 338.27 | 1.03 | 133.94 |
| crash + restart recovery (20 notes) | runtime | True | 25.42 | 100 | 0 | 0 | 1 | 0 |  |  |  |  |

Task success: baseline 2/4, runtime 9/9.

Reading the table
- `actions` for the baseline counts model-driven actions. For the runtime it counts every executed action including retries.
- Action p50 is 410 ms baseline (the fixed wait) versus about 169 ms (adaptive settle, 134 ms of it is the minimum wait plus two stable frames). It would be slower on a real UI that takes longer to render, and the settle can end early on a screen that stays blank while loading; postconditions are what catch that.
- Screenshot p50 drops from about 13 ms to about 1 ms because the frame captured by settle is reused. On a real display the capture cost is higher, so the saving is larger.
- p95 action latency of about 1.4 s in the flaky row is a retry's backoff plus a postcondition timeout.
- Flaky clicks: the baseline silently ends up with missing notes (dropped clicks are never noticed). The runtime noticed 7 failures and recovered from 6 (one failure was part of a retry already counted).
- The blocking-dialog scenario needs the diagnosis step (reasoning tier) to find and dismiss the dialog.
- Crash scenario: the "process" dies mid-task, a fresh runtime on the same SQLite file resumes, no duplicated or missing notes. Its llm_calls column is 0 only because the harness does not aggregate across the two runtimes.
