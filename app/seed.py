"""Seed a demo merchant with wallets, a confirmed deposit and a payout so the API has data to explore.

    python -m app.seed

Demo API key (deterministic so docs and Postman collections can reference it): sk_test_demo_merchant_key
"""

from decimal import Decimal

from sqlalchemy import select

from app.auth import hash_key
from app.database import SessionLocal, init_db
from app.ids import new_id
from app.models import Merchant, Wallet
from app.services import deposits, ledger

DEMO_API_KEY = "sk_test_demo_merchant_key"


def seed() -> dict[str, str]:
    init_db()
    db = SessionLocal()
    try:
        merchant = db.scalar(select(Merchant).where(Merchant.email == "demo@sandbox.test"))
        if merchant is None:
            merchant = Merchant(
                id=new_id("mch"),
                name="Demo Merchant",
                email="demo@sandbox.test",
                api_key_hash=hash_key(DEMO_API_KEY),
            )
            db.add(merchant)
            db.commit()
            db.refresh(merchant)
            wallets = {}
            for currency in ("USDT", "EUR", "BTC"):
                wallet = Wallet(id=new_id("wal"), merchant_id=merchant.id, currency=currency)
                db.add(wallet)
                wallets[currency] = wallet
            db.commit()
            for currency, amount in (("USDT", "25000"), ("EUR", "12000.50"), ("BTC", "0.75")):
                wallet = ledger.get_wallet(db, merchant.id, wallets[currency].id)
                from app.schemas import DepositCreate

                dep = deposits.create_deposit(
                    db, merchant, DepositCreate(wallet_id=wallet.id, amount=Decimal(amount), reference="seed")
                )
                deposits.confirm_deposit(db, merchant, dep.id, None, 12)
        print(f"Demo merchant: {merchant.id}\nAPI key: {DEMO_API_KEY}")
        return {"merchant_id": merchant.id, "api_key": DEMO_API_KEY}
    finally:
        db.close()


if __name__ == "__main__":
    seed()
