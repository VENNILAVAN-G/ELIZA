---
name: eliza-agent-loop
description: Use when writing the planner, step executor, tool registry, autonomy tier enforcement, PAUSED_FOR_HUMAN handling, panic stop, or the undo journal.
---

# ELIZA Agent Loop

## Loop
Plan -> Act -> Observe -> Verify. One plan per goal (T2 model); re-plan only after a failed verify. Prefer accessibility-tree or DOM text over screenshots.

## State machine
States: `PLANNED`, `RUNNING`, `PAUSED_FOR_HUMAN`, `FAILED`, `DONE`, `ABORTED`. Persist a checkpoint after every step so a crash resumes from the last verified step.

## Invariants
- Every step declares a tier (A0-A3) in the tool registry; the tier is enforced in code, not by prompt.
  - A0 read-only: auto.
  - A1 reversible local: auto, with an undo journal entry written first.
  - A2 external send/submit/install/execute: requires a payload-bound approval (see `eliza-security-invariants`).
  - A3 payments, proctored sessions, deletes outside the sandbox: hard-deny.
- CAPTCHA, 2FA/OTP, login prompts, UAC prompts and proctored boundaries move the task to `PAUSED_FOR_HUMAN`, notify the user, and resume only on human signal. Never solve or bypass them.
- Every step has an explicit postcondition checked in Verify; "no error" is not verification.
- Panic stop: a single call cancels all tasks, kills browser and automation process trees, and blocks new A1/A2 actions until cleared. Target: halts within a bounded time.
- Tool arguments never contain values tainted by untrusted data (see security skill).
- Heavy components (Playwright) start per task and shut down on idle; kill process trees on teardown.

## Verification
- Mocked: tier enforcement, deny list, checkpoint resume, pause/resume.
- Live: kill mid-task and resume; trigger panic during a running browser task and confirm no orphan processes.
