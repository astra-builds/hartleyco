import stat

import pytest

from hartley.gmail_auth import SCOPES, WrongAccount, check_account, save_token


def test_only_read_access_is_requested():
    assert SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"]


def test_expected_account_passes_case_insensitively():
    check_account("HartleyCo.Demo@gmail.com", "hartleyco.demo@gmail.com")


def test_any_other_account_is_refused():
    with pytest.raises(WrongAccount) as e:
        check_account("someone.private@gmail.com", "hartleyco.demo@gmail.com")
    assert "someone.private" not in str(e.value)   # do not echo a personal address into logs


def test_token_file_is_private(tmp_path):
    p = tmp_path / "cfg" / "token.json"
    save_token('{"refresh_token": "x"}', p)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600 and stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    assert p.read_text() == '{"refresh_token": "x"}'
