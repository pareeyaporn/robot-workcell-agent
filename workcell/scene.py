"""The MuJoCo workcell: arm, table, bins, conveyor, parts and cameras (TASKS.md 1.2).

The simulated version of a `Cell` (cell.py). Its measurements are in layout.py.
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import mujoco
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from workcell.layout import (
    BELT_HALF_WIDTH,
    BELT_SPAWN_Y,
    BELT_TOP,
    BELT_X,
    BELT_Y,
    BIN_HALF_WIDTH,
    BIN_WALL,
    BIN_WALL_HEIGHT,
    BINS,
    COLORS,
    CUBE_HALF_WIDTH,
    CYLINDER_RADIUS,
    DEFECT_RATE,
    DEFECTS,
    FEEDER_Y,
    HARD_DEFECTS,
    HARMLESS_MARKS,
    HOME_QPOS,
    LID_HEIGHT,
    MARK_RADIUS,
    MARKS,
    MIN_PART_SPACING,
    OPERATOR_X,
    OPERATOR_Y,
    PART_HALF_HEIGHT,
    PART_MASS,
    PARTS_X,
    PARTS_Y,
    SHAPES,
    Bin,
    Numbers,
)

ARM_XML = Path(__file__).parent / "assets" / "franka_emika_panda" / "panda_nohand.xml"
DEFECT_THICKNESS = 0.0003
CONTROL_STEPS = 2  # physics steps per control update
N_JOINTS = 7
MAX_RENDERERS = 6  # one per image size: making one takes far longer than using it


@dataclass(frozen=True)
class Part:
    """What was generated. Ground truth: for tests and benchmark checkers only."""

    name: str
    color: str
    shape: str
    defect: str | None
    on_belt: bool
    spawn_time: float  # seconds after reset; 0 for table parts
    mark: str | None = None  # in harder scenes: the damage, or a harmless mark


class Workcell:
    """A simulated workcell. Call `reset` to generate a scene, then `step` and `render`.

    Names starting with `truth_` read true simulator state. They exist for tests and
    benchmark checkers, and must never feed the agent.
    """

    def __init__(self, seed: int = 0, n_parts: int = 6, belt: bool = True, **kwargs: Any) -> None:
        self._renderers: dict[tuple[int, int], mujoco.Renderer] = {}
        self.reset(seed, n_parts, belt, **kwargs)

    def reset(
        self,
        seed: int,
        n_parts: int = 6,
        belt: bool = True,
        belt_speed: float = 0.05,
        spawn_interval: float = 15.0,
        varied: bool = False,
        harder: bool = False,
    ) -> None:
        """Generate a new scene. The same arguments always give the same scene.

        With `belt=True`, half of the parts (rounded up) arrive on the belt, one every
        `spawn_interval` seconds. Otherwise all parts start on the table.

        `varied=True` makes the scene harder to see: random light strength, direction and
        warmth, a random shade for each part, and fainter, smaller defects. Which parts
        there are, and which are damaged, stays the same.

        `harder=True` replaces the damage: a third of the parts have a stain or a dent, and
        another third have a harmless mark, a printed label or an inspector's yellow dot.
        """
        if n_parts < 0:
            raise ValueError("n_parts must not be negative")
        if belt_speed < 0:
            raise ValueError("belt_speed must not be negative")
        if belt and n_parts and belt_speed * spawn_interval < MIN_PART_SPACING:
            raise ValueError(
                f"belt parts would overlap: belt_speed * spawn_interval must be at "
                f"least {MIN_PART_SPACING} m"
            )
        self.close()
        self.seed = seed
        self.belt_speed = belt_speed if belt else 0.0
        rng = np.random.default_rng(seed)

        n_belt = (n_parts + 1) // 2 if belt else 0
        self.truth_parts: dict[str, Part] = {}
        spec = _build_cell(with_belt=belt)
        table_xy = _sample_table_positions(rng, n_parts - n_belt)
        starts: dict[str, np.ndarray] = {}
        for i in range(n_parts):
            on_belt = i >= n_parts - n_belt
            order = i - (n_parts - n_belt)
            part = Part(
                name=f"part_{i}",
                color=str(rng.choice(list(COLORS))),
                shape=str(rng.choice(SHAPES)),
                defect=str(rng.choice(DEFECTS)) if rng.random() < DEFECT_RATE else None,
                on_belt=on_belt,
                spawn_time=order * spawn_interval if on_belt else 0.0,
            )
            if on_belt:
                x = BELT_X + rng.uniform(-0.02, 0.02)
                start = [x, BELT_SPAWN_Y, BELT_TOP + PART_HALF_HEIGHT]
            else:
                start = [*map(float, table_xy[i]), PART_HALF_HEIGHT]
            yaw = rng.uniform(-np.pi, np.pi)
            starts[part.name] = np.array([*start, np.cos(yaw / 2), 0, 0, np.sin(yaw / 2)])
            mark = part.defect
            if harder:
                chance = np.random.default_rng([seed, 3, i])
                mark = str(chance.choice(HARD_DEFECTS + HARMLESS_MARKS)) if (
                    chance.random() < 2 / 3) else None
                part = replace(part, defect=mark if mark in HARD_DEFECTS else None, mark=mark)
            _add_part(spec, part, mark, rng)
            self.truth_parts[part.name] = part

        if varied:
            _vary_appearance(spec, list(self.truth_parts), np.random.default_rng([seed, 1]))
            _fade_defects(spec, list(self.truth_parts), np.random.default_rng([seed, 2]))
        self.model = spec.compile()
        self.data = mujoco.MjData(self.model)
        self._starts = starts
        self._waiting = [p.name for p in self.truth_parts.values() if p.on_belt]
        self._attached: str | None = None
        self._cup_geom = self.model.geom("cup_lip").id
        self._part_of_geom = {
            self.model.geom(f"{name}_body").id: name for name in self.truth_parts
        }

        self.data.qpos[:7] = HOME_QPOS
        self.data.ctrl[:7] = HOME_QPOS
        for name, pose in starts.items():
            self.data.joint(f"{name}_free").qpos = pose
        self._update_belt()
        mujoco.mj_forward(self.model, self.data)

    def leave_in_operator_area(self, name: str) -> None:
        """Put a table part where a person works. For a demo of the safety shield."""
        self.data.joint(f"{name}_free").qpos[:2] = (OPERATOR_X[1] - 0.06, OPERATOR_Y[1] - 0.06)
        mujoco.mj_forward(self.model, self.data)

    # --- simulation -----------------------------------------------------------------

    @property
    def time(self) -> float:
        return float(self.data.time)

    def step(self, n: int = 1) -> None:
        """Advance the simulation by `n` physics steps."""
        for _ in range(n):
            self._update_belt()
            mujoco.mj_step(self.model, self.data)

    def run(self, seconds: float) -> None:
        """Advance the simulation by a duration."""
        self.step(round(seconds / self.model.opt.timestep))

    def _update_belt(self) -> None:
        # The belt surface always moves but never travels: its position is reset every
        # step, so friction carries parts along at belt speed.
        if self.belt_speed:
            belt = self.data.joint("belt_slide")
            belt.qpos, belt.qvel = 0.0, self.belt_speed
            slats = self.data.mocap_pos[self.model.body("belt_slats").mocapid[0]]
            slats[1] = (self.belt_speed * self.data.time) % SLAT_SPACING
        # Parts that have not arrived yet are held under the feeder.
        while self._waiting:
            name = self._waiting[0]
            if self.data.time + 1e-9 < self.truth_parts[name].spawn_time:
                break
            joint = self.data.joint(f"{name}_free")
            joint.qpos = self._starts[name]
            joint.qvel = 0.0
            joint.qvel[1] = self.belt_speed
            self._waiting.pop(0)
        for i, name in enumerate(self._waiting):
            joint = self.data.joint(f"{name}_free")
            joint.qpos = self._starts[name]
            joint.qpos[2] = -0.2 - 0.1 * i
            joint.qvel = 0.0

    def show(self, time: float, qpos: np.ndarray, lids: np.ndarray | None = None) -> None:
        """Put everything where it was at a moment, to watch a recording. Nothing moves."""
        self.data.qpos[:], self.data.time = qpos, time
        if lids is not None:
            self.data.mocap_pos[:] = lids
        if self.belt_speed:
            slats = self.data.mocap_pos[self.model.body("belt_slats").mocapid[0]]
            slats[1] = (self.belt_speed * time) % SLAT_SPACING
        mujoco.mj_forward(self.model, self.data)

    # --- arm ------------------------------------------------------------------------

    @property
    def control_period(self) -> float:
        return CONTROL_STEPS * self.model.opt.timestep

    def tick(self) -> None:
        """Advance the simulation by one control period."""
        self.step(CONTROL_STEPS)

    def joint_positions(self) -> np.ndarray:
        return self.data.qpos[:N_JOINTS].copy()

    def command_joints(self, target: np.ndarray) -> None:
        self.data.ctrl[:N_JOINTS] = target

    # --- suction --------------------------------------------------------------------

    @property
    def attached(self) -> bool:
        """Whether a part is held (a real cup reports this through its vacuum sensor)."""
        return self._attached is not None

    def suction_on(self) -> bool:
        """Turn suction on. Holds a part only if the cup lip is touching it."""
        if self._attached is None:
            name = self._touched_part()
            if name is not None:
                self._weld(name)
        return self.attached

    def suction_off(self) -> None:
        """Turn suction off and release any held part."""
        if self._attached is not None:
            self.data.eq_active[self.model.equality(f"{self._attached}_weld").id] = 0
            self._attached = None

    def _touched_part(self) -> str | None:
        """The part under the cup. If it touches two, the one that it covers most."""
        touched = set()
        for contact in self.data.contact[: self.data.ncon]:
            if self._cup_geom in contact.geom:
                other = contact.geom[0] + contact.geom[1] - self._cup_geom
                if other in self._part_of_geom:
                    touched.add(self._part_of_geom[int(other)])
        cup = self.data.body("suction_cup").xpos
        return min(sorted(touched), default=None, key=lambda name: float(
            np.linalg.norm((self.data.body(name).xpos - cup)[:2])))

    def _weld(self, name: str) -> None:
        # Hold the part in its current pose relative to the cup, so it does not jump.
        cup, part = self.data.body("suction_cup"), self.data.body(name)
        inverse = np.zeros(4)
        mujoco.mju_negQuat(inverse, cup.xquat)
        rel_pos, rel_quat = np.zeros(3), np.zeros(4)
        mujoco.mju_rotVecQuat(rel_pos, part.xpos - cup.xpos, inverse)
        mujoco.mju_mulQuat(rel_quat, inverse, part.xquat)
        weld = self.model.equality(f"{name}_weld").id
        # Weld data: anchor (3), relative position (3), relative quaternion (4), scale.
        self.model.eq_data[weld, 0:3] = 0.0
        self.model.eq_data[weld, 3:6] = rel_pos
        self.model.eq_data[weld, 6:10] = rel_quat
        self.data.eq_active[weld] = 1
        self._attached = name

    # --- bin sensors ----------------------------------------------------------------

    def bin_count(self, bin_name: str) -> int:
        """How many parts are in a bin, as a real bin's scale or light curtain would tell."""
        held = self._attached
        return sum(
            self.truth_bin_of(name) == bin_name for name in self.truth_parts if name != held
        )

    # --- cameras --------------------------------------------------------------------

    def render(
        self, camera: str | mujoco.MjvCamera = "front", width: int = 640, height: int = 480
    ) -> np.ndarray:
        """RGB image from the `overhead`, `wrist` or `front` camera, or from a free camera."""
        renderer = self._renderers.pop((width, height), None)
        if renderer is None:
            while len(self._renderers) >= MAX_RENDERERS:
                self._renderers.pop(next(iter(self._renderers))).close()
            renderer = mujoco.Renderer(self.model, height=height, width=width)
        self._renderers[width, height] = renderer  # the last one used goes to the end
        renderer.update_scene(self.data, camera=camera)
        return renderer.render()

    def camera_calibration(self, camera: str) -> tuple[np.ndarray, np.ndarray, float]:
        """Position, rotation matrix and vertical field of view (radians) of a camera.

        A real cell knows these from calibrating its cameras once.
        """
        view = self.data.camera(camera)
        fovy = np.radians(self.model.camera(camera).fovy[0])
        return view.xpos.copy(), view.xmat.reshape(3, 3).copy(), float(fovy)

    def close(self) -> None:
        """Free the renderers. Rendering again creates new ones."""
        while self._renderers:
            self._renderers.popitem()[1].close()

    # --- ground truth, for tests and benchmark checkers only ------------------------

    def truth_position(self, name: str) -> np.ndarray:
        return self.data.body(name).xpos.copy()

    def truth_bin_of(self, name: str) -> str | None:
        """The bin whose walls contain the part's center, if any."""
        x, y, z = self.truth_position(name)
        for bin_ in BINS.values():
            dx, dy = abs(x - bin_.center[0]), abs(y - bin_.center[1])
            if max(dx, dy) < BIN_HALF_WIDTH and 0 < z < BIN_WALL_HEIGHT:
                return bin_.name
        return None


