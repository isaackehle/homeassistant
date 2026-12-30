"""Tests for the door lock with multiple inputs blueprint YAML structure."""
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml


class _IgnoreTagLoader(yaml.SafeLoader):
    """YAML loader that ignores unknown tags like !input."""


def _construct_undefined(loader: yaml.Loader, _suffix: str, node: yaml.Node) -> Any:
    """Construct undefined tags by returning their content or None."""
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return None


_IgnoreTagLoader.add_multi_constructor("", _construct_undefined)


def _load_blueprint():
    path = Path(__file__).parent / "door_lock_with_multiple_inputs.yaml"
    with path.open() as handle:
        return yaml.load(handle, Loader=_IgnoreTagLoader)


def test_blueprint_loads_successfully():
    data = _load_blueprint()
    assert data is not None
    assert "blueprint" in data


def test_blueprint_has_required_metadata():
    blueprint = _load_blueprint().get("blueprint", {})
    assert "name" in blueprint
    assert "description" in blueprint
    assert blueprint.get("domain") == "automation"


def test_blueprint_has_inputs():
    inputs = _load_blueprint().get("blueprint", {}).get("input", {})
    assert isinstance(inputs, dict)
    assert len(inputs) > 0


def test_has_expected_trigger_ids_for_core_paths():
    triggers = _load_blueprint().get("triggers", [])
    trigger_ids = {t.get("id") for t in triggers if isinstance(t, dict)}
    expected = {
        "door_closed_off",
        "door_closed_on",
        "away",
        "override_changed",
        "run_now_trigger",
        "night_time",
        "unlocked_while_closed",
    }
    assert expected.issubset(trigger_ids)


def test_uses_restart_mode_with_silent_max_exceeded():
    data = _load_blueprint()
    assert data.get("mode") == "restart"
    assert data.get("max_exceeded") == "silent"


def test_actions_include_lock_calls_and_wait_for_trigger():
    data = _load_blueprint()
    actions_blob = yaml.dump(data.get("actions", []))
    assert actions_blob.count("action: lock.lock") >= 3
    assert "wait_for_trigger" in actions_blob
    assert "id: override_changed" in actions_blob


def _timed_lock_branch():
    """Return the branch shared by the closed, unlocked and night-time triggers."""
    main_logic = _load_blueprint()["actions"][-1]["choose"]
    branches = [b for b in main_logic if "id: night_time" in yaml.dump(b["conditions"])]
    assert len(branches) == 1
    return branches[0]


def test_all_timed_triggers_share_the_quiet_wait():
    branch = _timed_lock_branch()
    conditions = yaml.dump(branch["conditions"])
    for trigger_id in ("door_closed_off", "door_closed_on", "night_time", "unlocked_while_closed"):
        assert f"id: {trigger_id}" in conditions
    steps = branch["sequence"]
    assert "delay" in steps[0]
    assert "wait_template" in steps[1]
    assert steps[2]["condition"] == "template"
    assert steps[3]["action"] == "lock.lock"


NOW = datetime(2026, 1, 1, 12, 0)


def _render(template, door="off", lock="unlocked", override="off",
            door_minutes=60, lock_minutes=60, open_is_on=True):
    """Render a step's template with fake door and lock states."""
    jinja2 = pytest.importorskip("jinja2")
    states = {
        "door": SimpleNamespace(state=door, last_changed=NOW - timedelta(minutes=door_minutes)),
        "lock": SimpleNamespace(state=lock, last_changed=NOW - timedelta(minutes=lock_minutes)),
        "override": SimpleNamespace(state=override),
    }
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["bool"] = bool
    return env.from_string(template).render(
        states=states, now=lambda: NOW, timedelta=timedelta,
        is_state=lambda entity, state: states[entity].state == state,
        door="door", lock="lock", is_override_enabled="override",
        contact_open_is_on=open_is_on, quiet_seconds=900,
    ).strip() == "True"


@pytest.mark.parametrize("kwargs, wait_over, locks", [
    ({}, True, True),
    ({"door_minutes": 8}, False, True),   # door used 8 minutes ago: keep waiting
    ({"lock_minutes": 8}, False, True),   # unlocked 8 minutes ago: keep waiting
    ({"door": "on"}, True, False),        # opened: stop without locking
    ({"lock": "locked"}, True, False),
    ({"override": "on"}, True, False),
    ({"door": "on", "open_is_on": False}, True, True),
    ({"door": "off", "open_is_on": False}, True, False),
])
def test_quiet_wait_and_live_check(kwargs, wait_over, locks):
    steps = _timed_lock_branch()["sequence"]
    assert _render(steps[1]["wait_template"], **kwargs) is wait_over
    assert _render(steps[2]["value_template"], **kwargs) is locks
