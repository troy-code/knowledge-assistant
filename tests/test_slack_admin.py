import pytest

from app import slack_admin


def test_link_then_list_shows_the_link(capsys):
    slack_admin.main(["link", "U1", "guest_user"])
    slack_admin.main(["link", "U1", "analyst_user"])  # relinking replaces
    capsys.readouterr()

    slack_admin.main(["list"])

    assert capsys.readouterr().out == "U1\tanalyst_user\tanalyst\n"


def test_link_rejects_an_unknown_app_user(capsys):
    with pytest.raises(SystemExit, match="nobody"):
        slack_admin.main(["link", "U1", "nobody"])

    slack_admin.main(["list"])
    assert "No Slack users" in capsys.readouterr().out
