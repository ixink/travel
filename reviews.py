from datetime import date, datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, flash, redirect, request, session, url_for
from sqlalchemy import func, inspect
from sqlalchemy.exc import IntegrityError

from extensions import db


class RoomReview(db.Model):
    __tablename__ = 'room_reviews'
    __table_args__ = (
        db.CheckConstraint('rating >= 1 AND rating <= 5', name='room_review_rating_valid'),
    )

    id = db.Column(db.Integer, primary_key=True)
    room_id = db.Column(db.Integer, db.ForeignKey('rooms.id'), nullable=False, index=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('bookings.id'), nullable=False, unique=True)
    rating = db.Column(db.SmallInteger, nullable=False)
    body = db.Column(db.String(1000), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


def room_reviews_ready():
    return inspect(db.session.connection()).has_table(RoomReview.__tablename__)


def room_review_summaries(room_ids):
    room_ids = list(room_ids)
    if not room_ids or not room_reviews_ready():
        return {}
    rows = db.session.execute(
        db.select(RoomReview.room_id, func.avg(RoomReview.rating), func.count(RoomReview.id))
        .where(RoomReview.room_id.in_(room_ids))
        .group_by(RoomReview.room_id),
    )
    return {room_id: {'average': float(average), 'count': count} for room_id, average, count in rows}


def dhaka_today():
    return datetime.now(ZoneInfo('Asia/Dhaka')).date()


def completed_stay(booking, today):
    if booking.status != 'confirmed' or booking.payment_status != 'paid':
        return False
    try:
        checkout = date.fromisoformat(booking.checkout)
    except (TypeError, ValueError):
        return False
    return checkout.isoformat() == booking.checkout and checkout < today


def unreviewed_bookings(Booking, Room, user_id, room_id=None):
    if not user_id or not room_reviews_ready():
        return []
    today = dhaka_today()
    query = (
        db.select(Booking)
        .join(Room, Room.id == Booking.room_id)
        .where(
            Booking.user_id == user_id,
            Booking.status == 'confirmed',
            Booking.payment_status == 'paid',
            Booking.checkout < today.isoformat(),
            Room.owner_id != user_id,
            ~db.select(RoomReview.id).where(RoomReview.booking_id == Booking.id).exists(),
        )
        .order_by(Booking.checkout.desc(), Booking.id.desc())
    )
    if room_id is not None:
        query = query.where(Booking.room_id == room_id)
    return [booking for booking in db.session.scalars(query) if completed_stay(booking, today)]


def register_reviews(app, Booking, Room, User, lock_booking, verify_form_csrf, tr):
    reviews = Blueprint('reviews', __name__)

    @reviews.post('/bookings/<int:booking_id>/review')
    def create_review(booking_id):
        user = db.session.get(User, session['user_id']) if session.get('user_id') else None
        if not user or user.blocked:
            abort(403)
        verify_form_csrf()
        if not room_reviews_ready():
            abort(503)

        booking = lock_booking(booking_id)
        if not booking or booking.user_id != user.id:
            abort(404)
        if booking.room.owner_id == user.id or not completed_stay(booking, dhaka_today()):
            abort(403)

        target = url_for('room_detail', room_id=booking.room_id, _anchor='reviews')
        rating = request.form.get('rating', type=int)
        body = request.form.get('body', '').strip()
        if rating not in (1, 2, 3, 4, 5) or len(body) > 1000:
            flash(tr('Choose a rating from 1 to 5 stars and keep your review under 1,000 characters.',
                     '১ থেকে ৫টি তারা বেছে নিন এবং পর্যালোচনা ১,০০০ অক্ষরের মধ্যে রাখুন।'), 'warning')
            return redirect(target, code=303)

        db.session.add(RoomReview(
            room_id=booking.room_id, booking_id=booking.id, rating=rating, body=body,
        ))
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            if not db.session.scalar(
                db.select(RoomReview.id).where(RoomReview.booking_id == booking_id),
            ):
                raise
            flash(tr('You have already reviewed this booking.', 'আপনি এই বুকিংয়ের পর্যালোচনা আগেই দিয়েছেন।'), 'info')
        else:
            flash(tr('Your review has been published.', 'আপনার পর্যালোচনা প্রকাশিত হয়েছে।'), 'success')
        return redirect(target, code=303)

    @app.template_global('reviewable_booking_ids')
    def reviewable_booking_ids(user_id):
        return {booking.id for booking in unreviewed_bookings(Booking, Room, user_id)}

    app.register_blueprint(reviews)
