from unittest.mock import patch

import pytest

from dreamlake import bundles


def test_init_forwards_workspace_scope(tmp_path):
    with patch.object(bundles.subprocess, "run") as run:
        bundles.init(
            "tabletop", namespace="example-lab", prefix="sim/bundles", project=tmp_path
        )
    run.assert_called_once_with(
        [
            "dl", "bundle", "init", "tabletop",
            "--namespace", "example-lab", "--prefix", "sim/bundles",
        ],
        cwd=tmp_path, check=True,
    )


def test_add_accepts_multiple_backend_refs(tmp_path):
    refs = (
        ref for ref in [
            "example-lab/tabletop@v1.0.0#pick-block:mjlab",
            "example-lab/tabletop@v1.0.0#pick-block:isaaclab",
        ]
    )
    with patch.object(bundles.subprocess, "run") as run:
        bundles.add(refs, prefix="models", project=tmp_path)
    run.assert_called_once_with(
        [
            "dl", "bundle", "add",
            "example-lab/tabletop@v1.0.0#pick-block:mjlab",
            "example-lab/tabletop@v1.0.0#pick-block:isaaclab", "--prefix", "models",
        ],
        cwd=tmp_path, check=True,
    )


@pytest.mark.parametrize(
    ("args", "kwargs", "options"),
    [((), {"latest": True}, ["--latest"]), ((), {"stable": True}, ["--stable"]),
     (("v1.1.0",), {}, ["--to", "v1.1.0"]), ((3,), {}, ["--to", "3"]),
     ((), {}, [])],
)
def test_update_supports_release_selectors(tmp_path, args, kwargs, options):
    ref = "example-lab/tabletop#pick-block:mjlab"
    with patch.object(bundles.subprocess, "run") as run:
        bundles.update(ref, *args, project=tmp_path, **kwargs)
    run.assert_called_once_with(
        ["dl", "bundle", "update", ref, *options], cwd=tmp_path, check=True,
    )


def test_conflicting_update_selectors_fail_before_running_cli():
    with patch.object(bundles.subprocess, "run") as run:
        with pytest.raises(ValueError, match="choose one"):
            bundles.update("example-lab/tabletop#pick-block", latest=True, stable=True)
    run.assert_not_called()


def test_sync_and_install_are_separate_commands(tmp_path):
    ref = "example-lab/tabletop@v1.0.0#pick-block:mjlab"
    with patch.object(bundles.subprocess, "run") as run:
        bundles.sync(project=tmp_path)
        run.assert_called_once_with(
            ["dl", "bundle", "sync", "--locked"], cwd=tmp_path, check=True
        )
        run.reset_mock()
        bundles.install(ref, project=tmp_path)
        run.assert_called_once_with(
            ["dl", "bundle", "install", ref], cwd=tmp_path, check=True
        )
