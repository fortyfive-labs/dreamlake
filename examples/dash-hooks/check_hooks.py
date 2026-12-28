"""Run both examples against local Dash storage and check the episode boundaries."""
from tempfile import TemporaryDirectory

from dreamlake.dash import Experiment
import gym_hooks
import mjlab_hooks


def check(run, prefix, signal, steps, dt):
    actions = run.tracks(prefix + "/action").read()["entries"]
    states = run.tracks(prefix + "/" + signal).read()["entries"]
    assert len(states) == steps + 1 and len(actions) == steps
    assert [a["timestamp"] for a in actions] == [i * dt for i in range(steps)]
    assert [s["timestamp"] for s in states] == [i * dt for i in range(steps + 1)]
    assert states[-1]["truncated"] and not states[-1]["terminated"]
    return actions[-1]["action"]


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        with Experiment(prefix="team/cartpole/gym", root=root).run as run:
            gym_hooks.collect(run)
            check(run, "episode", "observation", 12, 0.02)
        with Experiment(prefix="team/cartpole/mjlab", root=root).run as run:
            mjlab_hooks.collect(run)
            for i, sign in enumerate([1, -1]):
                last = check(run, f"world/{i}/episode/0", "cartpole", 4, 0.05)
                assert sign * last[0] > 0  # Reset would have cleared this action.
    print("Verified Gymnasium and both mjlab worlds.")
