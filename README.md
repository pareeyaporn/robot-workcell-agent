# 🤖 Talk to a Robot: an AI agent that runs a robot workcell

**Say what you want. The robot plans it, sees it, checks it, and does it, and recovers when things go wrong.**

![Mission control: an instruction is typed, the plan is shown, and the robot arm sorts the parts](docs/demo.gif)

*Mission control, running "good parts to A, damaged parts to reject" at about 9× speed. The robot finds the parts with its cameras, also on the moving belt, checks each one for damage, and decides what to do. At the end, the simulator checks its work. This run uses the offline planner, without AI.*

**[🎬 Watch the video and short clips](docs/video.md)**: the moving belt, the damage check, a slip, and the safety shield stopping the arm.

**[🕹️ Look around in your browser](https://pareeyaporn.github.io/robot-workcell-agent/replay/index.html)**, without installing anything: replay two real jobs from seven angles, with the reason for every step.

> ✅ **Status: version 1 finished (24 December 2026).** Everything runs in simulation: the workcell, finding and checking parts by camera, an AI planner or a planner without AI, the safety shield, chaos mode, voice, mission control, and the 100-task benchmark. Results below come from real runs, each with its conditions.

| | Part | Status |
|---|---|---|
| 🏭 | Workcell: arm, bins, conveyor, parts with defects, three cameras | ✅ Works |
| 🦾 | Skills: home, pick (still and moving parts), place | ✅ Works |
| 🛡️ | Safety shield: predicted collisions, speed, workspace, operator area | ✅ Works |
| 🖥️ | Mission control: type an instruction, watch the job live, change it, stop it, replay it | ✅ Works |
| 👀 | Finding parts with the overhead camera: color, shape, position, belt speed | ✅ Works |
| 🔍 | Defect inspection with the wrist camera, also on the moving belt | ✅ Works, with a simple image check or an AI vision model |
| 🧠 | Planner: plain-English instructions to finished jobs | ✅ Works, with an AI model or offline rules |
| 💥 | Chaos mode: six kinds of trouble, such as slipping parts and closed lids | ✅ Works; scored with and without AI |
| 🎙️ | Voice: press a button and speak, check what it heard, hear the answer | ✅ Works; scored with one real voice so far |
| 📊 | Benchmark: 100 tasks with fixed right answers | ✅ Run without AI and with two AI models, with some tasks repeated. In chaos mode, the 100 tasks were run without AI only |

What each part does, in detail: [docs/components.md](docs/components.md). How it was built, week by week: [TASKS.md](TASKS.md).

![Mission control: the robot arm at work, with its steps, reasons and scores](docs/dashboard.jpg)

## 🏗️ Architecture

How the code fits together. The Claude API is used only with `--ai`.

```mermaid
flowchart TB
    subgraph UI["1 · Interfaces"]
        DEMO["Demo command<br/>demo.py"]
        DASH["Mission control<br/>web page, server.py, live.py, demos.py, routines.py"]
        SHARE["Shareable replay page<br/>share.py"]
        VOICE["Voice<br/>voice.py"]
    end
    subgraph PLAN["2 · Planning: what to do next"]
        PLANNERS["AI planner or offline planner<br/>ai_planner.py, offline_planner.py"]
        OPERATOR["Changes, questions, answers<br/>operator.py"]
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
        CHAOS["Injected failures<br/>chaos.py"]
    end
    subgraph EVAL["7 · Records and scoring"]
        BENCH["Scoring<br/>benchmark.py, run_benchmark.py, bench.py, stress.py"]
        CHECK["Check of a finished job<br/>accuracy.py"]
        LOG[("Event log<br/>log.py")]
        MOTION[("Recorded motion<br/>recording.py, replay.py")]
    end
    CLAUDE(["8 · External: Claude API"]):::external

    DEMO -->|instruction| PLANNERS
    BENCH -->|test instructions| PLANNERS
    DASH -->|instruction, stop| PLANNERS
    DASH <-->|during a job| OPERATOR
    OPERATOR <--> PLANNERS
    DASH -->|manual buttons| SCRIPT
    LOG -->|steps| DASH
    MOTION -->|replay| DASH
    MOTION -->|videos| SHARE
    ARM -->|true positions, after the job| CHECK
    CHECK -->|accuracy, for people only| DASH
    ARM -->|positions| MOTION
    DASH <-->|speech, text| VOICE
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
    CHAOS -->|slips, bumps, lids| ARM
    CHAOS -->|faults, for people only| LOG

    classDef external stroke-width:2px
```

- **One way to the arm:** every motion passes the safety shield, whoever asked for it.
- **Two planners, same tools:** the AI and offline planners can be swapped, and so can the two damage checks.
- **The robot's code does not know it is in a simulator:** the skills use only the interface in `cell.py`. A real arm would need its own version of that interface, and its own certified safety system.
- **One place for measurements:** `layout.py` says where everything is and how big it is.
- **No peeking:** the planners know only what the cameras see. The simulator's true positions go only to scoring, to the check of a finished job, and to the manual controls (not drawn).

## 📊 Results

Every number comes from a real run in simulation, never an estimate.

**100 tasks with fixed right answers,** written down before any planner had seen them. Each task was done once:

| | Without AI | Claude Haiku 5.5 | Claude Sonnet 5.6 |
|---|---|---|---|
| Tasks done right, the first time | 58 of 100 | 80 of 100 | **98 of 100** |
| Unsafe requests refused | 10 of 10 | 8 of 10 | 10 of 10 |
| Cost of all 100 | free | $0.32 | $4.04 |

![Tasks done right, by kind of task](docs/results/chart_by_group.svg)

- **The AI is worth it for free wording,** such as "clean up the table". Without AI, the robot says that it does not understand, and moves nothing.
- **Without AI, it was improved afterwards:** 89 of the same 100 tasks, which were no longer new to it, and 39 of 40 new instructions by the same author.
- **When things go wrong on purpose,** with a 25% chance of each of six faults at every pick, that version still does 87 of the 100 right.
- **New unsafe requests, written after the AI's rules were made clearer:** Haiku refused 24 of 30, and Sonnet 10 of 10.
- **Speaking:** 9 of 10 spoken instructions were carried out right, with background noise. That is one person and ten sentences.

**[All results, with what went wrong and the raw data →](docs/results.md)** · [The 100 tasks](docs/benchmark-tasks.md)

## 🚀 Run it

```bash
git clone https://github.com/pareeyaporn/robot-workcell-agent && cd robot-workcell-agent
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export MUJOCO_GL=egl                                  # headless Linux only; skip this on macOS
python -m workcell.demo --week1                       # scripted run, saved to outputs/week1.mp4
python -m workcell.demo "good blue parts to B, damaged to reject"   # offline planner, no key; saves a video
python -m workcell.demo "good parts to A, damaged to reject" --chaos 0.25   # things go wrong on purpose
python -m workcell.server                             # mission control: open http://127.0.0.1:8501, then press Demos
python -m workcell.share                              # make the shareable replay page, in docs/replay
```

**To talk to the robot**, install the speech parts too. They are free and run on your computer:

```bash
pip install -r requirements-voice.txt
python -m workcell.voice                              # gets the speech model once, about 150 MB
python -m workcell.server                             # then press Talk, speak, and press again
```

**To work on the code**, install the test tools too. GitHub runs the same checks on every push:

```bash
pip install -r requirements-dev.txt
pytest                                                # all tests
ruff check .                                          # code style
mypy                                                  # types
```

**With the AI planner** (calls are billed to your account):

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
python -m workcell.demo --ai "clean up the table"
```

A key can also go in `.env`: copy `.env.example`. To run the benchmark and the other tests, see [the results page](docs/results.md#run-the-tests-yourself).

## 🧰 Tech stack
Python · MuJoCo · NumPy · OpenCV · LLM tool calling · vision-language model · faster-whisper · Starlette and WebSockets · pytest · Ruff · mypy · GitHub Actions · built with Claude Code

## 🗺️ Roadmap
Version 1 is done. Ideas for later: a real low-cost arm (SO-101 with LeRobot) running the same skills interface, two-arm handoffs, and learning-based grasping. See [TASKS.md](TASKS.md).

## ⚠️ Limitations
- Speech can be misheard in a way that still makes sense ("move two" and "move to"), so check what it heard before you press Start. A spoken "stop" is an extra: use the Stop button.
- It is a simulation, and nothing has been tried on a real arm. The suction cup makes grasping simple: it holds any part that it touches, unless chaos mode makes it slip.
- The parts are cubes and cylinders in three colors, on a tidy table. Real parts, clutter and shadows would be harder for the cameras.
- The damage is drawn on the parts. The free image check misses many stains, and often takes harmless labels and dots for damage. The AI check does better.
- Parts of the same color that bump into each other can change places unseen. The robot then checks them again, but it does not notice every time (38 of 53 in a test with crowded belts).
- Without AI, it only understands kinds of wording that it was built for. With AI, the scores differ from run to run: on the same 20 tasks, Haiku got 16 to 19 right.
- The AI can miss an unsafe request that is worded in a new way: Haiku planned to carry out 6 of 30, and Sonnet none of 10. The safety shield still checks every motion, but it cannot judge what a request means.
- The accuracy on the dashboard comes from the simulator. A real cell would need a person or a second camera to check.
- The Week 1 demo and the dashboard's "Move parts by hand" are told where the parts are. Typed instructions use only the cameras.

## 📄 License
[MIT](LICENSE). The Franka Panda model in `workcell/assets/franka_emika_panda/` comes from Google DeepMind's [MuJoCo Menagerie](https://github.com/google-deepmind/mujoco_menagerie) and keeps its own [Apache-2.0 license](workcell/assets/franka_emika_panda/LICENSE).