# --- scene construction ---------------------------------------------------------------

SLAT_SPACING = 0.06

_BOX = mujoco.mjtGeom.mjGEOM_BOX
_CYLINDER = mujoco.mjtGeom.mjGEOM_CYLINDER


def _build_cell(with_belt: bool) -> mujoco.MjSpec:
    spec = mujoco.MjSpec.from_file(str(ARM_XML))
    spec.modelname = "workcell"
    for key in list(spec.keys):
        spec.delete(key)  # its size stops matching once parts are added
    for body in spec.bodies:
        if body.name != "world":
            body.gravcomp = 1.0  # as the real arm's controller does

    spec.visual.global_.offwidth, spec.visual.global_.offheight = 1920, 1080
    spec.visual.quality.shadowsize = 4096
    spec.visual.quality.offsamples = 8
    spec.visual.headlight.ambient = [0.35, 0.35, 0.35]
    spec.visual.headlight.diffuse = [0.25, 0.25, 0.25]
    spec.visual.headlight.specular = [0, 0, 0]

    _add_room(spec)
    for bin_ in BINS.values():
        _add_bin(spec, bin_)
    if with_belt:
        _add_belt(spec)
    _add_suction_cup(spec)

    world = spec.worldbody
    # Image "up" points toward the robot in both views, so labels read the same way.
    _add_camera(world, "overhead", (0.36, 0.0, 1.45), (0.36, 0.0, 0.0), (-1, 0, 0), 48)
    _add_camera(world, "front", (1.62, -0.92, 0.95), (0.26, 0.03, 0.22), (0, 0, 1), 42)
    return spec


