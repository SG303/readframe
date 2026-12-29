import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    readwise_token: str
    gemini_api_key: str
    gemini_text_model: str
    gemini_image_model: str
    gemini_oil_image_model: str
    samsung_frame_host: str
    samsung_frame_port: int
    samsung_frame_name: str
    data_dir: Path
    port: int
    poll_interval_seconds: int
    timezone_name: str
    api_token: str
    backup_dir: Path | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "readframe.db"

    @property
    def books_dir(self) -> Path:
        return self.data_dir / "books"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def derivatives_dir(self) -> Path:
        return self.data_dir / "derivatives"

    @property
    def frame_token_path(self) -> Path:
        return self.data_dir / "frame_token.txt"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)


def load_config(env_path: Path | None = None) -> Config:
    if env_path is not None:
        load_dotenv(env_path, override=True)
    else:
        load_dotenv(override=False)

    data_dir = Path(os.environ.get("DATA_DIR", "./data")).resolve()
    return Config(
        readwise_token=os.environ.get("READWISE_TOKEN", "").strip(),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_text_model=os.environ.get("GEMINI_TEXT_MODEL", "gemini-4-neon").strip(),
        gemini_image_model=os.environ.get("GEMINI_IMAGE_MODEL", "gemini-nano-banana-3").strip(),
        gemini_oil_image_model=os.environ.get(
            "GEMINI_OIL_IMAGE_MODEL", "gemini-3-pro-image"
        ).strip(),
        samsung_frame_host=os.environ.get("SAMSUNG_FRAME_HOST", "").strip(),
        samsung_frame_port=int(os.environ.get("SAMSUNG_FRAME_PORT", "8002")),
        samsung_frame_name=os.environ.get("SAMSUNG_FRAME_NAME", "ReadFrame").strip() or "ReadFrame",
        data_dir=data_dir,
        backup_dir=Path(os.environ.get("BACKUP_DIR") or data_dir / "backups").resolve(),
        port=int(os.environ.get("PORT", "8765")),
        poll_interval_seconds=int(os.environ.get("POLL_INTERVAL_SECONDS", "60")),
        timezone_name=os.environ.get("TIMEZONE", "Europe/Zurich").strip() or "Europe/Zurich",
        api_token=os.environ.get("READFRAME_API_TOKEN", "").strip(),
    )
