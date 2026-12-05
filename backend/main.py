from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import simulations, websocket
from app.mcp_server import mcp_server
from app.tracing import configure_tracing

# LangChain reads tracing settings from os.environ only; export what backend/.env says (ADR-0007).
configure_tracing("api")

mcp_asgi_app = mcp_server.streamable_http_app(streamable_http_path="/")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp_server.session_manager.run():
        yield


app = FastAPI(title="FocusGroup.AI", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(simulations.router)
app.include_router(websocket.router)
app.mount("/mcp", mcp_asgi_app)