def _material(spec: mujoco.MjSpec, name: str, rgba: Numbers, specular: float = 0.1,
              shininess: float = 0.1, reflectance: float = 0.0) -> str:
    spec.add_material(
        name=name, rgba=rgba, specular=specular, shininess=shininess, reflectance=reflectance
    )
    return name


def _visual(body: Any, **kwargs: Any) -> None:
    """A geom that is only seen: no contacts and no mass."""
    return body.add_geom(contype=0, conaffinity=0, mass=0, **kwargs)


def _add_room(spec: mujoco.MjSpec) -> None:
    world = spec.worldbody
    spec.add_texture(
        name="sky",
        type=mujoco.mjtTexture.mjTEXTURE_SKYBOX,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_GRADIENT,
        rgb1=[0.62, 0.68, 0.75],
        rgb2=[0.20, 0.23, 0.28],
        width=256,
        height=1536,
    )
    _material(spec, "floor", (0.32, 0.34, 0.37, 1))
    _material(spec, "table", (0.72, 0.71, 0.68, 1), specular=0.05)
    _material(spec, "steel", (0.55, 0.57, 0.60, 1), specular=0.7, shininess=0.6)
    _material(spec, "dark", (0.13, 0.14, 0.15, 1), specular=0.2)
    world.add_geom(
        name="floor", type=mujoco.mjtGeom.mjGEOM_PLANE, size=[4, 4, 0.1], pos=[0, 0, -0.75],
        material="floor",
    )
    world.add_geom(
        name="table", type=_BOX, size=[0.55, 0.72, 0.02], pos=[0.30, 0, -0.02], material="table"
    )
    # Cabinet under the table; parts waiting for the belt are hidden inside it.
    _visual(world, name="cabinet", type=_BOX, size=[0.51, 0.68, 0.355], pos=[0.30, 0, -0.395],
            material="dark")
    (left, right), (near, far) = OPERATOR_X, OPERATOR_Y
    middle, tape = [(left + right) / 2, (near + far) / 2], 0.006
    for x, y, half in ((middle[0], near, [(right - left) / 2, tape]),
                       (middle[0], far, [(right - left) / 2, tape]),
                       (left, middle[1], [tape, (far - near) / 2]),
                       (right, middle[1], [tape, (far - near) / 2])):
        _visual(world, type=_BOX, size=[*half, 0.0004], pos=[x, y, 0.0004],
                rgba=[0.93, 0.75, 0.10, 1])
    for x, y in MARKS:
        _visual(world, type=_CYLINDER, size=[MARK_RADIUS, 0.0004, 0], pos=[x, y, 0.0004],
                rgba=[0.93, 0.75, 0.10, 1])
    world.add_light(
        name="key", pos=[0.9, -0.9, 2.2], dir=[-0.35, 0.42, -1.0], diffuse=[0.55, 0.54, 0.52],
        specular=[0.2, 0.2, 0.2], castshadow=True, bulbradius=0.06,
        type=mujoco.mjtLightType.mjLIGHT_SPOT, cutoff=60, exponent=1,
    )
    world.add_light(
        name="fill", pos=[-0.5, 1.2, 2.0], dir=[0.4, -0.6, -1.0], diffuse=[0.18, 0.19, 0.22],
        specular=[0, 0, 0], castshadow=False, type=mujoco.mjtLightType.mjLIGHT_DIRECTIONAL,
    )


