"""Bearer-token checks for the small machine-to-machine endpoints.

The blog publish API and the newsletter campaign API are called by scripts
(the parish assistant on a priest's or secretary's computer). Each has its
own token, and only the token's SHA-256 is kept in settings — the token
itself never touches the repository or the database.
"""
import hashlib
import hmac


def bearer_matches(auth_header, expected_sha256):
    """True when ``Authorization: Bearer <token>`` hashes to ``expected_sha256``.

    A blank expected hash means the endpoint is switched off: nothing matches.
    """
    expected = (expected_sha256 or "").strip().lower()
    if not expected or not auth_header:
        return False
    scheme, _, token = auth_header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return False
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, expected)
