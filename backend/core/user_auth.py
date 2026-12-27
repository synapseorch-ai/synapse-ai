"""
User authentication utilities for the Synapse login gate.
Provides bcrypt password hashing and HS256 JWT session tokens.
"""
import hashlib
import hmac
import os
import time
import bcrypt
import jwt
from typing import Optional

_ALG = "HS256"
_EXP = 86400 * 7  # 7 days


def get_jwt_secret() -> str:
    s = os.getenv("SYNAPSE_JWT_SECRET", "")
    if not s:
        raise RuntimeError("SYNAPSE_JWT_SECRET is not configured")
    return s


def hash_password(plaintext: str) -> str:
    return bcrypt.hashpw(plaintext.encode(), bcrypt.gensalt()).decode()


def verify_password(plaintext: str, hashed: str) -> bool:
    if not hashed:
        return False
    return bcrypt.checkpw(plaintext.encode(), hashed.encode())


def password_fingerprint(password_hash: str) -> str:
    """What a session carries of the password it was made with (F1904): one way and keyed, since the session is
    readable by whoever holds it and the stored hash must not be."""
    return hmac.new(get_jwt_secret().encode(), password_hash.encode(), hashlib.sha256).hexdigest()[:32]


def create_session_token(username: str, password_hash: str) -> str:
    """A login session. It is good for as long as `password_hash` is the stored one, 7 days at most."""
    now = int(time.time())
    payload = {
        "sub": username,
        "pwf": password_fingerprint(password_hash),
        "iat": now,
        "exp": now + _EXP,
        "iss": "synapse",
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=_ALG)


def password_unchanged(claims: dict, password_hash: Optional[str]) -> bool:
    """Whether a login session was made with the password stored now (F1904), so changing it signs out every other
    browser. One with no fingerprint is from before this rule: it can't be told from one made with an old password."""
    made_with = claims.get("pwf")
    return bool(made_with) and bool(password_hash) and hmac.compare_digest(
        str(made_with), password_fingerprint(password_hash))


def verify_session_token(token: str, password_hash: Optional[str]) -> Optional[str]:
    """Who a login session signs in, or None: not ours, run out, or made with a password since replaced."""
    claims = session_claims(token)
    return claims.get("sub") if claims and password_unchanged(claims, password_hash) else None


# ── The access link (login off) ─────────────────────────────────────────────
#
# With login off, Synapse is still not open to whoever can reach its port: the
# launcher and the Docker entrypoint generate SYNAPSE_ACCESS_TOKEN and hand out
# a link carrying it (`http://host:3000/?token=…`), Jupyter-style. Presenting
# it once mints a session like a password login does. The session carries the
# token's fingerprint, so rotating the token signs out everyone who used the
# old one, and it is worthless once login is turned on — a password always
# wins over the link.

ACCESS_SUBJECT = "access-link"


def access_token() -> str:
    """This install's access token, or "" when none is configured."""
    return os.getenv("SYNAPSE_ACCESS_TOKEN", "")


def access_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:32]


def access_token_matches(presented: str) -> bool:
    expected = access_token()
    return bool(expected) and bool(presented) and hmac.compare_digest(presented, expected)


def create_access_session() -> str:
    now = int(time.time())
    payload = {
        "sub": ACCESS_SUBJECT,
        "atf": access_fingerprint(access_token()),
        "iat": now,
        "exp": now + _EXP,
        "iss": "synapse",
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=_ALG)


def session_claims(token: str) -> Optional[dict]:
    """The session's claims if it is ours and unexpired, else None."""
    if not token:
        return None
    try:
        return jwt.decode(token, get_jwt_secret(), algorithms=[_ALG],
                          options={"verify_iss": True}, issuer="synapse")
    except Exception:
        return None
