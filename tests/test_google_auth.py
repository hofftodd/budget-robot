import json

import pytest

from budget_robot import google_auth
from budget_robot.google_auth import NotSignedIn, code_from_pasted


def test_code_from_pasted_address():
    addr = "http://localhost:8765/?state=abc&code=4/0Ab-fake_code&scope=x%20y"
    assert code_from_pasted(addr) == "4/0Ab-fake_code"
    assert code_from_pasted(f"  '{addr}'\n") == "4/0Ab-fake_code"
    assert code_from_pasted("4/0Ab-fake_code") == "4/0Ab-fake_code"


@pytest.mark.parametrize("bad", ["", "http://localhost:8765/?state=abc", "not a code"])
def test_code_from_pasted_rejects(bad):
    with pytest.raises(NotSignedIn):
        code_from_pasted(bad)


def test_sign_in_by_paste(tmp_path, monkeypatch):
    from google_auth_oauthlib.flow import Flow

    seen = {}

    def fake_fetch_token(self, **kw):
        seen["code"] = kw["code"]
        seen["verifier"] = self.code_verifier
        self.oauth2session.token = {
            "access_token": "t",
            "refresh_token": "r",
            "token_type": "Bearer",
            "expires_at": 2**32,
        }
        return self.oauth2session.token

    monkeypatch.setattr(Flow, "fetch_token", fake_fetch_token)
    printed = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a))))
    token = tmp_path / "secrets" / "token.json"
    google_auth.sign_in(
        tmp_path / "missing.json",
        token,
        8765,
        "id.apps.example",
        "shh",
        read_line=lambda _: "http://localhost:8765/?state=s&code=abc123",
    )
    assert seen["code"] == "abc123" and seen["verifier"]
    assert any("redirect_uri=http%3A%2F%2Flocalhost%3A8765%2F" in p for p in printed)
    assert json.loads(token.read_text())["refresh_token"] == "r"
    assert (token.stat().st_mode & 0o777) == 0o600
