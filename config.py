import os
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()

def env(name, default=""):
    return os.getenv(name, default)

DB = env("DATABASE_PATH", "./data/sentinela.db")
ADMIN_USERNAME = env("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = env("ADMIN_PASSWORD")
SECRET_KEY = env("SECRET_KEY")
WEBHOOK_SECRET = env("WEBHOOK_SECRET")
EVOLUTION_BASE_URL = env("EVOLUTION_BASE_URL").rstrip("/")
EVOLUTION_API_KEY = env("EVOLUTION_API_KEY")
WEBHOOK_BASE_URL = env("WEBHOOK_BASE_URL").rstrip("/")
LLM_BASE_URL = env("LLM_BASE_URL").rstrip("/")
LLM_API_KEY = env("LLM_API_KEY")
LLM_MODEL = env("LLM_MODEL")
TIMEZONE = env("TIMEZONE", "America/Sao_Paulo")
DEFAULTS = {"monitor_interval_minutes": env("MONITOR_INTERVAL_MINUTES", "15"), "response_timeout_minutes": env("RESPONSE_TIMEOUT_MINUTES", "60"), "business_start": env("BUSINESS_START", "08:00"), "business_end": env("BUSINESS_END", "17:00"), "business_days": "0,1,2,3,4", "message_limit": "30", "message_retention_days": env("MESSAGE_RETENTION_DAYS", "30"), **{f"rule_R{i:03d}": "1" for i in range(1,8)}}
