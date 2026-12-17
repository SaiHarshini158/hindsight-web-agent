import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional

from backend.config import ROOT_DIR

logger = logging.getLogger("auth_service")

USERS_FILE = ROOT_DIR / "users.json"
TOKEN_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days


class AuthService:
    """Lightweight, persistent local authentication service using PBKDF2-SHA256 and signed tokens."""

    def __init__(self, users_file: Path = USERS_FILE):
        self.users_file = users_file
        self.secret_key = self._load_or_create_secret()
        self.users: Dict[str, Dict[str, Any]] = {}
        self.revoked_tokens: set[str] = set()
        self._load_users()
        self._ensure_demo_user()

    def _load_or_create_secret(self) -> str:
        env_secret = os.getenv("AUTH_SECRET_KEY", "").strip()
        if env_secret:
            return env_secret
        secret_file = ROOT_DIR / ".auth_secret"
        try:
            if secret_file.exists():
                existing = secret_file.read_text(encoding="utf-8").strip()
                if existing:
                    return existing
            generated = secrets.token_hex(32)
            secret_file.write_text(generated, encoding="utf-8")
            return generated
        except Exception as exc:
            logger.warning("Could not persist auth secret, using ephemeral secret: %s", exc)
            return secrets.token_hex(32)

    def _load_users(self) -> None:
        if not self.users_file.exists():
            self.users = {}
            return
        try:
            data = json.loads(self.users_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.users = data
        except Exception as exc:
            logger.warning("Failed to load users.json: %s", exc)
            self.users = {}

    def _persist_users(self) -> None:
        try:
            self.users_file.write_text(
                json.dumps(self.users, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.error("Failed to save users.json: %s", exc)

    def _ensure_demo_user(self) -> None:
        demo_email = "demo@qubix.ai"
        if demo_email not in self.users:
            self.register_user(
                name="Qubix Demo User",
                email=demo_email,
                password="qubix1234",
                role="architect",
            )

    @staticmethod
    def _normalize_email(email: str) -> str:
        return email.strip().lower()

    @staticmethod
    def _hash_password(password: str, salt: Optional[str] = None) -> tuple[str, str]:
        salt_hex = salt or secrets.token_hex(16)
        derived = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt_hex.encode("utf-8"),
            120_000,
        ).hex()
        return salt_hex, derived

    def _verify_password(self, password: str, salt: str, expected_hash: str) -> bool:
        _, actual_hash = self._hash_password(password, salt=salt)
        return hmac.compare_digest(actual_hash, expected_hash)

    @staticmethod
    def _public_user(user: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": user["id"],
            "name": user["name"],
            "email": user["email"],
            "role": user.get("role", "member"),
        }

    def register_user(self, name: str, email: str, password: str, role: str = "member") -> Dict[str, Any]:
        clean_email = self._normalize_email(email)
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Full name is required.")
        if "@" not in clean_email or "." not in clean_email.split("@")[-1]:
            raise ValueError("Please enter a valid email address.")
        if len(password) < 6:
            raise ValueError("Password must be at least 6 characters.")
        if clean_email in self.users:
            raise ValueError("An account with this email already exists.")

        salt, pwd_hash = self._hash_password(password)
        user_record = {
            "id": f"usr_{secrets.token_hex(6)}",
            "name": clean_name,
            "email": clean_email,
            "role": role,
            "salt": salt,
            "password_hash": pwd_hash,
            "created_at": int(time.time()),
        }
        self.users[clean_email] = user_record
        self._persist_users()
        return self._public_user(user_record)

    def authenticate(self, email: str, password: str) -> Optional[Dict[str, Any]]:
        clean_email = self._normalize_email(email)
        user = self.users.get(clean_email)
        if not user:
            return None
        if not self._verify_password(password, user["salt"], user["password_hash"]):
            return None
        return self._public_user(user)

    def create_token(self, user: Dict[str, Any]) -> str:
        exp = int(time.time()) + TOKEN_TTL_SECONDS
        payload = f"{user['email']}|{exp}|{secrets.token_hex(8)}"
        sig = hmac.new(
            self.secret_key.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"{payload}|{sig}"

    def verify_token(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token or token in self.revoked_tokens:
            return None
        parts = token.split("|")
        if len(parts) != 4:
            return None
        email, exp_str, nonce, provided_sig = parts
        payload = f"{email}|{exp_str}|{nonce}"
        expected_sig = hmac.new(
            self.secret_key.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(provided_sig, expected_sig):
            return None
        try:
            if int(exp_str) < int(time.time()):
                return None
        except ValueError:
            return None
        user = self.users.get(self._normalize_email(email))
        if not user:
            return None
        return self._public_user(user)

    def revoke_token(self, token: Optional[str]) -> None:
        if token:
            self.revoked_tokens.add(token)


auth_service = AuthService()
