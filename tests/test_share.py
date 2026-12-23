import json

import imageio.v2 as imageio
import pytest

from workcell import share
from workcell.recording import SceneSettings


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    folder = tmp_path_factory.mktemp("share")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(share, "LABELS", {"wrist": "Wrist"})  # one small view, for speed
        share.record("put the red parts in A", SceneSettings(seed=5, n_parts=2, belt=False),
                     folder / "job", ("look", "actually, put those in B"))
        index = share.share([folder / "job"], folder / "page", workers=1)
    script = (folder / "page" / "data.js").read_text()
    return index, json.loads(script.removeprefix("const DATA = ").removesuffix(";\n"))


def test_page_has_everything_it_needs(page):
    index, data = page
    html = index.read_text()
    for name in ("style.css", "data.js", "replay.js"):
        assert name in html and (index.parent / name).exists()
    job = data["jobs"][0]
    video = imageio.get_reader(index.parent / job["folder"] / "wrist.mp4")
    assert video.count_frames() == pytest.approx(job["seconds"] * share.FPS, abs=2)
    for step in job["steps"]:
        assert not step["image"] or (index.parent / job["folder"] / step["image"]).exists()


def test_page_tells_the_job_in_order(page):
    job = page[1]["jobs"][0]
    times = [moment["time"] for moment in job["moments"]]
    assert times == sorted(times) and 0 <= times[0] and times[-1] <= job["seconds"]
    assert job["changes"] == ["actually, put those in B"]
    assert any(step["kind"] == "change" for step in job["steps"])
    assert len(job["moments"][-1]["steps"]) == len(job["steps"])


def test_page_holds_no_private_paths(page):
    index = page[0]
    for file in ("data.js", "index.html", "replay.js"):
        text = (index.parent / file).read_text()
        assert "/Users/" not in text and str(index.parent.parent) not in text


def test_a_job_without_motion_cannot_be_shared(tmp_path):
    (tmp_path / "old").mkdir()
    with pytest.raises(SystemExit):
        share.main(["old", "--from", str(tmp_path), "--out", str(tmp_path / "page")])
    assert not (tmp_path / "page").exists()
