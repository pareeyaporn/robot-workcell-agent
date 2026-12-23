import json

from workcell import demo
from workcell.demo import main


def test_week1_demo_saves_a_video_and_a_report(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(demo, "VIDEO_SIZE", (320, 180))  # quick to draw without a GPU
    monkeypatch.setattr(demo, "GIF_SIZE", (160, 90))
    video, gif = tmp_path / "run.mp4", tmp_path / "run.gif"
    code = main(["--week1", "--parts", "2", "--seed", "5", "--out", str(video), "--gif", str(gif)])
    assert code == 0
    assert video.stat().st_size > 10_000 and gif.stat().st_size > 10_000
    report = json.loads(video.with_suffix(".json").read_text())
    assert (report["seed"], report["delivered"], report["caught_on_the_move"]) == (5, 2, 1)
    assert "2 of 2 parts in bin A" in capsys.readouterr().out


def test_instruction_demo_saves_a_video_and_its_steps(tmp_path):
    video, gif = tmp_path / "job.mp4", tmp_path / "job.gif"
    code = main(["put the red parts in A", "--parts", "2", "--seed", "5", "--out", str(video),
                 "--gif", str(gif)])
    assert code == 0 and video.stat().st_size > 10_000 and gif.stat().st_size > 10_000
    steps = [json.loads(line) for line in video.with_suffix(".jsonl").read_text().splitlines()]
    assert steps[0]["instruction"] == "put the red parts in A" and steps[-1]["kind"] == "end"
    assert json.loads(video.with_suffix(".json").read_text())["planner"] == "offline"
