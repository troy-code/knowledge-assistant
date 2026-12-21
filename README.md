# Knowledge Assistant

[![Tests](https://github.com/troy-code/knowledge-assistant/actions/workflows/tests.yml/badge.svg)](https://github.com/troy-code/knowledge-assistant/actions/workflows/tests.yml)

**An internal knowledge assistant that answers questions with cited sources, shows each person only what their role allows, and logs every request.**

## The problem

Companies want AI assistants that can answer questions from internal documents. The hard part is governance: an assistant that can read everything can also repeat anything, to anyone.

This project treats that as the main problem. People can ask questions through an HTTP API, an MCP client such as Claude Code, or Slack. Whichever they use, the same code decides what they may see, answers only from those documents, and records what happened.

It runs on 44 pages from GitLab's public handbook, with simulated access levels.

## Architecture

```mermaid
flowchart TD
    API["HTTP API<br/>POST /ask"]
    MCP["MCP server<br/>search and list documents"]
    Slack["Slack bot<br/>mentions and direct messages"]

    subgraph Service["Shared service (app/service.py)"]
        Identity["Look up user and role"]
        Access["Work out allowed classifications<br/>from role and audience"]
        Identity --> Access
    end

    API --> Identity
    MCP --> Identity
    Slack --> Identity

    Access --> Chroma[("Chroma<br/>search filtered by classification")]
    Chroma -->|"API and Slack questions"| Claude["Claude<br/>writes a cited answer"]
    Users[("SQLite<br/>users and roles")] --> Identity
    Service -->|"one row per request, including denials"| Audit[("SQLite<br/>audit log")]
```

MCP search returns the matching passages directly, and the MCP client's own model does the writing.

## Features

- **Cited answers:** Claude answers only from the retrieved passages, cites them as `[1]`, and says when it doesn't know.
- **Role-based access:** guests see public documents, analysts also see internal ones, and data stewards see everything.
- **Three front ends:** a FastAPI endpoint, an MCP server, and a Slack bot that replies in threads with linked sources.
- **Audit log:** who asked, through which channel, what access applied, which documents were used, tokens, response time and outcome.
- **Clear failures:** upstream errors become short, safe messages, and API keys and Slack tokens are redacted from audit errors and the Slack bot's logs.
- **Automated tests:** they run on every push and need no API keys.

## Key design decisions

**Filter at retrieval, not in the prompt.** The access filter is part of the database query, so the model never receives a document the user can't see. A prompt that says "don't reveal this" can be talked around. An integration test checks the filter against a real Chroma database.

**Roles come from the server.** Callers say who they are, never what they can access. The role is looked up in the database, and a role sent in the request is ignored.

**Fail closed.** A document with no classification on file is treated as restricted. An unknown user, role or audience gets no documents.

**Audit every request, including denials.** Refused and failed requests are logged like successful ones, because those are often the ones worth investigating. Answer text is never stored.

**Don't reveal hidden documents.** The assistant doesn't say "there's a document you can't see," since that leaks information too. Restricted documents are left out of results and lists, and the user gets the same "I don't know" as if they didn't exist.

**In Slack, the audience matters as well as the asker.** A direct message uses the person's own role. In a channel, answers come only from public documents, whoever asks, because everyone there can read the reply.

**One governed path for every channel.** Access control and auditing live in one shared service, and each front end is a thin layer over it. A new channel gets the same rules without reimplementing them.

## Lessons learned

**File-level access control didn't fully protect the information.** I marked a page about Salesforce marketing data models as restricted, and the filter worked: analysts never received that page. But an internal overview page listed the same models, what they were for, and how data flowed into them. An analyst could learn much of the restricted content without opening the restricted file.

Access control on files protects files, not facts. A real rollout would also need content review before labeling, checks for sensitive material repeated in lower-level documents, and possibly labels on sections instead of whole files.

**A second front end was the right time to refactor.** The API originally held the access and audit logic. Moving it into a shared service before adding MCP meant Slack could later reuse it, with one new rule for audience.

**Test the filter for real.** Most tests use mocks for speed, but a mocked database can't prove that a security filter works. That one test uses the real thing.

## Quick start

You need Python 3.12 and an [Anthropic API key](https://console.anthropic.com/).

```bash
git clone https://github.com/troy-code/knowledge-assistant.git
cd knowledge-assistant
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then add your ANTHROPIC_API_KEY

python -m app.ingest        # build the search index (downloads a small embedding model once)
uvicorn app.main:app
```

In a second terminal, ask a question as one of the demo users (`guest_user`, `analyst_user` or `steward_user`):

```bash
curl -X POST localhost:8000/ask \
  -H 'Content-Type: application/json' \
  -H 'X-User-Id: analyst_user' \
  -d '{"question": "What BI tool do we use?"}'
```

To see access control without calling Claude, run the same search as two users and compare the sources:

```bash
python -m app.search "How are the SFDC marketing models structured?" --user guest_user
python -m app.search "How are the SFDC marketing models structured?" --user steward_user
```

### MCP server

Register it with Claude Code from the project folder:

```bash
claude mcp add knowledge-assistant -s local -e KA_USER_ID=analyst_user \
  -- "$PWD/.venv/bin/python" "$PWD/app/mcp_server.py"
```

### Slack bot

1. At [api.slack.com/apps](https://api.slack.com/apps), create an app from a manifest and paste in [slack/manifest.json](slack/manifest.json).
2. Install it to your workspace, and create an app-level token with the `connections:write` scope.
3. Add both tokens to `.env`.
4. Link your Slack member ID to a demo user, then start the bot:

```bash
python -m app.slack_admin link U012ABCDEF analyst_user
python -m app.slack_bot
```

## Running the tests

```bash
python -m pytest -q
```

No API keys are needed, because Claude and Slack are mocked. The first run downloads Chroma's embedding model for the integration test.

## Roadmap

| Week | Focus | Status |
|---|---|---|
| 1 | Document search and cited answers over an HTTP API | ✅ Done |
| 2 | Document classifications, role-based access and audit log | ✅ Done |
| 3 | Shared service and MCP server | ✅ Done |
| 4 | Slack bot with the audience rule | ✅ Done |
| 5 | Meeting agent | Planned |
| 6 | Evals and prompt versioning | Planned |
| 7 | Telemetry and ROI dashboard | Planned |
| 8 | Deployment | Planned |

**Known limitation:** the API and MCP server trust the user ID they're given. That's fine for a local demo, but a real deployment needs proper sign-in first.

## Data and attribution

The documents in `data/docs/` come from the public [GitLab Handbook](https://handbook.gitlab.com/) and are licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). [manifest.csv](data/docs/manifest.csv) links each one to its original page, and [ATTRIBUTION.md](data/docs/ATTRIBUTION.md) has the details.

The public, internal and restricted labels are **a simulation for this project**, not GitLab's real classifications. Every page used here is public.

This project is not affiliated with or endorsed by GitLab.

## License

The code is under the [MIT License](LICENSE). The documents in `data/docs/` keep their original license.
