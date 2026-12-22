"""Src and pin grammar of env-layer stacks. Needs no mujoco."""

import pytest

from dreamlake.envlayer import ComposeError, load_stack, require_resolved

SCHEMA = "dreamlake.env-layers/v3"


def _load(**layer):
    return load_stack({"schema": SCHEMA, "layers": [{"tag": "Merge", **layer}]})


@pytest.mark.parametrize("pin", [
    "marvin/mini-scene@3",
    "bundle:acme/kitchen@1#mug",
    "bundle:acme/robot-arms.v2@12#arm_left-1.0",
])
@pytest.mark.parametrize("layer", [
    {"tag": "Merge"},
    {"tag": "Attach", "key": "right", "joint": "rigid"},
    {"tag": "Patch"},
])
def test_pin_is_accepted_and_preserved(layer, pin):
    stack = load_stack({
        "schema": SCHEMA, "layers": [{**layer, "src": "/cache/x.xml", "pin": pin}]})
    require_resolved(stack)
    assert stack.layers[0].pin == pin
    assert stack.layers[0].label() == pin


@pytest.mark.parametrize("pin", [
    "marvin/mini-scene",                # no version
    "marvin/mini-scene@latest",
    "marvin/mini-scene@3#mug",          # an entry needs the bundle: prefix
    "bundle:acme/kitchen@1",            # no entry
    "bundle:acme/kitchen@1#",
    "bundle:acme/kitchen#mug",          # no version
    "bundle:acme/kitchen@0#mug",
    "bundle:acme/kitchen@01#mug",
    "bundle:acme/kitchen@latest#mug",
    "bundle:acme/kitchen@v1.0.0#mug",
    "bundle:kitchen@1#mug",             # no namespace
    "bundle:acme/a/kitchen@1#mug",
    "bundle:Acme/kitchen@1#mug",
    "bundle:acme/kitchen@1#Mug",
    "bundle:acme/kitchen@1#mug#cup",
    "bundle:acme/kitchen@1#mug:backend",
    "bundle:acme/kitchen@1#a/b",
    "bundle:acme/kitchen@1#mug\n",
    " bundle:acme/kitchen@1#mug",
    "bundle:bundle:acme/kitchen@1#mug",
    "",
    7,
])
def test_malformed_pin_is_rejected(pin):
    with pytest.raises(ComposeError, match='"pin" must be "ns/name@N" or') as e:
        _load(src="/cache/x.xml", pin=pin)
    assert e.value.layer == 0


@pytest.mark.parametrize("src", [
    "bundle:acme/kitchen#mug",
    "bundle:acme/kitchen@4#mug",
    "bundle:acme/kitchen@latest#mug",
    "bundle:acme/kitchen@stable#mug",
    "bundle:acme/kitchen@v1.2.3-rc.1+b5#mug",
    "bundle:acme/kitchen@blake3:" + "a" * 64 + "#mug",
])
def test_bundle_src_is_authored_form_only(src):
    """A composed stack records its pin as ``src``, so it must load again;
    the network-free engine still refuses to compose it unresolved."""
    stack = _load(src=src)
    with pytest.raises(ComposeError, match="resolve refs first") as e:
        require_resolved(stack)
    assert e.value.layer == 0


@pytest.mark.parametrize("src", [
    "bundle:acme/kitchen", "bundle:acme/kitchen@4", "bundle:kitchen#mug",
    "bundle:acme/kitchen@0#mug", "bundle:acme/kitchen@next#mug",
    "bundle:acme/kitchen@4#mug:backend",
])
def test_malformed_bundle_src_is_rejected(src):
    with pytest.raises(ComposeError, match="not a bundle entry ref"):
        _load(src=src)
