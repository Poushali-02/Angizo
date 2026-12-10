"""
backend/main.py

FastAPI app entrypoint.
Matches DESIGN.md module layout: main.py at the backend root.
"""

# Load .env FIRST — before any other local imports read os.getenv()
import os
from dotenv import load_dotenv
if os.getenv("ANGIZO_SKIP_DOTENV") != "1":  # tests set this so they never load real keys
    load_dotenv()  # reads backend/.env into os.environ

import logging
import uvicorn

from fastapi import FastAPI
from api.ws import router as ws_router
from api.rest import router as rest_router
import config

# --- Logging ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("angizo")
# httpx logs every request URL at INFO; keep it to warnings so no URL or query string reaches the log
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# --- App ---
app = FastAPI(
    title="Angizo Accessibility Agent",
    description="AI Accessibility Agent backend — modular monolith (FastAPI)",
    version="0.1.0",
)

app.include_router(ws_router)
app.include_router(rest_router)


@app.on_event("startup")
async def on_startup():
    logger.info(
        f"Angizo backend starting on {config.HOST}:{config.PORT}"
    )
    # Synthesise the acknowledgement phrases once, so every "Reading your changes." is instant
    import asyncio
    from tools.sarvam_tts import sarvam_tts_client
    from tools.speech import prewarm_acks
    asyncio.create_task(prewarm_acks(sarvam_tts_client))


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=config.HOST,
        port=config.PORT,
        reload=True,
    )
