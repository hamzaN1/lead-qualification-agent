from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Models. "openai" uses the LLM; "rules" uses the offline keyword extractor and a
    # template writer, so the whole flow runs without an API key.
    openai_api_key: str = ""
    openai_model: str = "gpt-4.1-mini"
    extractor: Literal["openai", "rules"] = "openai"
    writer: Literal["openai", "template"] = "openai"
    max_rewrites: int = 2

    # Business data
    icp_path: Path = Path("data/icp.json")
    companies_path: Path = Path("data/companies.json")
    offer_path: Path = Path("data/offer.md")
    timezone: str = "Asia/Dubai"
    sender_name: str = "Rania Aziz"
    sender_title: str = "Sales Engineer, Sahel Solar"
    booking_link: str = "https://cal.example.com/sahel-solar/site-assessment"

    # Storage
    database_url: str = "sqlite:///./state/leadflow.db"
    checkpoint_path: str = "state/checkpoints.sqlite"  # LangGraph thread state

    # Delivery
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = "rania@sahel-solar.example"
    hubspot_token: str = ""  # optional: mirror contacts/notes to HubSpot

    # Access
    webhook_secret: str = ""  # if set, POST /webhooks/lead needs X-Webhook-Secret
    admin_username: str = "admin"
    admin_password: str = "change-me"


@lru_cache
def get_settings() -> Settings:
    return Settings()
