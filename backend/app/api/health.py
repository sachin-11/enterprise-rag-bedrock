from pathlib import Path

from fastapi import APIRouter

router = APIRouter()

# The commit this server was built from. The deploy job writes the file, so it is missing locally.
_VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"
VERSION = _VERSION_FILE.read_text(encoding="utf-8").strip() if _VERSION_FILE.exists() else "unknown"


@router.get("/health")
def health_check() -> dict[str, str]:
    """Railway sends traffic to a new server only after this answers 200.

    It checks only that this process is up. Checking AWS or OpenAI here would let
    an outage on their side block every deploy, including one that fixes it.
    """
    return {"status": "ok", "version": VERSION}
