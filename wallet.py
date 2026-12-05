from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import inspect, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from extensions import db


MIN_TOPUP_MINOR = 1_000
MAX_TOPUP_MINOR = 10_000_000
MAX_BALANCE_MINOR = 9_000_000_000_000_000


class WalletError(ValueError):
    pass


class WalletAccount(db.Model):
    __tablename__ = 'wallet_accounts'
    __table_args__ = (
        db.CheckConstraint('balance_minor >= 0', name='wallet_balance_nonnegative'),
    )

    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True)
    balance_minor = db.Column(db.BigInteger, nullable=False, default=0)
    user = db.relationship('User')


class WalletEntry(db.Model):
    __tablename__ = 'wallet_entries'
    __table_args__ = (
        db.CheckConstraint('delta_minor <> 0', name='wallet_entry_nonzero'),
        db.CheckConstraint('balance_after_minor >= 0', name='wallet_entry_balance_nonnegative'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('wallet_accounts.user_id'), nullable=False, index=True)
    delta_minor = db.Column(db.BigInteger, nullable=False)
    balance_after_minor = db.Column(db.BigInteger, nullable=False)
    kind = db.Column(db.String(30), nullable=False)
    reference = db.Column(db.String(120), unique=True, nullable=False)
    note = db.Column(db.String(250), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    account = db.relationship('WalletAccount')
    actor = db.relationship('User', foreign_keys=[actor_id])


class WalletTopUp(db.Model):
    __tablename__ = 'wallet_topups'
    __table_args__ = (
        db.CheckConstraint('amount_minor > 0', name='wallet_topup_positive'),
    )

    id = db.Column(db.String(36), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    amount_minor = db.Column(db.BigInteger, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending')
    checkout_url = db.Column(db.Text)
    invoice_id = db.Column(db.String(80), unique=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


def wallet_schema_ready():
    inspector = inspect(db.session.connection())
    return all(inspector.has_table(table.name) for table in (
        WalletEntry.__table__, WalletTopUp.__table__, WalletAccount.__table__,
    ))


def amount_to_minor(value):
    """Parse a currency amount with at most two decimal places."""
    text = str(value).strip()
    if len(text) > 40:
        raise WalletError('Enter a valid amount with up to two decimal places.')
    try:
        number = Decimal(text)
        if number.is_finite() and abs(number) <= Decimal(MAX_BALANCE_MINOR) / 100:
            minor = number * 100
            if minor == minor.to_integral_value():
                return int(minor)
    except InvalidOperation:
        pass
    raise WalletError('Enter a valid amount with up to two decimal places.')


def wallet_money(minor):
    return f'{Decimal(minor) / 100:,.2f}'


def wallet_balance(user_id):
    balance = db.session.execute(
        db.select(WalletAccount.balance_minor).where(WalletAccount.user_id == user_id),
    ).scalar_one_or_none()
    return balance or 0


def wallet_insert(table, values, conflict_column):
    dialect = db.session.get_bind().dialect.name
    insert = {'postgresql': postgres_insert, 'sqlite': sqlite_insert}[dialect]
    statement = insert(table).values(**values).on_conflict_do_nothing(
        index_elements=[conflict_column],
    )
    return db.session.execute(statement).rowcount == 1


def post_wallet_entry(user_id, delta_minor, kind, reference, note, actor_id=None):
    """Apply an idempotent ledger entry inside the caller's transaction."""
    if type(delta_minor) is not int or delta_minor == 0 or abs(delta_minor) > MAX_BALANCE_MINOR:
        raise WalletError('The adjustment amount is outside wallet limits.')

    wallet_insert(WalletAccount.__table__, {
        'user_id': user_id,
        'balance_minor': 0,
    }, 'user_id')

    # Serialize balance changes for this account before assigning the ledger
    # entry its final balance. The upsert already takes SQLite's writer lock.
    balance = db.session.execute(
        db.select(WalletAccount.balance_minor).where(WalletAccount.user_id == user_id)
        .with_for_update(key_share=True),
    ).scalar_one()
    existing = db.session.execute(
        db.select(WalletEntry).where(WalletEntry.reference == reference),
    ).scalar_one_or_none()
    if existing:
        if (existing.user_id, existing.delta_minor, existing.kind, existing.note, existing.actor_id) != (
            user_id, delta_minor, kind, note, actor_id,
        ):
            raise WalletError('This transaction reference has already been used.')
        return False

    new_balance = balance + delta_minor
    if not 0 <= new_balance <= MAX_BALANCE_MINOR:
        raise WalletError('Insufficient wallet balance.' if delta_minor < 0 else 'Wallet balance limit reached.')
    entry_created = wallet_insert(WalletEntry.__table__, {
        'user_id': user_id,
        'delta_minor': delta_minor,
        'balance_after_minor': new_balance,
        'kind': kind,
        'reference': reference,
        'note': note,
        'actor_id': actor_id,
    }, 'reference')
    if not entry_created:
        raise WalletError('This transaction reference has already been used.')

    db.session.execute(
        update(WalletAccount).where(WalletAccount.user_id == user_id).values(balance_minor=new_balance),
    )
    return True


def refund_payment_to_wallet(booking, payment, actor_id, reason, amount_minor=None):
    """Refund a recorded payment. The caller holds the booking and payment locks."""
    if payment.booking_id != booking.id or payment.user_id != booking.user_id:
        raise WalletError('Payment does not belong to this booking.')
    if payment.status in ('REFUNDED', 'PARTIALLY_REFUNDED'):
        return False
    if payment.status not in ('CONFIRMED', 'PAID') and not (
        payment.status == 'REVIEW_REQUIRED' and payment.method == 'uddoktapay'
    ):
        raise WalletError('This payment has not been confirmed.')

    paid_minor = amount_to_minor(payment.amount)
    minor = paid_minor if amount_minor is None else amount_minor
    if type(minor) is not int or not 0 < minor <= paid_minor:
        raise WalletError('The refund must be positive and cannot exceed the recorded payment.')
    created = post_wallet_entry(
        booking.user_id, minor, 'refund', f'refund:{payment.id}', reason, actor_id,
    )
    payment.status = 'REFUNDED' if minor == paid_minor else 'PARTIALLY_REFUNDED'
    return created
