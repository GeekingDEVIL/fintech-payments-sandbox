import secrets


def new_id(prefix: str) -> str:
    """Stripe-style prefixed identifiers, e.g. wal_3f9a... Easy to read in logs and bug reports."""
    return f"{prefix}_{secrets.token_hex(12)}"


def new_api_key() -> str:
    return f"sk_test_{secrets.token_urlsafe(32)}"


def new_webhook_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(32)}"
