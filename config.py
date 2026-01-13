import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-change-me")
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL", "sqlite:///cloudledger.db")
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    APP_VERSION = os.getenv("APP_VERSION", "0.9.0-mvp")
    CLOUD_REGION = os.getenv("CLOUD_REGION", "eu-central")
    CLOUD_PROVIDER = os.getenv("CLOUD_PROVIDER", "VPS")
    CLOUD_SYNC_ENABLED = os.getenv("CLOUD_SYNC_ENABLED", "true").lower() in {"1", "true", "yes"}
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH", str(10 * 1024 * 1024)))  # 10MB
