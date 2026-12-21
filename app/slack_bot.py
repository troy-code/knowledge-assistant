"""Slack front end over the shared governed path in app/service.py (Socket Mode).

Usage:
    python -m app.slack_bot

Needs SLACK_BOT_TOKEN (xoxb-...) and SLACK_APP_TOKEN (xapp-...) in .env. Answers
@mentions in channels and direct messages, always in a thread. Link people to
app users with app/slack_admin.py.

This module only handles Slack concerns: reading events, saying who will see
the reply, and formatting. Identity, access control and auditing (channel
"slack") happen in service.ask.
"""

import html
import logging
import os

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk import WebClient

from app import service
from app.slack_format import format_answer, split_message

logger = logging.getLogger(__name__)

CHANNEL = "slack"

SEARCHING_TEXT = "Searching…"
EMPTY_QUESTION_TEXT = "Hi! Ask me a question about the data team handbook."
UPSTREAM_ERROR_TEXT = (
    "Sorry, I couldn't get an answer from the AI model just now. Please try again in a few minutes."
)
ERROR_TEXT = "Sorry, something went wrong while answering that. Please try again later."


def not_linked_text(slack_user_id: str) -> str:
    return (
        "Sorry, I can't answer yet because you're not linked to an account. "
        f"Please ask an admin to link your Slack user ID: `{slack_user_id}`"
    )


class RedactingFormatter(logging.Formatter):
    """Remove Slack tokens and API keys from every log line, tracebacks included."""

    def format(self, record: logging.LogRecord) -> str:
        return service.redact(super().format(record))


def clean_question(text: str, bot_user_id: str | None) -> str:
    """Return the question without the bot's own mention, with Slack's escaping undone."""
    if bot_user_id:
        text = text.replace(f"<@{bot_user_id}>", " ")
    return html.unescape(text).strip()


def answer_text(slack_user_id: str, question: str, audience: str) -> str:
    """Return the reply for a question, or a friendly message if it fails. Never raises."""
    try:
        result = service.ask(slack_user_id, question, channel=CHANNEL, audience=audience)
        return format_answer(result)
    except service.UnauthorizedError:
        return not_linked_text(slack_user_id)
    except service.UpstreamError as exc:
        logger.warning("Upstream error while answering in Slack: %s", exc.detail)
        return UPSTREAM_ERROR_TEXT
    except Exception:
        logger.exception("Failed to answer a Slack question")
        return ERROR_TEXT


def respond(event: dict, client: WebClient, bot_user_id: str | None, audience: str) -> None:
    """Answer event in its thread: post "Searching…", then replace it with the answer.

    Slack API failures are logged, never raised, so one bad event can't stop
    the bot. An empty question gets a hint and isn't sent to the service.
    """
    channel = event["channel"]
    thread_ts = event.get("thread_ts") or event["ts"]

    def post(text: str) -> dict:
        return client.chat_postMessage(
            channel=channel, thread_ts=thread_ts, text=text, unfurl_links=False, unfurl_media=False
        )

    try:
        question = clean_question(event.get("text") or "", bot_user_id)
        if not question:
            post(EMPTY_QUESTION_TEXT)
            return

        placeholder = post(SEARCHING_TEXT)
        first, *rest = split_message(answer_text(event["user"], question, audience))
        client.chat_update(channel=channel, ts=placeholder["ts"], text=first)
        for piece in rest:
            post(piece)
    except Exception:
        logger.exception("Failed to reply in Slack")


def handle_mention(event: dict, client: WebClient, context: dict) -> None:
    """Answer an @mention in a channel or group DM, where other people see the reply."""
    # Slack channel IDs starting with "D" are direct messages; handle_message
    # answers those, so skip them here rather than reply twice.
    if event.get("bot_id") or not event.get("user") or event["channel"].startswith("D"):
        return
    respond(event, client, context.get("bot_user_id"), service.AUDIENCE_SHARED)


def handle_message(event: dict, client: WebClient, context: dict) -> None:
    """Answer a direct message, which only the asker sees.

    Ignores everything else: messages in channels and group DMs (the bot answers
    there only when mentioned), bot messages, and edits, deletions and other subtypes.
    """
    if event.get("channel_type") != "im" or event.get("subtype"):
        return
    if event.get("bot_id") or not event.get("user"):
        return
    respond(event, client, context.get("bot_user_id"), service.AUDIENCE_PRIVATE)


def build_app(bot_token: str) -> App:
    """Create the Bolt app and register the event handlers. Checks the token with Slack."""
    app = App(token=bot_token)
    app.event("app_mention")(handle_mention)
    app.event("message")(handle_message)
    return app


def configure_logging() -> None:
    """Log to stderr with secrets redacted."""
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


def main() -> None:
    configure_logging()
    # app.service has already loaded .env.
    tokens = {name: os.getenv(name) for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")}
    missing = [name for name, value in tokens.items() if not value]
    if missing:
        raise SystemExit(f"Missing {' and '.join(missing)}. Set them in .env.")

    app = build_app(tokens["SLACK_BOT_TOKEN"])
    SocketModeHandler(app, tokens["SLACK_APP_TOKEN"]).start()


if __name__ == "__main__":
    main()
