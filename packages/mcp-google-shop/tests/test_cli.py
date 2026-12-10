import pytest

import mcp_google_shop.__main__ as main_mod


def test_exits_when_key_is_unset(monkeypatch, capsys):
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    with pytest.raises(SystemExit) as exc_info:
        main_mod._build_client()
    assert exc_info.value.code == 1
    assert "required but not set" in capsys.readouterr().err


def test_exits_without_printing_an_invalid_key(monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", '{"private_key": "SECRET"}')
    with pytest.raises(SystemExit) as exc_info:
        main_mod._build_client()
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "is invalid" in captured.err
    assert "SECRET" not in captured.err + captured.out


def test_client_is_reused(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(main_mod, "CLIENT", sentinel)
    assert main_mod._client() is sentinel
