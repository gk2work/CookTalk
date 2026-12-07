import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    mode: str = os.getenv("CHEFTALK_MODE", "local")
    demo: bool = os.getenv("CHEFTALK_DEMO") == "1"
    models: Path = Path(os.getenv("CHEFTALK_MODELS", ROOT / "models")).resolve()
    database: Path = Path(os.getenv("CHEFTALK_DB", ROOT / ".cheftalk" / "progress.sqlite"))
    recipes: Path = Path(
        os.getenv("CHEFTALK_RECIPES", Path(__file__).parent / "data" / "recipes.json")
    )
    whisper_model: str = os.getenv("CHEFTALK_WHISPER_MODEL", "ggml-base.en.bin")
    llama_server: str = os.getenv("CHEFTALK_LLAMA_SERVER", "llama-server")
    whisper_server: str = os.getenv("CHEFTALK_WHISPER_SERVER", "whisper-server")
    llama_port: int = int(os.getenv("CHEFTALK_LLAMA_PORT", "18091"))
    whisper_port: int = int(os.getenv("CHEFTALK_WHISPER_PORT", "18092"))
    onset: float = float(os.getenv("CHEFTALK_VAD_ONSET", "0.60"))
    release: float = float(os.getenv("CHEFTALK_VAD_RELEASE", "0.36"))
    endpoint_ms: int = int(os.getenv("CHEFTALK_ENDPOINT_MS", "544"))
    tool_delay: float = float(os.getenv("CHEFTALK_TOOL_DELAY", "5"))
    ttl: int = int(os.getenv("CHEFTALK_RESUME_TTL", "86400"))
    origins: tuple[str, ...] = tuple(
        os.getenv(
            "CHEFTALK_ORIGINS",
            "http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:5173,http://localhost:5173",
        ).split(",")
    )

    def __post_init__(self):
        if self.mode not in {"local", "fake"}:
            raise ValueError("CHEFTALK_MODE must be local or fake")
        if not 0 < self.release < self.onset <= 1 or not 192 <= self.endpoint_ms <= 2000:
            raise ValueError(
                "Set VAD thresholds to 0 < release < onset <= 1 and endpoint to 192–2000 ms"
            )
        if not 0 <= self.tool_delay <= 15 or self.ttl < 1 or self.llama_port == self.whisper_port:
            raise ValueError("Check demo delay, credential TTL, and model ports")
