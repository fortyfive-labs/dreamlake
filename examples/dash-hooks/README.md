# Stream CartPole trajectories to Dash

Start with Gymnasium, then try the same idea in two parallel mjlab worlds.
Both examples use the existing Dash Python module. The experiment owns the
tracks. Each entry uses elapsed simulation seconds as its timestamp.

```sh
uv venv --python 3.12
source .venv/bin/activate
uv pip install dreamlake-dash==0.1.4 gymnasium==1.4.0
python gym_hooks.py
uv pip install --torch-backend cpu mjlab==1.6.2
python mjlab_hooks.py
```

The scripts write to `./.dash`. Run them in a fresh directory. For a private
DreamLake project, sign in with `dl login` and call the same collector with
a fresh prefix in a project you can write to.

```python
from dreamlake.dash import Experiment
from gym_hooks import collect

with Experiment(prefix="team/project/cartpole-01",
                url="https://api.dreamlake.ai", root=None) as dash:
    collect(dash)
    print(dash.tracks("episode/action").read()["entries"][0])
```

## Gymnasium

[CartPoleTracks](gym_hooks.py) wraps one episode. After `reset()`, append
the first policy observation at zero. When `step(action)` succeeds, append
the action at the previous time and the returned observation, reward and
termination flags at the new time. Twelve steps at 50 Hz yield 12 actions
and 13 observations. The observation omits the simulator's internal state.

## mjlab

[CartPoleTracks](mjlab_hooks.py) plugs into `cfg.recorders`. Each world gets
its own action and joint state topics. The example stops recording a world
after its first episode. It takes an extra step to exercise that boundary.

| Hook | What gets written |
| --- | --- |
| `record_post_reset(env_ids)` | Initial joint positions and velocities for each new world |
| `record_pre_reset(env_ids)` | Final action and measured joints before automatic reset clears them |
| `record_post_step()` | Action and resulting joint state only for worlds that did not reset |

The two worlds each yield four actions and five states at 20 Hz. Joint order,
units and step duration live in the experiment parameters. A pose replay can
use those joint states. They do not constitute a complete physics checkpoint.

## Buffering

`dash.tracks(topic).append(_ts=t, **fields)` uses Dash's existing buffer.
`dash.tracks.flush()` drains it before readback. A second append at the
same timestamp can merge fields. Use a new episode topic before restarting
the clock. For large GPU batches, measure host transfer time before adding a
chunk helper. This small CPU example copies each world separately.

Run `python check_hooks.py` to verify the timestamps, counts and final actions against local Dash storage.
