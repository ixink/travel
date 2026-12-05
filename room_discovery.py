import re
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import inspect

from extensions import db


PROPERTY_TYPES = (
    ('guesthouse', 'Guesthouse', 'অতিথিশালা'),
    ('hotel', 'Hotel', 'হোটেল'),
    ('apartment', 'Apartment', 'অ্যাপার্টমেন্ট'),
    ('homestay', 'Homestay', 'হোমস্টে'),
    ('resort', 'Resort', 'রিসোর্ট'),
    ('other', 'Other', 'অন্যান্য'),
)
PROPERTY_TYPE_IDS = frozenset(slug for slug, _, _ in PROPERTY_TYPES)
MAX_GUESTS = 20


class RoomDetails(db.Model):
    __tablename__ = 'room_details'
    __table_args__ = (
        db.CheckConstraint(f'max_guests BETWEEN 1 AND {MAX_GUESTS}', name='room_details_guest_range'),
        db.CheckConstraint(
            "(latitude IS NULL AND longitude IS NULL) OR "
            "(latitude IS NOT NULL AND longitude IS NOT NULL "
            "AND latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180)",
            name='room_details_coordinate_pair',
        ),
    )

    room_id = db.Column(db.Integer, db.ForeignKey('rooms.id', ondelete='CASCADE'), primary_key=True)
    property_type = db.Column(db.String(25), nullable=False)
    max_guests = db.Column(db.Integer, nullable=False)
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)


class BookingGuestCount(db.Model):
    __tablename__ = 'booking_guest_counts'
    __table_args__ = (
        db.CheckConstraint(f'guest_count BETWEEN 1 AND {MAX_GUESTS}', name='booking_guests_range'),
    )

    booking_id = db.Column(db.Integer, db.ForeignKey('bookings.id', ondelete='CASCADE'), primary_key=True)
    guest_count = db.Column(db.Integer, nullable=False)


def room_details_ready():
    inspector = inspect(db.session.connection())
    return inspector.has_table(RoomDetails.__tablename__) and inspector.has_table(BookingGuestCount.__tablename__)


def details_for_room(room_id):
    if room_details_ready():
        return db.session.get(RoomDetails, room_id)
    return None


def booking_guest_counts(bookings):
    booking_ids = [booking.id for booking in bookings]
    if not booking_ids or not room_details_ready():
        return {}
    rows = db.session.execute(
        db.select(BookingGuestCount).where(BookingGuestCount.booking_id.in_(booking_ids)),
    ).scalars()
    return {row.booking_id: row.guest_count for row in rows}


def normalise_guest_count(raw):
    if raw is None:
        return 1
    if re.fullmatch(r'[0-9]{1,2}', str(raw)) and 1 <= int(raw) <= MAX_GUESTS:
        return int(raw)
    raise ValueError('Invalid guest count')


def approximate_coordinate(raw, limit):
    if not re.fullmatch(r'[+-]?(?:[0-9]{1,3}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})', raw):
        raise ValueError('Invalid coordinate')
    coordinate = Decimal(raw)
    if abs(coordinate) > limit:
        raise ValueError('Coordinate is outside its valid range')
    return float(coordinate.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def room_discovery_values(form):
    property_type = form.get('property_type', 'other').strip()
    if property_type not in PROPERTY_TYPE_IDS:
        raise ValueError('Invalid property type')
    latitude = form.get('latitude', '').strip()
    longitude = form.get('longitude', '').strip()
    if bool(latitude) != bool(longitude):
        raise ValueError('Provide both map coordinates')
    return {
        'property_type': property_type,
        'max_guests': normalise_guest_count(form.get('max_guests')),
        'latitude': approximate_coordinate(latitude, 90) if latitude else None,
        'longitude': approximate_coordinate(longitude, 180) if longitude else None,
    }
