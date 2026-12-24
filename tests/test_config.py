import pytest

from hartley.config import Config, load_config


def test_safe_defaults():
    c = Config()
    assert c.fy == "2025-26"
    assert set(c.in_scope_types) == {"employee", "investor", "rental", "sole_trader"}
    assert c.llm_enabled is False          # no cloud AI in the pilot
    assert c.modify_mailbox is False       # least privilege: never alter the mailbox
    assert c.send_requires_approval is True
    assert c.alert_within_minutes == 15
    assert c.max_reminders == 3
    assert c.park_dir == "NeedsHuman"
    assert c.alert_to == ()                # must be set by the client; empty is flagged, not guessed


def test_company_and_trust_out_of_scope():
    c = Config()
    assert c.in_scope("employee") and c.in_scope("sole_trader")
    assert not c.in_scope("company") and not c.in_scope("trust")


def test_load_overrides_from_toml(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('fy = "2026-27"\nalert_to = ["ops@example.com"]\nin_scope_types = ["employee"]\n')
    c = load_config(p)
    assert c.fy == "2026-27" and c.alert_to == ("ops@example.com",) and c.in_scope_types == ("employee",)
    assert c.llm_enabled is False          # untouched defaults survive


def test_missing_file_gives_defaults(tmp_path):
    assert load_config(tmp_path / "nope.toml") == Config()


def test_unknown_key_is_rejected(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("fy = '2025-26'\nllm_enabeld = true\n")   # typo must not silently pass
    with pytest.raises(ValueError, match="llm_enabeld"):
        load_config(p)


@pytest.mark.parametrize("bad", ['fy = "2025"', 'fy = "2025-27"', "max_reminders = 0", "alert_within_minutes = 0"])
def test_invalid_values_rejected(tmp_path, bad):
    p = tmp_path / "config.toml"
    p.write_text(bad + "\n")
    with pytest.raises(ValueError):
        load_config(p)


def test_safety_settings_cannot_be_switched_off_by_file(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("send_requires_approval = false\n")
    with pytest.raises(ValueError, match="send_requires_approval"):
        load_config(p)
