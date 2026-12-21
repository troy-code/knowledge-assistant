import logging
import sys
from unittest.mock import MagicMock, patch

import anthropic
import httpx
import pytest

from app import db, service, slack_bot

BOT_ID = "UBOT"
CONTEXT = {"bot_user_id": BOT_ID}
STEWARD_SLACK_ID = "USTEWARD"
ALL = ["public", "internal", "restricted"]

CHUNK = {
    "text": "We use Tableau.",
    "source": "tools.md",
    "heading": "BI",
    "source_url": "https://example.com/tools",
    "classification": "public",
    "distance": 0.2,
}


@pytest.fixture(autouse=True)
def linked_steward(temp_db):
    conn = db.connect()
    db.link_slack_user(conn, STEWARD_SLACK_ID, "steward_user")
    conn.close()


@pytest.fixture
def slack():
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.0"}
    return client


@pytest.fixture
def retrieve():
    with patch("app.service.retrieve", return_value=[CHUNK]) as mock:
        yield mock


@pytest.fixture(autouse=True)
def claude():
    with patch("app.service.client.messages.create") as mock:
        block = MagicMock(type="text", text="We use **Tableau** [1].")
        mock.return_value = MagicMock(content=[block], model="claude-haiku-5-5")
        mock.return_value.usage.input_tokens = 1
        mock.return_value.usage.output_tokens = 1
        yield mock


def _mention(**overrides) -> dict:
    return {
        "user": STEWARD_SLACK_ID,
        "channel": "C1",
        "ts": "100.0",
        "text": f"<@{BOT_ID}> What BI tool do we use?",
    } | overrides


def _dm(**overrides) -> dict:
    return {
        "user": STEWARD_SLACK_ID,
        "channel": "D1",
        "channel_type": "im",
        "ts": "100.0",
        "text": "What BI tool do we use?",
    } | overrides


def _audit_rows() -> list[dict]:
    conn = db.connect()
    try:
        return db.get_audit_log(conn)
    finally:
        conn.close()


def _final_text(slack: MagicMock) -> str:
    return slack.chat_update.call_args.kwargs["text"]


@pytest.mark.parametrize(
    "handler, event", [(slack_bot.handle_mention, _mention), (slack_bot.handle_message, _dm)]
)
def test_unlinked_user_is_refused_and_audited(slack, retrieve, claude, handler, event):
    handler(event(user="USTRANGER"), slack, CONTEXT)

    assert "not linked to an account" in _final_text(slack)
    retrieve.assert_not_called()
    claude.assert_not_called()
    [row] = _audit_rows()
    assert (row["status"], row["http_status"], row["channel"]) == ("unauthorized", 401, "slack")
    assert row["user_id"] == "USTRANGER"
    assert row["role"] is None
    assert row["access_level"] is None


def test_unlinked_slack_user_cannot_claim_an_app_user_id(slack, retrieve):
    slack_bot.handle_message(_dm(user="steward_user"), slack, CONTEXT)

    retrieve.assert_not_called()


def test_channel_mention_uses_only_public_documents_even_for_a_steward(slack, retrieve):
    slack_bot.handle_mention(_mention(), slack, CONTEXT)

    retrieve.assert_called_once_with("What BI tool do we use?", ["public"], top_k=service.TOP_K)
    [row] = _audit_rows()
    assert (row["status"], row["channel"]) == ("ok", "slack")
    assert (row["user_id"], row["role"]) == ("steward_user", "data_steward")
    assert row["access_level"] == "public"


@pytest.mark.parametrize(
    "user_id, allowed",
    [("guest_user", ["public"]), ("analyst_user", ["public", "internal"]), ("steward_user", ALL)],
)
def test_direct_message_uses_the_users_role(slack, retrieve, user_id, allowed):
    conn = db.connect()
    db.link_slack_user(conn, "U1", user_id)
    conn.close()

    slack_bot.handle_message(_dm(user="U1"), slack, CONTEXT)

    retrieve.assert_called_once_with("What BI tool do we use?", allowed, top_k=service.TOP_K)
    [row] = _audit_rows()
    assert row["access_level"] == ",".join(allowed)