def _add_bin(spec: mujoco.MjSpec, bin_: Bin) -> None:
    x, y = bin_.center
    body = spec.worldbody.add_body(name=f"bin_{bin_.name}", pos=[x, y, 0])
    material = _material(spec, f"bin_{bin_.name}", bin_.rgba)
    w, t, h = BIN_HALF_WIDTH, BIN_WALL, BIN_WALL_HEIGHT / 2
    body.add_geom(type=_BOX, size=[w, w, t / 2], pos=[0, 0, t / 2], material="dark")
    # A lid, which only chaos mode closes. Until then it is out of the way inside the cabinet.
    lid = spec.worldbody.add_body(name=f"lid_{bin_.name}", pos=[x, y, -0.35], mocap=True)
    lid.add_geom(type=_BOX, size=[w, w, LID_HEIGHT - BIN_WALL_HEIGHT], rgba=[0.92, 0.92, 0.94, 1])
    for sign in (-1, 1):
        body.add_geom(type=_BOX, size=[t, w, h], pos=[sign * (w - t), 0, h], material=material)
        body.add_geom(type=_BOX, size=[w, t, h], pos=[0, sign * (w - t), h], material=material)

    texture = f"label_{bin_.name}"
    pixels = _label_image(bin_.label, bin_.rgba)
    spec.add_texture(
        name=texture, type=mujoco.mjtTexture.mjTEXTURE_2D, width=pixels.shape[1],
        height=pixels.shape[0], nchannel=3, data=pixels.ravel().tolist(),
    )
    label = spec.add_material(name=texture, specular=0.0)
    label.textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = texture
    half = [0.06, 0.024, 0.0005]
    turn = np.sqrt(0.5)
    # Two labels: one flat on the table for the overhead view, one on the wall that
    # faces the front camera.
    _visual(body, type=_BOX, size=half, pos=[0, w + 0.095, 0.0005], quat=[turn, 0, 0, turn],
            material=texture)
    _visual(body, type=_BOX, size=half, pos=[0, -w - 0.0005, h], quat=[turn, turn, 0, 0],
            material=texture)


