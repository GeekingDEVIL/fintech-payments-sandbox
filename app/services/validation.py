"""Destination validation: IBAN (ISO 13616 mod-97), BIC/SWIFT (ISO 9362) and basic crypto address checks."""

import re

from app.config import CRYPTO_CURRENCIES
from app.errors import UnprocessableEntity

_IBAN_LENGTHS = {
    "AE": 23, "AT": 20, "BE": 16, "CH": 21, "DE": 22, "ES": 24, "FR": 27, "GB": 22, "IE": 22,
    "IT": 27, "LU": 20, "NL": 18, "PL": 28, "PT": 25, "SE": 24,
}  # fmt: skip
_BIC_RE = re.compile(r"^[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}([A-Z0-9]{3})?$")
_ETH_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
_TRON_RE = re.compile(r"^T[1-9A-HJ-NP-Za-km-z]{33}$")
_BTC_RE = re.compile(r"^(bc1[a-z0-9]{25,62}|[13][a-km-zA-HJ-NP-Z1-9]{25,34})$")


def normalize_iban(iban: str) -> str:
    return re.sub(r"\s+", "", iban).upper()


def is_valid_iban(iban: str) -> bool:
    iban = normalize_iban(iban)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", iban):
        return False
    expected = _IBAN_LENGTHS.get(iban[:2])
    if expected is not None and len(iban) != expected:
        return False
    rearranged = iban[4:] + iban[:4]
    numeric = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(numeric) % 97 == 1


def validate_iban(iban: str) -> str:
    if not is_valid_iban(iban):
        raise UnprocessableEntity("invalid_iban", "IBAN failed format or checksum validation", {"iban": iban})
    return normalize_iban(iban)


def validate_bic(bic: str) -> str:
    bic = bic.strip().upper()
    if not _BIC_RE.fullmatch(bic):
        raise UnprocessableEntity(
            "invalid_bic",
            "BIC/SWIFT must be 8 or 11 characters (bank, country, location, branch)",
            {"bic": bic},
        )
    return bic


def validate_crypto_address(address: str, currency: str) -> str:
    address = address.strip()
    if currency not in CRYPTO_CURRENCIES:
        raise UnprocessableEntity(
            "destination_currency_mismatch",
            f"{currency} wallets cannot pay out to a crypto address",
            {"currency": currency},
        )
    if currency == "BTC":
        ok = bool(_BTC_RE.fullmatch(address))
    else:  # ETH and ERC-20 / TRC-20 stablecoins
        ok = bool(_ETH_RE.fullmatch(address) or _TRON_RE.fullmatch(address))
    if not ok:
        raise UnprocessableEntity(
            "invalid_crypto_address", f"Address is not valid for {currency}", {"address": address}
        )
    return address
