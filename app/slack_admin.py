"""Link Slack users to app users, which decides what they can see in the Slack bot.

Usage:
    python -m app.slack_admin link <slack_user_id> <user_id>
    python -m app.slack_admin list

To find a Slack user ID, open the person's Slack profile and choose
"Copy member ID". Linking an already linked Slack user replaces the link.
"""

import argparse

from app import db


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m app.slack_admin", description="Link Slack users to app users."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    link = commands.add_parser("link", help="link a Slack user to an app user")
    link.add_argument("slack_user_id", help="Slack member ID, e.g. U012ABCDEF")
    link.add_argument("user_id", help="user_id from the users table, e.g. analyst_user")
    commands.add_parser("list", help="show every link")
    args = parser.parse_args(argv)

    conn = db.connect()
    try:
        if args.command == "link":
            try:
                db.link_slack_user(conn, args.slack_user_id, args.user_id)
            except ValueError as exc:
                raise SystemExit(f"Error: {exc}") from exc
            print(f"Linked {args.slack_user_id} to {args.user_id}")
        else:
            links = db.list_slack_users(conn)
            for row in links:
                print(f"{row['slack_user_id']}\t{row['user_id']}\t{row['role']}")
            if not links:
                print("No Slack users are linked.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