def _label_image(text: str, rgba: Numbers) -> np.ndarray:
    image = Image.new("RGB", (320, 128), tuple(int(255 * c) for c in rgba[:3]))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=96 if len(text) == 1 else 72)
    draw.text((160, 64), text, fill="white", font=font, anchor="mm")
    return np.asarray(image)


def _add_belt(spec: mujoco.MjSpec) -> None:
    world = spec.worldbody
    y0, y1 = BELT_Y
    center, half = (y0 + y1) / 2, (y1 - y0) / 2
    _material(spec, "belt", (0.17, 0.18, 0.19, 1), specular=0.05)
    _material(spec, "slat", (0.27, 0.28, 0.30, 1), specular=0.05)

    belt = world.add_body(name="belt", pos=[BELT_X, center, 0], gravcomp=1)
    belt.add_joint(name="belt_slide", type=mujoco.mjtJoint.mjJNT_SLIDE, axis=[0, 1, 0])
    # Heavy, so parts cannot slow it down within a step.
    belt.add_geom(name="belt_surface", type=_BOX, size=[BELT_HALF_WIDTH, half, BELT_TOP / 2],
                  pos=[0, 0, BELT_TOP / 2], material="belt", mass=1000, friction=[1, 0.005, 0.0001])
    # The table must not rub against the belt.
    spec.add_exclude(bodyname1="world", bodyname2="belt")

    # Slats are drawn separately and shifted by the belt's travel, to show it moving.
    slats = world.add_body(name="belt_slats", mocap=True, pos=[0, 0, 0])
    for y in np.arange(y0 + 0.01, y1 - SLAT_SPACING, SLAT_SPACING):
        _visual(slats, type=_BOX, size=[BELT_HALF_WIDTH - 0.004, 0.002, 0.0003],
                pos=[BELT_X, y, BELT_TOP], material="slat")

    for sign in (-1, 1):
        world.add_geom(type=_BOX, size=[0.005, half, 0.011], material="steel",
                       pos=[BELT_X + sign * (BELT_HALF_WIDTH + 0.007), center, 0.011])
    world.add_geom(name="belt_stop", type=_BOX, size=[BELT_HALF_WIDTH + 0.012, 0.005, 0.02],
                   pos=[BELT_X, y1 + 0.006, 0.02], material="steel")

    # Feeder: a tunnel that hides parts as they appear.
    f0, f1 = FEEDER_Y
    fc, fh = (f0 + f1) / 2, (f1 - f0) / 2
    outer = BELT_HALF_WIDTH + 0.018
    for sign in (-1, 1):
        world.add_geom(type=_BOX, size=[0.004, fh, 0.045], pos=[BELT_X + sign * outer, fc, 0.045],
                       material="steel")
    world.add_geom(type=_BOX, size=[outer + 0.004, fh, 0.004], pos=[BELT_X, fc, 0.094],
                   material="steel")
    world.add_geom(type=_BOX, size=[outer, 0.004, 0.045], pos=[BELT_X, f0, 0.045], material="steel")


