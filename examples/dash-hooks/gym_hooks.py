"""Record one Gymnasium CartPole episode into native Dash Tracks."""
from importlib.metadata import version

import gymnasium as gym
from dreamlake.dash import Experiment


class CartPoleTracks(gym.Wrapper):
    def __init__(self, env, dash):
        super().__init__(env)
        self.obs = dash.tracks("episode/observation")
        self.actions = dash.tracks("episode/action")
        self.dt = env.unwrapped.tau

    def reset(self, **kwargs):
        observation, info = self.env.reset(**kwargs)
        self.step_id = 0
        self.obs.append(_ts=0.0, observation=observation.tolist())
        return observation, info

    def step(self, action):
        t = self.step_id * self.dt
        observation, reward, terminated, truncated, info = self.env.step(action)
        # Commit only successful steps. The action was applied at the prior time.
        self.actions.append(_ts=t, action=int(action))
        self.step_id += 1
        self.obs.append(_ts=self.step_id * self.dt, observation=observation.tolist(),
                        reward=float(reward), terminated=bool(terminated),
                        truncated=bool(truncated))
        return observation, reward, terminated, truncated, info


def collect(dash):
    with CartPoleTracks(gym.make("CartPole-v1", max_episode_steps=12), dash) as env:
        dash.params.set(task="CartPole-v1", gymnasium=version("gymnasium"),
                        dt_s=env.dt, seed=0, capture="observations", horizon=12)
        obs, _ = env.reset(seed=0)
        while True:
            obs, _, terminated, truncated, _ = env.step(int(obs[2] > 0))
            if terminated or truncated:
                break
    dash.tracks.flush()
    return env.step_id


if __name__ == "__main__":
    with Experiment(prefix="team/cartpole/gym", root="./.dash") as dash:
        n = collect(dash)
        print(n, "actions and", n + 1, "observations")
