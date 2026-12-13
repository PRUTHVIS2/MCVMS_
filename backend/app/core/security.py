"""Passwords, login tokens and encryption of camera addresses.

WHY: whoever knows the signing key of the login tokens can sign in as anyone. The key therefore comes from JWT_SECRET
in `.env`, which is never committed; the one in `config/app.yaml` is public. If everybody must sign in again after
each restart, set JWT_SECRET to a private text of at least 32 characters.
"""

import logging
import os
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from passlib.context import CryptContext

from app.config import config

logger = logging.getLogger(__name__)

_MIN_SECRET_LEN = 32  # HS256 needs a key of at least 256 bits (RFC 7518)


def signing_key(private: str | None, public: str | None) -> str:
    """The key for login tokens: the private one when it is usable, otherwise a random one for this run."""
    if private and len(private) >= _MIN_SECRET_LEN and private != public:
        return private
    logger.warning(
        "JWT_SECRET in .env is missing, too short or the public value from config/app.yaml. "
        "Using a random key: everybody must sign in again after each restart."
    )
    return secrets.token_urlsafe(_MIN_SECRET_LEN)


load_dotenv()
_SIGNING_KEY = signing_key(os.getenv("JWT_SECRET"), config.auth.get("secret_key"))

pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(UTC) + expires_delta
    else:
        expire = datetime.now(UTC) + timedelta(minutes=1440) # 24h
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, _SIGNING_KEY, algorithm="HS256")
    return encoded_jwt

def decode_access_token(token: str) -> dict | None:
    try:
        decoded_token = jwt.decode(token, _SIGNING_KEY, algorithms=["HS256"])
        return decoded_token
    except jwt.PyJWTError:
        return None

fernet = Fernet(config.auth.get("fernet_key", Fernet.generate_key().decode()))

def encrypt_url(url: str) -> str:
    return fernet.encrypt(url.encode()).decode()

def decrypt_url(encrypted: str) -> str:
    return fernet.decrypt(encrypted.encode()).decode()