def _add_suction_cup(spec: mujoco.MjSpec) -> None:
    flange = spec.body("attachment")
    # The cup frame has +z out of the flange, so +z points down when picking.
    cup = flange.add_body(name="suction_cup", pos=[0, 0, 0])
    _material(spec, "rubber", (0.08, 0.08, 0.09, 1), specular=0.3)
    cup.add_geom(type=_CYLINDER, size=[0.028, 0.008, 0], pos=[0, 0, 0.008], material="dark",
                 mass=0.05)
    cup.add_geom(type=_CYLINDER, size=[0.008, 0.035, 0], pos=[0, 0, 0.045], material="steel",
                 mass=0.05)
    cup.add_geom(name="cup_lip", type=_CYLINDER, size=[0.013, 0.008, 0], pos=[0, 0, 0.088],
                 material="rubber", mass=0.02)
    cup.add_site(name="cup_tip", pos=[0, 0, 0.096], size=[0.002])
    # Mounted beside the cup and tilted slightly, so it sees the part under the cup.
    _add_camera(cup, "wrist", (0.055, 0, 0.02), (0.02, 0, 0.2), (1, 0, 0), 60)


def _add_camera(body: Any, name: str, pos: Numbers, target: Numbers, up: Numbers,
                fovy: float) -> None:
    """A camera at `pos` looking at `target`, both in the body's frame."""
    back = np.subtract(pos, target).astype(float)
    back /= np.linalg.norm(back)
    right = np.cross(up, back)
    right /= np.linalg.norm(right)
    rotation = np.column_stack([right, np.cross(back, right), back])
    quat = np.zeros(4)
    mujoco.mju_mat2Quat(quat, rotation.flatten())
    body.add_camera(name=name, pos=pos, quat=quat, fovy=fovy)


