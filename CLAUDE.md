# CLAUDE.md: robot-workcell-agent

Read TASKS.md first: it is the build plan, and its checkboxes are the source of truth for progress.

## Ground rules
- **Honest results only.** Every number in the README (success rate, steps, recovery) comes from running `tests/` or the evaluation script. Never estimate or round up.
- **The skills and planners use the cell only through `workcell/cell.py`**, never the simulator directly. A new need goes into that interface first.
- **The agent acts only through skills** (`look`, `inspect`, `pick`, `place`, `home`, `report`). Skills report real success or failure from the simulation.
- **Every action passes the safety shield** (`workcell/safety.py`) before the arm moves. Never add a code path that bypasses it.
- **Perception uses the camera image.** True simulator positions are allowed only in tests, in `workcell/bench.py` (to check results) and in `workcell/scripted.py` (demos and manual controls without an agent), never in the agent's inputs.
- **No API keys in code or commits.** Keys live in `.env` (gitignored). Everything must also run with the offline planner and no key.
- **Reproducible:** scenes take a `seed`; demos and evaluations record their seeds.
- Small commits with clear messages (`sim: add bins`, `skills: pick with suction check`). Run `pytest`, `ruff check .` and `mypy` before pushing.

## Layout
- `workcell/` the package:
  - cell: `layout` (all measurements), `cell` (the interface the skills use), `scene` (the MuJoCo version of it)
  - robot: `kinematics`, `safety`, `skills`, `perception` (find and track parts), `inspection` (check for damage)
  - planning: `tools` (toolbox, job memory, `run_job`), `offline_planner`, `ai_planner`, `ai` (model requests)
  - running it: `demo`, `live` (dashboard runner), `mission` (turns the event log into steps and scores), `scripted`, `bench`, `log`; `chaos` and `voice` are still to do
- `tests/` pytest
- `docs/` images, GIFs, notes
- `app.py` mission-control dashboard. Each live section (`st.fragment`) needs its own container, made at the top of every run: otherwise the page can go blank. Check changes in a real browser; the page tests cannot see that
- `docs/results/` benchmark outputs and charts (Week 4)

## Rendering
Set `MUJOCO_GL=egl` for offscreen rendering on headless Linux (CI does this). Leave it unset on macOS, where `egl` crashes MuJoCo on import.
