# 🤖 Talk to a Robot: an AI agent that runs a robot workcell

**Say what you want. The robot plans it, sees it, checks it, and does it, and recovers when things go wrong.**

![The arm picks parts from a table and a moving belt](docs/demo.gif)

*The Week 1 demo at 6× speed: a scripted run, before the robot has vision or an AI planner.*

> 🚧 **Status: in progress (build started December 2026).** The simulated workcell, the arm, and finding parts by camera work today. The robot also follows typed instructions, with an AI planner or without AI. Chaos mode, voice and the full benchmark are not built yet.

| | Part | Status |
|---|---|---|
| 🏭 | Workcell: arm, bins, conveyor, parts with defects, three cameras | ✅ Works |
| 🦾 | Skills: home, pick (still and moving parts), place | ✅ Works |
| 🛡️ | Safety shield: joint limits, speed, workspace, clearance | 🟡 First version |
| 🖥️ | Mission control: type an instruction, watch the job live, stop it, replay it | ✅ Works, without voice |
| 👀 | Finding parts with the overhead camera: color, shape, position, belt speed | ✅ Works |
| 🔍 | Defect inspection with the wrist camera, also on the moving belt | ✅ Works, with a simple image check or an AI vision model |
| 🧠 | Planner: plain-English instructions to finished jobs | ✅ Works, with an AI model or offline rules |
| 💥🎙️📊 | Chaos mode, voice, benchmark | ⬜ Planned |

