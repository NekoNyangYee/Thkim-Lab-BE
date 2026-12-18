from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pymysql.err import InterfaceError, OperationalError
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from .api import admin, auth, chats, socket
from .repositories.database import connection, init_db
from .services.generation import GenerationManager
from .integrations.docs import available
from .settings import CHAT_ALLOW_GUESTS, CHAT_MODELS, DEFAULT_CHAT_MODEL, GUEST_HOURLY_REQUESTS, STATIC_DIR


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
    def health():
        try:
            with connection() as db:
                db.execute("SELECT 1")
        except (InterfaceError, OperationalError) as error:
            raise HTTPException(503, "데이터베이스에 연결할 수 없어요.") from error
        return {"status": "ok", "model": DEFAULT_CHAT_MODEL.name}

    @app.get("/api/models")
    async def models():
        return {
            "default_model_id": DEFAULT_CHAT_MODEL.id,
            "allow_guests": CHAT_ALLOW_GUESTS,
            "guest_hourly_limit": GUEST_HOURLY_REQUESTS if CHAT_ALLOW_GUESTS else None,
            "models": [
                model.model_dump(include={"id", "name", "description"}, exclude_none=True)
                for model in CHAT_MODELS.values()
                if not model.internal and model.id != "neko-docs-raw" and (model.id != "neko-docs" or await available(model))
            ],
        }

    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(chats.router)
    app.include_router(socket.router)

    if (STATIC_DIR / "index.html").is_file():
        @app.get("/chat/{chat_id}", include_in_schema=False)
        async def chat_page(chat_id: UUID):
            return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="frontend")

    return app


app = create_app()
