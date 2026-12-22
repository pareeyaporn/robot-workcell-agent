import importlib

import mujoco
import numpy as np
import pytest

MODULES = [
    "layout", "cell", "scene", "kinematics", "skills", "perception", "inspection", "tools",
    "offline_planner", "ai_planner", "ai", "live", "mission", "scripted", "demo",
    "safety", "chaos", "bench", "voice", "log",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(f"workcell.{name}")


def test_offscreen_rendering():
    """Rendering works on this machine: a red box shows up red at the image center."""
    model = mujoco.MjModel.from_xml_string(
        """
        <mujoco>
          <asset>
            <material name="matte_red" rgba="1 0 0 1" specular="0"/>
          </asset>
          <worldbody>
            <light pos="0 0 2"/>
            <geom type="box" size=".1 .1 .1" material="matte_red"/>
            <camera name="top" pos="0 0 1"/>
          </worldbody>
        </mujoco>
        """
    )
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    with mujoco.Renderer(model, height=120, width=160) as renderer:
        renderer.update_scene(data, camera="top")
        image = renderer.render()
    assert image.shape == (120, 160, 3)
    red, green, blue = image[60, 80].astype(np.int32)
    assert red > 100 and red > 3 * max(green, blue)