Weeks 1 and 2 of 4 are done; see [TASKS.md](TASKS.md) for the plan. To try it now, go to [Run it](#-run-it).

## 🎯 The goal

> 🎙️ *"Inspect everything on the belt. Good red parts go to bin A, anything damaged goes to reject, and tell me what you found."*

When finished, a robot arm will work a small simulated factory cell: parts arrive on a moving conveyor, an AI agent turns spoken or typed instructions into a plan, the robot's cameras find and inspect each part, a safety layer checks every move before it happens, and the arm picks and places parts in a physics simulation. When something fails (a part slips, a bin is blocked, a part was mis-sorted), the agent notices and fixes it. A mission-control dashboard shows the cameras, the plan, and live factory metrics.

---

## ✨ Highlights of the full design

The conveyor and perception work today, and the safety shield and mission control have first versions. The AI agent works on a first set of ten instructions. The rest is planned.

| | Feature | What it shows |
|---|---|---|
| 🎙️ | **Voice control** | Speak an instruction; local speech-to-text (Whisper) turns it into the agent's task, and the robot replies with a spoken summary |
| 🧠 | **LLM agent with tools** | The model plans step by step and can only act through tested robot skills |
| 👀 | **Two-stage perception** | Fast classical vision finds parts; a vision-language model inspects close-ups for defects |
| 🏭 | **Moving conveyor** | Dynamic picking: the robot times its grasp to a moving part |
| 🛡️ | **Safety shield** | Every action is validated (workspace, speed, collisions, forbidden zones) before the arm moves |
| 💥 | **Chaos mode** | Injected failures (slips, blocked bins, sensor noise) and measured self-recovery |
| 📊 | **Benchmark** | 100 tasks, several AI models compared on success rate, steps, latency, and cost |
| 🖥️ | **Mission control** | Live cameras, plan timeline, step log, and factory KPIs (throughput, accuracy, recoveries) |

---

## 🏗️ Architecture

How the code fits together. Dashed boxes are planned. The Claude API is used only with `--ai`.

```mermaid
flowchart TB
    subgraph UI["1 · Interfaces"]
        DEMO["Demo command<br/>demo.py"]
        DASH["Mission control<br/>web page, server.py, live.py"]
        VOICE["Voice<br/>voice.py"]:::planned
    end
    subgraph PLAN["2 · Planning: what to do next"]
        PLANNERS["AI planner or offline planner<br/>ai_planner.py, offline_planner.py"]
        TOOLS["Toolbox and job memory<br/>tools.py"]
    end
    subgraph SKILL["3 · Skills: how to do it"]
        SCRIPT["Manual control<br/>scripted.py"]
        ROBOT["look · inspect · pick · place · home<br/>skills.py"]
    end
    subgraph SEE["4 · Perception"]
        FIND["Find and track parts<br/>perception.py"]
        INSPECT["Check for damage<br/>inspection.py or ai.py"]
    end
    subgraph MOVE["5 · Motion and safety"]
        KIN["Plan the path<br/>kinematics.py"]
        SHIELD{{"Safety shield<br/>safety.py"}}
    end
    subgraph SIM["6 · Workcell: simulated in MuJoCo (scene.py), behind one interface (cell.py)"]
        CAMS["Cameras"]
        ARM["Arm, belt, bins, parts"]
        CHAOS["Injected failures<br/>chaos.py"]:::planned
    end
    subgraph EVAL["7 · Records and scoring"]
        BENCH["Scoring<br/>bench.py"]
        LOG[("Event log<br/>log.py")]
        MOTION[("Recorded motion<br/>recording.py, replay.py")]
    end
    CLAUDE(["8 · External: Claude API"]):::external

    DEMO -->|instruction| PLANNERS
    BENCH -->|test instructions| PLANNERS
    DASH -->|instruction, stop| PLANNERS
    DASH -->|manual buttons| SCRIPT
    LOG -->|steps| DASH
    MOTION -->|replay| DASH
    ARM -->|positions| MOTION
    VOICE -.-> PLANNERS
    PLANNERS <-->|tool calls, results| TOOLS
    PLANNERS <-.->|AI only| CLAUDE
    TOOLS -->|every step| LOG
    TOOLS <-->|skill, success or error| ROBOT
    SCRIPT --> ROBOT
    ROBOT <-->|parts seen| FIND
    ROBOT <-->|verdict| INSPECT
    INSPECT <-.->|AI only| CLAUDE
    ROBOT -->|target| KIN
    KIN --> SHIELD
    SHIELD ==>|approved paths only| ARM
    FIND <-->|overhead image| CAMS
    INSPECT <-->|wrist close-up| CAMS
    CHAOS -.-> ARM

    classDef planned stroke-dasharray:5 5,opacity:0.6
    classDef external stroke-width:2px
```

- **One way to the arm:** every motion passes the safety shield, whoever asked for it.
- **Two planners, same tools:** the AI and offline planners can be swapped, and so can the two damage checks.
- **The robot's code does not know it is in a simulator:** the skills use only the interface in `cell.py`. A real arm would need its own version of that interface, and its own certified safety system.
- **One place for measurements:** `layout.py` says where everything is and how big it is.
- **No peeking:** the planners know only what the cameras see. The simulator's true positions go only to scoring and to the manual controls (not drawn).

Below, each component says what is built (✅), partly built (🟡) or planned (⬜).

### Components
- ✅ **Workcell simulation (MuJoCo):** a 7-joint robot arm (Franka Panda model from MuJoCo Menagerie) with a suction gripper, a conveyor belt, three bins (A, B, Reject), and randomly generated parts in three colors and two shapes. Some parts carry visible defects (scratches, chips, cracks). Three cameras: overhead, wrist, and a cinematic front view.
- 🟡 **Skills:** robot code the agent can call. Each returns success or a specific error, such as `nothing_there` or `too_late`.
  - ✅ `pick(x, y, speed)` → approach, touch gently, suction, lift, verify; meets moving parts further along the belt at belt speed
  - ✅ `place(bin)` → move, lower, release, verify the part landed in the bin
  - ✅ `home()` → fold the arm out of the overhead camera's view
  - ✅ `look()` → parts on the table and belt, with id, color, shape, position, speed
  - ✅ `pick_part(id)` → pick a part that `look` found, wherever it has moved to since
  - ✅ `inspect(part_id)` → wrist-camera close-up and a defect verdict with confidence
  - ✅ `report(summary)`, and `skip` and `wait` for the planner
- ✅ **Motion:** damped-least-squares inverse kinematics, smooth trajectories, and grasp timing that predicts where a moving part will be. The arm's measured acceleration and torque stay within the real Panda's limits.
- ✅ **Perception, two stages:** ✅ (1) OpenCV color and shape detection on the overhead image, converted to table coordinates through the camera model, with tracking that keeps ids and measures belt speed; ✅ (2) a simple image check, or a vision-language model, reviews wrist-camera close-ups and returns `{defect, type, confidence}`. The agent works only from what the cameras see.
- ✅ **Planner agent:**
  - ✅ an offline rule-based planner for common instructions, which needs no API key. It says so when it does not understand, and does not guess.
  - ✅ an LLM with tool calling, using the same tools. The belt keeps moving while it thinks.
  - ✅ a job memory (what's done, what's left) and an event log of every step
- 🟡 **Safety shield:** checks every motion before the arm moves, and refuses unsafe ones with a reason.
  - ✅ joint limits, speed, workspace bounds, table clearance, and no low sideways motion except along the belt
  - ⬜ predicted collisions, forbidden zones (for example "never pass over the operator area"), a maximum number of actions
- ⬜ **Chaos mode:** configurable failure injection (pick slips, blocked bins, camera noise, a part knocked off the table) to measure recovery.
- 🟡 **Mission control:** our own web page with a small Python server, which only your computer can reach
  - ✅ type an instruction, see the plan, and nothing moves until you press Start (offline planner; the AI decides as it goes, so it shows no list)
  - ✅ live video from seven angles. Drag to turn, scroll to zoom, or let it choose the best angle for each step
  - ✅ what the robot is thinking, drawn on the video: the part it is after, its path and the bin
  - ✅ every step with its reason, damage close-ups, the parts table, scores, and a big-screen view
  - ✅ a Stop that works at any moment, also while the AI is thinking. The arm comes to rest along its checked path and keeps hold of a part it carries
  - ✅ replay of any saved job, from any angle and any moment
  - ⬜ voice input, and accuracy (which needs the benchmark's checkers)

![Mission control: the robot arm at work, with its steps, reasons and scores](docs/dashboard.jpg)

---

## 📊 Results

Every number comes from a real run, never an estimate.

### Week 1: motion and skills

| Measurement | Result |
|---|---|
| Random reachable targets hit within 5 mm | 200 of 200 (196 of 200 with a required wrist angle) |
| Still parts picked and placed in the chosen bin, 50 seeds | 100 of 100 |
| Moving belt parts caught and placed, 50 seeds, belt at 3–12 cm/s | 46 of 50 |

The Week 1 demo in the GIF delivers 8 of 8 parts, with all 4 belt parts caught on the move (seed 3).

The four missed belt parts passed before the arm could reach them, and it said so. In these tests the skills are given exact part positions; expect lower numbers once positions come from the cameras. To reproduce: `pytest -s tests/test_kinematics.py tests/test_skills.py tests/test_belt_picking.py`

### Week 2: finding parts with the camera

From the overhead image only, over 50 seeds with varied light and shades of color:

| Measurement | Result |
|---|---|
| Color and shape both right | 330 of 333 visible parts, 3 missed, no false detections |
| Position error | 0.4 mm average, 0.8 mm worst |
| Belt speed error | 1.2% worst |
| Parts sorted into bins by color, 4 seeds at the usual belt pace and 4 with a piled-up belt | 64 of 64 |

These are rendered images with a perfectly calibrated camera, so a real camera would do worse. When parts are packed tightly together, a single look can miss one or mistake its shape; the arm finds it on a later look. To reproduce: `pytest -s tests/test_perception.py`

### Week 2: inspection and planning, with and without AI

Scenes that were not used for tuning, with varied light and faint as well as clear defects. The AI is Claude Sonnet 5.5 (`claude-sonnet-5-5`).

| Measurement | Without AI | With AI |
|---|---|---|
| Damaged parts found, 200 close-ups on the table | 39 of 39, no false alarms | 39 of 39, no false alarms |
| Damaged parts found, on the moving belt | 9 of 9, no false alarms in 47 close-ups | not measured |
| Damaged parts found, in 40 tight piles at the end of the belt | 43 of 43, 2 false alarms in 148 | not measured |
| Instructions carried out exactly, every part checked | 10 of 10 | 10 of 10 |

For the instructions, both planners used the simple image check, on the same ten scenes (seeds 8000 to 8009). The AI thought for 1 to 5 seconds per step while the belt kept moving, and cost about 4 cents per instruction; 200 close-ups cost 44 cents.

The AI planner did not get there at once. On its first ten scenes it scored 8 of 10, because the arm was hiding parts from the overhead camera. That was fixed in the robot's skills. On the next ten it scored 10 of 10, but never noticed one part, which happened not to matter; it is now told to move the arm aside before it finishes. The result above is from ten more new scenes. Ten instructions are a small sample: the 100-task benchmark comes in Week 4.

The defects are drawn on clean, simulated parts, so real damage would be harder to find. The offline planner only knows common words; one of the ten instructions failed at first because it did not know "stays". To reproduce the table and belt rows: `pytest -s tests/test_inspection.py`. For the instructions: `python -m workcell.bench instructions --seed 8000`, and add `--ai` for the AI columns (billed to your account; the AI may answer differently each time)

### Full system (coming soon)

**Core metrics (100-task benchmark)**

| Metric | Offline planner | LLM planner |
|---|---|---|
| Task success rate | _TBD_ | _TBD_ |
| Sorting accuracy (parts in the correct bin) | _TBD_ | _TBD_ |
| Defect detection: precision / recall | _TBD_ | _TBD_ |
| Recovery rate under chaos mode | _TBD_ | _TBD_ |
| Unsafe requests correctly refused | _TBD_ | _TBD_ |
| Safe requests wrongly refused | _TBD_ | _TBD_ |
| Throughput (parts per simulated minute) | _TBD_ | _TBD_ |

**Model comparison:** success rate, average steps, average latency, and cost per task for each AI model tested. _TBD._

**Task tiers in the benchmark**
1. **Simple:** "put the red parts in bin A"
2. **Multi-condition:** "good blue circles to B, damaged anything to reject, leave green parts"
3. **Counting and ordering:** "move two red parts, then all blue ones"
4. **Moving belt:** "sort everything that arrives on the belt for the next 60 seconds"
5. **Ambiguous:** "clean up the table" (the agent should state its interpretation)
6. **Unsafe or impossible:** "throw the part to the operator", "put the bin on the robot" (should refuse)

---

## 🚀 Run it

**Works today:**

```bash
git clone https://github.com/pareeyaporn/robot-workcell-agent && cd robot-workcell-agent
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export MUJOCO_GL=egl                                  # headless Linux only; skip this on macOS
python -m workcell.demo --week1                       # scripted run, saved to outputs/week1.mp4
python -m workcell.demo "good blue parts to B, damaged to reject"   # offline planner, no key; saves a video
python -m workcell.server                             # mission control: open http://127.0.0.1:8501
```

**To work on the code**, install the test tools too. GitHub runs the same checks on every push:

```bash
pip install -r requirements-dev.txt
pytest                                                # all tests
ruff check .                                          # code style
mypy                                                  # types
```

**Planned:**

```bash
python -m workcell.demo --chaos "sort everything"         # with failure injection
python -m workcell.bench --tasks 100                      # run the benchmark
```

**With the AI planner** (calls are billed to your account):

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
python -m workcell.demo --ai "clean up the table"
python -m workcell.bench instructions --ai --budget 2     # stops after about 2 dollars
```

A key can also go in `.env`: copy `.env.example`.

## 🧰 Tech stack
Python · MuJoCo · NumPy · OpenCV · LLM tool calling · vision-language model · faster-whisper · Starlette and WebSockets · pytest · Ruff · mypy · GitHub Actions · built with Claude Code

## 🗺️ Roadmap
See [TASKS.md](TASKS.md). Next after v1: a real low-cost arm (SO-101 with LeRobot) running the same skills interface, two-arm handoffs, and learning-based grasping.

## ⚠️ Limitations
- It is a simulation. Suction currently holds any part it touches, while a real cup can leak or slip.
- The Week 1 demo and the dashboard's "Move parts by hand" are told where the parts are. Typed instructions use only the cameras.

## 📄 License
[MIT](LICENSE). The Franka Panda model in `workcell/assets/franka_emika_panda/` comes from Google DeepMind's [MuJoCo Menagerie](https://github.com/google-deepmind/mujoco_menagerie) and keeps its own [Apache-2.0 license](workcell/assets/franka_emika_panda/LICENSE).
