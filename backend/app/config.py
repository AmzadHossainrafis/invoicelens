from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://invoicelens:invoicelens@localhost:5432/invoicelens"
    redis_url: str = "redis://localhost:6379/0"
    upload_dir: str = "/data/uploads"
    max_upload_mb: int = 50
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    gemini_embed_model: str = "gemini-embedding-001"
    api_key: str = "change-me"
    llm_concurrency: int = 3
    gemini_timeout_s: int = 120
    gemini_thinking_budget: int = 0
    # fallback: when Gemini fails, the same request goes to Anthropic Claude (off while the key is empty)
    anthropic_api_key: str = ""
    fallback_model: str = "claude-haiku-5-5"
    fallback_timeout_s: int = 120
    gemini_attempts_before_fallback: int = 2  # with a fallback configured: fail over sooner
    # scanned pages: use Gemini vision instead of OCR text when OCR confidence is below the threshold
    vision_mode: str = "auto"  # auto | always | off
    vision_ocr_threshold: float = 0.90
    vision_max_pages: int = 300
    # invoice check before extraction: a document that is clearly not an invoice is stopped
    invoice_check: bool = True
    invoice_check_confidence: float = 0.9  # stop only when the model is at least this sure
    review_confidence_threshold: float = 0.7
    amount_tolerance: float = 0.02
    cors_origins: str = "http://localhost:3000"
    log_level: str = "INFO"   # DEBUG | INFO | WARNING | ERROR
    log_format: str = "text"  # text | json (one JSON object per line, for a log collector)
    log_file: str = ""        # optional: also append logs here (compose: ./logs/<service>.log)
    # accounts
    session_days: int = 14              # a login lasts this long
    login_attempts_per_15min: int = 10  # per email address, and 5x that per client IP
    signups_per_hour_per_ip: int = 20


settings = Settings()
