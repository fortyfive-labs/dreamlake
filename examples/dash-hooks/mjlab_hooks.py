"""Capture the first episode of each world, including the last pre-reset state."""
from importlib.metadata import version

import torch
from dreamlake.dash import Experiment
from mjlab.envs import ManagerBasedRlEnv
from mjlab.managers.recorder_manager import RecorderTerm, RecorderTermCfg
from mjlab.tasks.cartpole.cartpole_env_cfg import cartpole_balance_env_cfg


def collect(dash, device="cpu"):
    class CartPoleTracks(RecorderTerm):
        def __init__(self, cfg, env):
            super().__init__(cfg, env)
            self.steps = [0] * env.num_envs
            self.finished = set()

        def state(self, i, **flags):
            cart = self._env.scene["cartpole"]
            dash.tracks(f"world/{i}/episode/0/cartpole").append(
                _ts=self.steps[i] * self._env.step_dt,
                position=cart.data.joint_pos[i].tolist(),
                velocity=cart.data.joint_vel[i].tolist(), **flags)

        def record_post_reset(self, env_ids):
            for i in env_ids.tolist():
                if i not in self.finished:
                    self.state(i)

        def transition(self, i):
            env = self._env
            dash.tracks(f"world/{i}/episode/0/action").append(
                _ts=self.steps[i] * env.step_dt,
                action=env.action_manager.action[i].tolist())
            self.steps[i] += 1
            self.state(i, terminated=bool(env.reset_terminated[i]),
                       truncated=bool(env.reset_time_outs[i]))

        def record_pre_reset(self, env_ids):
            for i in env_ids.tolist():
                if i not in self.finished:
                    self.transition(i)
                    self.finished.add(i)

        def record_post_step(self):
            for i in (~self._env.reset_buf).nonzero().flatten().tolist():
                if i not in self.finished:
                    self.transition(i)

    cfg = cartpole_balance_env_cfg(play=True)
    cfg.scene.num_envs = 2
    cfg.episode_length_s = 0.2
    cfg.recorders["dash"] = RecorderTermCfg(func=CartPoleTracks)
    env = ManagerBasedRlEnv(cfg=cfg, device=device)
    try:
        dash.params.set(task="cartpole_balance", mjlab=version("mjlab"),
                        mujoco=version("mujoco"), seed=0, dt_s=env.step_dt,
                        joints=list(env.scene["cartpole"].joint_names),
                        position_units=["m", "rad"], velocity_units=["m/s", "rad/s"],
                        capture="joint_state", worlds=env.num_envs)
        env.reset(seed=0)
        for _ in range(env.max_episode_length + 1):
            env.step(torch.tensor([[0.1], [-0.1]], device=device))
    finally:
        env.close()
    dash.tracks.flush()


if __name__ == "__main__":
    with Experiment(prefix="team/cartpole/mjlab", root="./.dash") as dash:
        collect(dash)
