from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

from app.core.config import settings

def tls_connect_args():
    """Production PostgreSQL connections verify server certificates and hostnames."""
    if not settings.DATABASE_URL.startswith(("postgresql", "postgres")):
        return {}
    mode = settings.DATABASE_SSL_MODE or ("verify-full" if settings.is_production else None)
    if mode is None:
        return {}
    result = {"sslmode": mode}
    if settings.DATABASE_SSL_ROOT_CERT:
        result["sslrootcert"] = settings.DATABASE_SSL_ROOT_CERT
    return result


engine = create_engine(settings.DATABASE_URL, pool_pre_ping=True, connect_args=tls_connect_args())

SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

Base = declarative_base()

    
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
