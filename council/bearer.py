"""Bearer-token check for the council's machine-to-machine endpoints.

The documents API is called by a script on a council member's computer. It
has its own token, and only the token's SHA-256 is kept in settings: the token
itself never touches the repository.
"""
import hashlib
import hmac


def bearer_matches(auth_header, expected_sha256):
    """True when ``Authorization: Bearer <token>`` hashes to ``expected_sha256``.

    A blank expected hash means the endpoint is switched off: nothing matches.
    """
    expected = (expected_sha256 or '').strip().lower()
    if not expected or not auth_header:
        return False
    scheme, _, token = auth_header.partition(' ')
    token = token.strip()
    if scheme.lower() != 'bearer' or not token:
        return False
    digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    return hmac.compare_digest(digest, expected)