def _sample_table_positions(rng: np.random.Generator, n: int) -> list[np.ndarray]:
    """Random part centers that keep a minimum distance from each other."""
    for _ in range(20):
        points: list[np.ndarray] = []
        for _ in range(100 * n):
            if len(points) == n:
                break
            point = np.array([rng.uniform(*PARTS_X), rng.uniform(*PARTS_Y)])
            if all(np.linalg.norm(point - p) >= MIN_PART_SPACING for p in points):
                points.append(point)
        if len(points) == n:
            return points
    raise ValueError(f"{n} parts do not fit on the table")


def _add_part(spec: mujoco.MjSpec, part: Part, mark: str | None, rng: np.random.Generator) -> None:
    body = spec.worldbody.add_body(name=part.name, pos=[0, 0, 1])
    body.add_freejoint(name=f"{part.name}_free")
    material = _material(spec, f"{part.name}_paint", COLORS[part.color], specular=0.15)
    if part.shape == "cube":
        kind, size = _BOX, [CUBE_HALF_WIDTH, CUBE_HALF_WIDTH, PART_HALF_HEIGHT]
    else:
        kind, size = _CYLINDER, [CYLINDER_RADIUS, PART_HALF_HEIGHT, 0]
    body.add_geom(name=f"{part.name}_body", type=kind, size=size, material=material,
                  mass=PART_MASS, friction=[1, 0.005, 0.0001])
    if mark:
        _add_defect(body, mark, rng, np.array(COLORS[part.color][:3]))
    spec.add_equality(
        name=f"{part.name}_weld", type=mujoco.mjtEq.mjEQ_WELD, name1="suction_cup",
        name2=part.name, objtype=mujoco.mjtObj.mjOBJ_BODY, active=False,
    )


def _vary_appearance(spec: mujoco.MjSpec, parts: list[str], rng: np.random.Generator) -> None:
    warmth = rng.uniform(-0.08, 0.08)
    tint = np.array([1 + warmth, 1.0, 1 - warmth])
    key, fill = spec.light("key"), spec.light("fill")
    key.diffuse = np.array(key.diffuse) * rng.uniform(0.6, 1.3) * tint
    key.pos = np.array(key.pos) + [*rng.uniform(-0.6, 0.6, 2), rng.uniform(-0.3, 0.3)]
    aim = np.array([0.4, 0.0, 0.0]) - key.pos
    key.dir = aim / np.linalg.norm(aim)
    fill.diffuse = np.array(fill.diffuse) * rng.uniform(0.4, 1.6)
    ambient = rng.uniform(0.22, 0.42)
    spec.visual.headlight.ambient = ambient * tint
    for name in parts:
        paint = spec.material(f"{name}_paint")
        hue, saturation, value = colorsys.rgb_to_hsv(*paint.rgba[:3])
        shade = colorsys.hsv_to_rgb(
            (hue + rng.uniform(-0.025, 0.025)) % 1.0,
            np.clip(saturation * rng.uniform(0.75, 1.05), 0, 1),
            np.clip(value * rng.uniform(0.65, 1.15), 0, 1),
        )
        paint.rgba = [*shade, 1.0]


def _fade_defects(spec: mujoco.MjSpec, parts: list[str], rng: np.random.Generator) -> None:
    """Shrink each part's defect and blend it into the paint, by a random amount."""
    for name in parts:
        strength, scale = rng.uniform(0.35, 1.0), rng.uniform(0.7, 1.0)
        paint = np.array(spec.material(f"{name}_paint").rgba[:3])
        for geom in spec.body(name).geoms:
            if geom.size[2] == DEFECT_THICKNESS:
                geom.rgba[:3] = paint + strength * (geom.rgba[:3] - paint)
                geom.size[:2] = geom.size[:2] * [1.0, scale]
            elif geom.size[1] == DEFECT_THICKNESS:  # the round marks
                geom.rgba[:3] = paint + max(strength, 0.6) * (geom.rgba[:3] - paint)


