"""config.toml の読み込み。"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _venv_dub() -> list[str]:
    # `uv run` を挟まず直接起動する。シグナルを確実に dub へ届けるため
    return [str(Path(sys.executable).with_name("dub"))]


class Engine(BaseModel):
    """エンジンの起動のしかた。"""

    model_config = ConfigDict(extra="forbid")

    command: list[str] = Field(default_factory=_venv_dub, min_length=1)
    config: Path | None = None

    @field_validator("command", mode="before")
    @classmethod
    def _accept_string(cls, v):
        return [v] if isinstance(v, str) else v

    @field_validator("config")
    @classmethod
    def _absolute(cls, v: Path | None):
        return v and v.expanduser().resolve()


class Config(BaseModel):
    """サーバーの設定と、データの置き場所。"""

    model_config = ConfigDict(extra="forbid")

    base_url: str
    port: int = 8710
    data_dir: Path = Field(Path("~/.local/share/podcast-dub-server"), validate_default=True)
    refresh_interval_min: int = Field(60, ge=1)
    audio_kbps: int = Field(64, ge=32, le=160)  # 上限は、エンジンの出力の 160kbps
    keep_workdir: bool = False
    engine: Engine = Field(default_factory=Engine)

    @field_validator("base_url")
    @classmethod
    def _no_trailing_slash(cls, v: str):
        return v.rstrip("/")

    @field_validator("data_dir")
    @classmethod
    def _absolute(cls, v: Path):
        return v.expanduser().resolve()

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    def show_dir(self, slug: str) -> Path:
        return self.data_dir / "shows" / slug

    def work_dir(self, episode_id: int) -> Path:
        return self.data_dir / "work" / str(episode_id)


def load_config(path: Path) -> Config:
    """config.toml を読む。正しくなければ ValueError。"""
    return Config.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))