@pytest.mark.parametrize("extra, thread", [({}, "100.0"), ({"thread_ts": "50.0"}, "50.0")])
def test_reply_goes_to_the_thread_and_replaces_the_searching_message(
    slack, retrieve, extra, thread
):
    slack_bot.handle_mention(_mention(**extra), slack, CONTEXT)

    slack.chat_postMessage.assert_called_once()
    posted = slack.chat_postMessage.call_args.kwargs
    assert (posted["channel"], posted["thread_ts"], posted["text"]) == ("C1", thread, "Searching…")
    slack.chat_update.assert_called_once_with(
        channel="C1",
        ts="200.0",
        text=(
            "We use *Tableau* [1].\n\n*Sources*\n"
            "[1] <https://example.com/tools|tools.md — BI> (public)"
        ),
    )


def test_long_answer_continues_in_the_thread(slack, retrieve, claude):
    claude.return_value.content[0].text = "word " * 1500

    slack_bot.handle_mention(_mention(), slack, CONTEXT)

    texts = [_final_text(slack)] + [
        call.kwargs["text"] for call in slack.chat_postMessage.call_args_list[1:]
    ]
    assert len(texts) > 1
    assert all(len(text) <= 4000 for text in texts)
    assert all(c.kwargs["thread_ts"] == "100.0" for c in slack.chat_postMessage.call_args_list)


@pytest.mark.parametrize(
    "event",
    [
        _dm(channel="C1", channel_type="channel"),
        _dm(channel="G1", channel_type="mpim"),
        _dm(subtype="message_changed"),
        _dm(bot_id="B1"),
    ],
)
def test_message_handler_ignores_non_dm_bot_and_edited_messages(slack, retrieve, event):
    slack_bot.handle_message(event, slack, CONTEXT)

    slack.chat_postMessage.assert_not_called()
    retrieve.assert_not_called()


def test_mention_in_a_direct_message_is_left_to_the_message_handler(slack, retrieve):
    slack_bot.handle_mention(_mention(channel="D1"), slack, CONTEXT)

    slack.chat_postMessage.assert_not_called()


def test_mention_without_a_question_gets_a_hint(slack, retrieve):
    slack_bot.handle_mention(_mention(text=f"<@{BOT_ID}>"), slack, CONTEXT)

    assert slack.chat_postMessage.call_args.kwargs["text"] == slack_bot.EMPTY_QUESTION_TEXT
    retrieve.assert_not_called()


def test_clean_question_strips_only_the_bot_mention_and_unescapes():
    text = f"<@{BOT_ID}> what does <@U2> mean by a &lt; b &amp; c?"
    assert slack_bot.clean_question(text, BOT_ID) == "what does <@U2> mean by a < b & c?"


def test_upstream_error_gets_a_friendly_reply_and_audit_row(slack, retrieve, claude):
    claude.side_effect = anthropic.APITimeoutError(httpx.Request("POST", "https://example.com"))

    slack_bot.handle_mention(_mention(), slack, CONTEXT)

    assert _final_text(slack) == slack_bot.UPSTREAM_ERROR_TEXT
    [row] = _audit_rows()
    assert (row["status"], row["channel"]) == ("upstream_error", "slack")


def test_unexpected_error_gets_a_friendly_reply(slack, retrieve):
    retrieve.side_effect = RuntimeError("chroma path /secret")

    slack_bot.handle_mention(_mention(), slack, CONTEXT)

    assert _final_text(slack) == slack_bot.ERROR_TEXT
    [row] = _audit_rows()
    assert row["status"] == "error"


def test_slack_api_failure_does_not_raise(slack, retrieve):
    slack.chat_postMessage.side_effect = RuntimeError("slack is down")

    slack_bot.handle_mention(_mention(), slack, CONTEXT)


def test_log_lines_never_contain_tokens():
    formatter = slack_bot.RedactingFormatter("%(message)s")
    try:
        raise RuntimeError("bad token xapp-1-A1-abc")
    except RuntimeError:
        record = logging.LogRecord(
            "x", logging.ERROR, "f", 1, "using %s", ("xoxb-123-abc",), sys.exc_info()
        )

    output = formatter.format(record)

    assert "xoxb-123" not in output
    assert "xapp-1" not in output
    assert "[REDACTED]" in output


def test_main_names_missing_tokens_without_connecting(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-present")
    monkeypatch.setenv("SLACK_APP_TOKEN", "")
    monkeypatch.setattr(slack_bot, "configure_logging", lambda: None)
    with patch("app.slack_bot.App") as mock_app, pytest.raises(SystemExit) as exc:
        slack_bot.main()

    assert "SLACK_APP_TOKEN" in str(exc.value)
    assert "xoxb-present" not in str(exc.value)
    mock_app.assert_not_called()
