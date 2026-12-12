from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from .api import auth, chats, socket
from .repositories.database import init_db
from .services.generation import GenerationManager
from .settings import CHAT_MODELS, DEFAULT_CHAT_MODEL, STATIC_DIR


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    try:
        yield
    finally:
        await app.state.generations.shutdown()


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.generations = GenerationManager()

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "model": DEFAULT_CHAT_MODEL.name}

    @app.get("/api/models")
    async def models():
        return {
            "default_model_id": DEFAULT_CHAT_MODEL.id,
            "models": [
                model.model_dump(include={"id", "name", "description"}, exclude_none=True)
                for model in CHAT_MODELS.values()
            ],
        }

    app.include_router(auth.router)
    app.include_router(chats.router)
    app.include_router(socket.router)

    if (STATIC_DIR / "index.html").is_file():
        @app.get("/chat/{chat_id}", include_in_schema=False)
        async def chat_page(chat_id: UUID):
            return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="frontend")

    return app


app = create_app()
