"""veil's HTTP API: any application sends text here instead of straight to an LLM.

  POST /v1/veil/chat   {"conversation_id", "message", "may_see_real_values"}
  GET  /health

Run: make veil-api   then open http://localhost:8090/docs
"""

from fastapi import FastAPI
from pydantic import BaseModel, Field

from privacy.veil.gateway import Gateway


class ChatRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=50_000)
    may_see_real_values: bool = False  # default: the caller gets placeholders, not real values


class ChatResponse(BaseModel):
    decision: str
    answer: str
    masked_prompt: str
    entity_counts: dict[str, int]
    reason: str


def create_app(gateway: Gateway | None = None) -> FastAPI:
    app = FastAPI(title="veil", description="Keeps personal data away from LLMs.")
    app.state.gateway = gateway

    def get_gateway() -> Gateway:
        if app.state.gateway is None:  # built on first use: loading the name model takes seconds
            from privacy.veil.names import detect_all

            app.state.gateway = Gateway(detector=detect_all)
        return app.state.gateway

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/v1/veil/chat", response_model=ChatResponse)
    def chat(request: ChatRequest) -> ChatResponse:
        result = get_gateway().chat(
            request.conversation_id, request.message, request.may_see_real_values
        )
        return ChatResponse(**result.__dict__)

    return app


app = create_app()
