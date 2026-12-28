"""Run both examples against local Dash storage and check the episode boundaries."""
from tempfile import TemporaryDirectory

from dreamlake.dash import Experiment
import gym_hooks
import mjlab_hooks


def check(dash, prefix, signal, steps, dt):
    actions = dash.tracks(prefix + "/action").read()["entries"]
    states = dash.tracks(prefix + "/" + signal).read()["entries"]
    assert len(states) == steps + 1 and len(actions) == steps
    assert [a["timestamp"] for a in actions] == [i * dt for i in range(steps)]
    assert [s["timestamp"] for s in states] == [i * dt for i in range(steps + 1)]
    assert states[-1]["truncated"] and not states[-1]["terminated"]
    return actions[-1]["action"]


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        with Experiment(prefix="team/cartpole/gym", root=root) as dash:
            gym_hooks.collect(dash)
            check(dash, "episode", "observation", 12, 0.02)
        with Experiment(prefix="team/cartpole/mjlab", root=root) as dash:
            mjlab_hooks.collect(dash)
            for i, sign in enumerate([1, -1]):
                last = check(dash, f"world/{i}/episode/0", "cartpole", 4, 0.05)
                assert sign * last[0] > 0  # Reset would have cleared this action.
    print("Verified Gymnasium and both mjlab worlds.")
