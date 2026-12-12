"""Configuration models and loader for NestCast."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8765
    public_host: str | None = None


class QuietHoursConfig(BaseModel):
    enabled: bool = False
    start: str = "23:00"
    end: str = "06:30"


class NestHubConfig(BaseModel):
    device_name: str = "Kitchen Display"
    known_hosts: list[str] = Field(default_factory=list)
    poll_interval_seconds: int = 15
    resume_delay_seconds: int = 60
    heartbeat_timeout_seconds: int = 180
    enabled: bool = True
    quiet_hours: QuietHoursConfig = Field(default_factory=QuietHoursConfig)


class BookmarkConfig(BaseModel):
    label: str
    path: str = "/"
    url: str | None = None


class TargetConfig(BaseModel):
    base_url: str = "http://desktop.local"
    hub_url: str = "http://desktop.local/"
    default_path: str = "/"
    use_proxy: bool = False
    proxy_port: int = 8766
    bookmarks: list[BookmarkConfig] = Field(
        default_factory=lambda: [
            BookmarkConfig(label="Recipes", path="/recipes"),
            BookmarkConfig(label="Home", path="/"),
        ]
    )


class SpotifyConfig(BaseModel):
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = "http://127.0.0.1:8765/api/spotify/callback"
    token_path: str = "data/spotify_tokens.json"
    poll_interval_seconds: int = 5


class KeepAliveConfig(BaseModel):
    enabled: bool = True
    dummy_interval_seconds: int = 480
    force_enable: bool = False
    caf_enabled: bool = False
    dummy_media: bool = False


class AppConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    nest_hub: NestHubConfig = Field(default_factory=NestHubConfig)
    target: TargetConfig = Field(default_factory=TargetConfig)
    spotify: SpotifyConfig = Field(default_factory=SpotifyConfig)
    keepalive: KeepAliveConfig = Field(default_factory=KeepAliveConfig)


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load configuration from YAML and .env/environment overrides."""
    load_dotenv(override=False)
    env_path = os.environ.get("NESTCAST_CONFIG")
    resolved_path = Path(path or env_path or "config.yaml")

    if not resolved_path.exists():
        cfg = AppConfig()
    else:
        raw_text = resolved_path.read_text(encoding="utf-8")
        data: Any = yaml.safe_load(raw_text) or {}
        if not isinstance(data, dict):
            raise ValueError(f"Expected mapping in config file {resolved_path}")
        cfg = AppConfig.model_validate(data)

    env_client_id = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
    if env_client_id:
        cfg.spotify.client_id = env_client_id

    env_client_secret = os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip()
    if env_client_secret:
        cfg.spotify.client_secret = env_client_secret

    env_redirect_uri = os.environ.get("SPOTIFY_REDIRECT_URI", "").strip()
    if env_redirect_uri:
        cfg.spotify.redirect_uri = env_redirect_uri

    return cfg
