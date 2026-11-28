import os
import ssl
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise ValueError("DATABASE_URL is missing from .env")

database_url = make_url(DATABASE_URL)
query = dict(database_url.query)
sslmode = query.pop("sslmode", os.getenv("DATABASE_SSL_MODE", "require")).lower()
if sslmode not in ("disable", "require", "verify-ca", "verify-full"):
    raise ValueError("DATABASE_SSL_MODE must be disable, require, verify-ca, or verify-full.")
database_url = database_url.set(
    drivername="postgresql+pg8000",
    query=query,
)

connect_args = {}
if sslmode != "disable":
    if sslmode == "require":
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.check_hostname = False
        tls.verify_mode = ssl.CERT_NONE
    else:
        tls = ssl.create_default_context(cafile=os.getenv("DATABASE_SSL_CA"))
        if sslmode == "verify-ca":
            tls.check_hostname = False
    connect_args["ssl_context"] = tls

engine = create_engine(
    database_url,
    pool_pre_ping=True,
    connect_args=connect_args,
)


def test_connection() -> bool:
    try:
        with engine.connect() as connection:
            result = connection.execute(text("SELECT version();"))
            print("Database connected successfully!")
            print(result.scalar())
            return True
    except Exception as error:
        print("Database connection failed!")
        print(type(error).__name__)
        return False


if __name__ == "__main__":
    test_connection()
