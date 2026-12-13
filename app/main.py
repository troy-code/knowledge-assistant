import os
import pathlib

from anthropic import Anthropic
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.retrieval import retrieve

load_dotenv()

app = FastAPI()
client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

MODEL = os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")

TOP_K = 5
PROMPT_VERSION = "answer_v1"
PREVIEW_CHARS = 200

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
PROMPT_PATH = BASE_DIR / "prompts" / f"{PROMPT_VERSION}.txt"
SYSTEM_PROMPT = PROMPT_PATH.read_text(encoding="utf-8")


class AskRequest(BaseModel):
    question: str


class SourceInfo(BaseModel):
    index: int
    filename: str
    heading: str
    source_url: str
    classification: str
    distance: float
    preview: str


class AskResponse(BaseModel):
    answer: str
    sources: list[SourceInfo]
    model: str
    prompt_version: str
    input_tokens: int
    output_tokens: int


def format_documents(chunks: list[dict]) -> str:
    """Render retrieved chunks as numbered <document> blocks for the prompt.

    Each block is <document index="N"><source>filename — heading</source>
    <content>...</content></document>, 1-indexed in retrieval order, so the
    index matches the citation numbers ([1], [2], ...) Claude is instructed
    to use.
    """
    if not chunks:
        return "No relevant documents were found."

    blocks = []
    for index, chunk in enumerate(chunks, start=1):
        source = f"{chunk['source']} — {chunk['heading']}"
        blocks.append(
            f'<document index="{index}">'
            f"<source>{source}</source>"
            f"<content>{chunk['text']}</content>"
            f"</document>"
        )
    return "\n".join(blocks)


@app.post("/ask", response_model=AskResponse)
def ask(request: AskRequest) -> AskResponse:
    chunks = retrieve(request.question, top_k=TOP_K)

    user_content = f"{format_documents(chunks)}\n\nQuestion: {request.question}"

    response = client.messages.create(
        model=MODEL,
        max_tokens=1024,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content}],
    )

    text_block = next((block for block in response.content if block.type == "text"), None)
    if text_block is None:
        raise HTTPException(
            status_code=502,
            detail=f"Claude response contained no text content (stop_reason={response.stop_reason})",
        )

    sources = [
        SourceInfo(
            index=index,
            filename=chunk["source"],
            heading=chunk["heading"],
            source_url=chunk["source_url"],
            classification=chunk["classification"],
            distance=chunk["distance"],
            preview=chunk["text"][:PREVIEW_CHARS],
        )
        for index, chunk in enumerate(chunks, start=1)
    ]

    return AskResponse(
        answer=text_block.text,
        sources=sources,
        model=response.model,
        prompt_version=PROMPT_VERSION,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
    )