def _add_defect(body: Any, defect: str, rng: np.random.Generator, paint: np.ndarray) -> None:
    """Draw a mark on the top face: thin shapes that do not affect contacts."""
    top = PART_HALF_HEIGHT
    angle = rng.uniform(-np.pi, np.pi)

    def mark(start: np.ndarray, end: np.ndarray, width: float, rgba: Numbers) -> None:
        middle, delta = (start + end) / 2, end - start
        yaw = np.arctan2(delta[1], delta[0])
        _visual(body, type=_BOX, size=[np.linalg.norm(delta) / 2, width / 2, DEFECT_THICKNESS],
                pos=[*middle, top], quat=[np.cos(yaw / 2), 0, 0, np.sin(yaw / 2)], rgba=rgba)

    direction = np.array([np.cos(angle), np.sin(angle)])
    normal = np.array([-direction[1], direction[0]])
    if defect == "scratch":  # two or three light, straight, parallel lines
        for i in range(int(rng.integers(2, 4))):
            offset = normal * (0.004 * (i - 1) + rng.uniform(-0.0008, 0.0008))
            length = rng.uniform(0.007, 0.011)
            mark(offset - direction * length, offset + direction * length, 0.0012,
                 (0.88, 0.88, 0.86, 1))
    elif defect == "crack":  # one dark, jagged line across the face
        along = np.linspace(-0.017, 0.017, 7)
        side = rng.uniform(0.0015, 0.004, 7) * np.where(np.arange(7) % 2, 1, -1)
        points = [direction * a + normal * s for a, s in zip(along, side)]
        for start, end in zip(points, points[1:]):
            mark(start, end, 0.0016, (0.03, 0.03, 0.03, 1))
    elif defect == "chip":  # bare material showing where the edge broke off
        center = direction * 0.0155
        for _ in range(4):
            spot = center + rng.uniform(-0.002, 0.002, 2)
            half = direction * rng.uniform(0.002, 0.0035)
            mark(spot - half, spot + half, rng.uniform(0.004, 0.007), (0.62, 0.58, 0.52, 1))
    else:
        spot = direction * rng.uniform(0.002, 0.007)

        def disc(center: Numbers, radius: float, layer: int,
                 rgba: Numbers) -> None:  # each layer lies just above the one before
            _visual(body, type=_CYLINDER, size=[radius, DEFECT_THICKNESS, 0],
                    pos=[*center, top + 0.00005 * layer], rgba=rgba)

        if defect == "stain":  # dried oil: a brown blotch with an uneven edge
            for i in range(7):
                disc(spot + rng.uniform(-0.0032, 0.0032, 2), rng.uniform(0.002, 0.0038), i,
                     (*(0.45 * paint + 0.55 * np.array([0.20, 0.13, 0.06])), 1))
        elif defect == "dent":  # a hollow: one side in shade, the other catches the light
            radius = rng.uniform(0.0045, 0.006)
            disc(spot - normal * 0.0012, radius, 0, (*(0.45 * paint), 1))
            disc(spot + normal * 0.0012, radius, 1, (*np.minimum(1.35 * paint + 0.06, 1), 1))
            disc(spot, radius, 2, (*(0.85 * paint), 1))
        elif defect == "dot":
            disc(spot, 0.004, 0, (0.95, 0.80, 0.10, 1))
        elif defect == "label":  # white, with a bar code
            mark(-direction * 0.009, direction * 0.009, 0.012, (0.93, 0.93, 0.91, 1))
            for place in (-0.006, -0.0035, -0.002, 0.001, 0.0035, 0.006):
                bar = direction * place
                width = rng.choice([0.0008, 0.0014])
                _visual(body, type=_BOX, size=[0.004, width / 2, DEFECT_THICKNESS],
                        pos=[*bar, top + 0.00005],
                        quat=[np.cos((angle + np.pi / 2) / 2), 0, 0,
                              np.sin((angle + np.pi / 2) / 2)], rgba=(0.08, 0.08, 0.08, 1))
