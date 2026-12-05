import os
import re
import logging

import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, ROUND_HALF_UP
from time import time
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree
from uuid import UUID, uuid4

from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify, abort, send_from_directory, make_response
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from sqlalchemy import false, func, insert, literal, or_, select
from sqlalchemy.exc import IntegrityError
from flask_wtf.csrf import generate_csrf, validate_csrf
from wtforms.validators import ValidationError
from authlib.integrations.flask_client import OAuth
from PIL import Image
from dotenv import load_dotenv
import secrets

from account_recovery import (
    delivery_available, make_reset_token, read_reset_token, reset_token_matches, send_reset_email,
)
from extensions import db
from reviews import (
    RoomReview, dhaka_today, register_reviews, room_reviews_ready, room_review_summaries, unreviewed_bookings,
)
from room_discovery import (
    MAX_GUESTS, PROPERTY_TYPES, BookingGuestCount, RoomDetails, booking_guest_counts, details_for_room,
    normalise_guest_count, room_details_ready, room_discovery_values,
)
from travel_calendar import stay_calendar
from uddoktapay import checkout_url, gateway_request, payment_amount
from wallet import (
    MAX_TOPUP_MINOR, MIN_TOPUP_MINOR, WalletAccount, WalletEntry, WalletError, WalletTopUp,
    amount_to_minor, post_wallet_entry, refund_payment_to_wallet, wallet_balance, wallet_insert,
    wallet_money, wallet_schema_ready,
)
from travel_search import (
    AMENITY_OPTIONS, MAX_PAGE, PAGE_SIZE, SORT_OPTIONS, TRIP_OPTIONS, bounded_int,
    destination_suggestions as known_destination_suggestions, matching_places, nearby_origin,
    normalize_place, ranked_rooms, saved_room_ids, search_dates, search_filters,
)

# ===================== CONFIGURATION =====================
load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__,
            static_folder=os.path.join(BASE_DIR, 'static'),
            template_folder=os.path.join(BASE_DIR, 'templates'))

# ===================== PRODUCTION SECURITY =====================
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY') or secrets.token_hex(32)
app.config['DEBUG'] = os.getenv('FLASK_DEBUG', 'false').lower() == 'true'
app.config['SESSION_COOKIE_SECURE'] = True
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['PERMANENT_SESSION_LIFETIME'] = 604800
app.config['MAX_CONTENT_LENGTH'] = 15 * 1024 * 1024
app.config['PREFERRED_URL_SCHEME'] = 'https'

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=1)

app.config['UDDOKTAPAY_API_URL'] = os.getenv('UDDOKTAPAY_API_URL', 'https://travellerstop.paymently.io/api')
app.config['UDDOKTAPAY_API_KEY'] = os.getenv('UDDOKTAPAY_API_KEY')
app.config['UDDOKTAPAY_SITE_URL'] = os.getenv('UDDOKTAPAY_SITE_URL', 'https://travellerstop.com').rstrip('/')
app.config['PUBLIC_SITE_URL'] = os.getenv('PUBLIC_SITE_URL', 'https://travellerstop.com').rstrip('/')

# ===================== DATABASE =====================
db_url = os.getenv('DATABASE_URL')
if not db_url:
    raise RuntimeError("DATABASE_URL not set.")

if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)

app.config['SQLALCHEMY_DATABASE_URI'] = db_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {"pool_pre_ping": True}

db.init_app(app)
app.add_template_filter(wallet_money, 'wallet_money')

# ===================== GOOGLE OAUTH =====================
oauth = OAuth(app)
google = oauth.register(
    name='google',
    client_id=os.getenv('GOOGLE_CLIENT_ID'),
    client_secret=os.getenv('GOOGLE_CLIENT_SECRET'),
    server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
    client_kwargs={'scope': 'openid email profile'}
)

# ===================== MODELS =====================
class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(255))
    google_id = db.Column(db.String(100), unique=True)
    is_admin = db.Column(db.Boolean, default=False)
    role = db.Column(db.String(20), default='traveler')
    phone = db.Column(db.String(20))
    location = db.Column(db.String(200))
    profession = db.Column(db.String(100))
    qualification = db.Column(db.String(100))
    profile_pic = db.Column(db.String(255))
    nid = db.Column(db.String(50))
    nid_verified = db.Column(db.Boolean, default=False)
    blocked = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    rooms = db.relationship('Room', backref='owner', lazy=True, cascade="all, delete-orphan")
    bookings = db.relationship('Booking', backref='user', lazy=True)

class Room(db.Model):
    __tablename__ = 'rooms'
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    location = db.Column(db.String(200), nullable=False)
    price_per_night = db.Column(db.Float, nullable=False)
    image_url = db.Column(db.String(255))
    owner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    available_from = db.Column(db.String(50))
    available_to = db.Column(db.String(50))
    amenities = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    bookings = db.relationship('Booking', backref='room', lazy=True, cascade="all, delete-orphan")

class Booking(db.Model):
    __tablename__ = 'bookings'
    id = db.Column(db.Integer, primary_key=True)
    room_id = db.Column(db.Integer, db.ForeignKey('rooms.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    checkin = db.Column(db.String(50), nullable=False)
    checkout = db.Column(db.String(50), nullable=False)
    original_amount = db.Column(db.Float)
    total_amount = db.Column(db.Float)
    discount = db.Column(db.Float, default=0)
    coupon_used = db.Column(db.String(50))
    status = db.Column(db.String(20), default='pending_payment')
    payment_status = db.Column(db.String(20), default='unpaid')
    booked_at = db.Column(db.DateTime, default=datetime.utcnow)

class FirstBookingOffer(db.Model):
    __tablename__ = 'first_booking_offers'
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True)
    first_booking_id = db.Column(db.Integer, nullable=False)
    redeemed = db.Column(db.Boolean, nullable=False, default=False)


@app.cli.command('init-firsthere')
def init_firsthere():
    """Create the redemption table on an existing database."""
    FirstBookingOffer.__table__.create(db.engine, checkfirst=True)
    existing = select(FirstBookingOffer.user_id)
    earliest = (
        select(Booking.user_id, func.min(Booking.id), false())
        .where(~Booking.user_id.in_(existing))
        .group_by(Booking.user_id)
    )
    db.session.execute(insert(FirstBookingOffer).from_select(
        ['user_id', 'first_booking_id', 'redeemed'], earliest,
    ))
    db.session.commit()


class Payment(db.Model):
    __tablename__ = 'payments'
    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('bookings.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    name = db.Column(db.String(100))
    method = db.Column(db.String(50))
    amount = db.Column(db.Float)
    sender = db.Column(db.String(100))
    trxid = db.Column(db.String(100), unique=True)
    status = db.Column(db.String(20), default='PENDING')
    time = db.Column(db.DateTime, default=datetime.utcnow)

class Coupon(db.Model):
    __tablename__ = 'coupons'
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(50), unique=True, nullable=False)
    discount_percent = db.Column(db.Integer, nullable=False)
    max_uses = db.Column(db.Integer, default=100)
    used = db.Column(db.Integer, default=0)
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

# ===================== HELPERS =====================
def get_user_by_email(email):
    if not email: return None
    return User.query.filter(func.lower(User.email) == email.strip().lower()).first()

def get_user_by_id(user_id):
    if not user_id: return None
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None

def is_profile_complete(user):
    if not user: return False
    required = ['location', 'phone', 'profession', 'qualification', 'nid']
    return all(bool(getattr(user, field)) for field in required) and user.nid_verified

def is_strong_password(password):
    if len(password) < 8: return False
    return all(re.search(r, password) for r in [r"[a-z]", r"[A-Z]", r"[0-9]", r"[!@#$%^&*(),.?\":{}|<>]"])

def is_allowed_email(email):
    allowed = {'gmail.com', 'yahoo.com', 'outlook.com', 'hotmail.com', 'icloud.com', 'protonmail.com', 'me.com'}
    local, separator, domain = email.rpartition('@')
    return bool(separator and len(email) <= 120 and re.fullmatch(r'[^@\s]+', local) and domain.lower() in allowed)

def save_uploaded_file(file, folder_type):
    if not file or not file.filename:
        return None
    formats = {'PNG': 'png', 'JPEG': 'jpg', 'WEBP': 'webp', 'GIF': 'gif', 'BMP': 'bmp'}
    try:
        with Image.open(file.stream, formats=list(formats)) as image:
            if image.width * image.height > 24_000_000:
                raise ValueError('Image exceeds the pixel limit')
            extension = formats[image.format]
            image.verify()
        file.stream.seek(0)
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise ValueError('Invalid image upload') from error

    unique_name = f'{secrets.token_hex(16)}.{extension}'
    subfolder = 'profile_pics' if folder_type == 'profile' else 'rooms'
    folder = Path(BASE_DIR, 'static', 'uploads', subfolder)
    folder.mkdir(parents=True, exist_ok=True)
    file.save(folder / unique_name)
    return f'uploads/{subfolder}/{unique_name}'


def verify_form_csrf():
    try:
        validate_csrf(request.form.get('csrf_token') or request.headers.get('X-CSRFToken'))
    except ValidationError:
        abort(400)


def room_form_values():
    values = {field: request.form.get(field, '').strip() for field in ('title', 'location', 'description')}
    if not all(0 < len(values[field]) <= limit for field, limit in (
        ('title', 200), ('location', 200), ('description', 5000)
    )):
        raise ValueError('Invalid listing text')

    price = payment_amount(request.form.get('price'))
    if price is None or price > 1_000_000:
        raise ValueError('Invalid nightly rate')

    start = request.form.get('available_from', '')
    end = request.form.get('available_to', '')
    if start or end:
        if (start and datetime.fromisoformat(start).date().isoformat() != start
                or end and datetime.fromisoformat(end).date().isoformat() != end
                or start and end and start >= end):
            raise ValueError('Invalid availability dates')

    return {
        **values,
        'price_per_night': float(price),
        'available_from': start or None,
        'available_to': end or None,
        'amenities': [value.strip()[:100] for value in request.form.getlist('amenities')[:30] if value.strip()],
    }


# ===================== TEMPLATE & SECURITY =====================
@app.template_filter('datetimeformat')
def datetimeformat(value, fmt='%Y-%m-%d'):
    if not value: return ""
    if isinstance(value, str):
        try: value = datetime.fromisoformat(value)
        except: return value
    return value.strftime(fmt)

def site_language():
    return 'bn' if request.cookies.get('travel_language') == 'bn' else 'en'


def tr(english, bangla):
    return bangla if site_language() == 'bn' else english


def local_return_path(target):
    if target and target.startswith('/') and not target.startswith('//') and not re.search(r'[\\\x00-\x20\x7f]', target):
        return target
    return None


@app.post('/language')
def set_language():
    try:
        validate_csrf(request.form.get('csrf_token'))
    except ValidationError:
        abort(400)
    language = request.form.get('language')
    if language not in ('en', 'bn'):
        abort(400)

    target = local_return_path(request.form.get('next'))
    response = redirect(target or url_for('index'), code=303)
    response.set_cookie('travel_language', language, max_age=31536000,
                        secure=request.is_secure, httponly=True, samesite='Lax')
    return response


THEME_FILES = {
    'style.css',
    'script.js',
    'logo.png',
    'fonts/dm-sans.woff2',
    'images/google.svg',
    'images/brand-logo.png',
    'images/social/facebook.svg',
    'images/social/instagram.svg',
    'images/social/linkedin.svg',
    'images/social/reddit.svg',
    'images/social/trustpilot.svg',
    'images/bandarban.webp',
    'images/sylhet.webp',
    'images/coxs-bazar.webp',
    'images/rangamati.webp',
    'fonts/noto-sans-bengali.woff2',
    'vendor/bootstrap/bootstrap.min.css',
    'vendor/bootstrap/bootstrap.bundle.min.js',
    'vendor/fontawesome/css/fontawesome.min.css',
    'vendor/fontawesome/css/solid.min.css',
    'vendor/fontawesome/webfonts/fa-solid-900.woff2',
    'vendor/fontawesome/webfonts/fa-solid-900.ttf',
}


@app.get('/theme-assets/<path:filename>')
def theme_asset(filename):
    if filename not in THEME_FILES:
        abort(404)
    return send_from_directory(app.static_folder, filename)


@lru_cache(maxsize=len(THEME_FILES))
def theme_version(filename):
    return sha256((Path(app.static_folder) / filename).read_bytes()).hexdigest()[:12]


def theme_url(filename):
    return url_for('theme_asset', filename=filename, v=theme_version(filename))


@app.context_processor
def inject_global_data():
    user = get_user_by_id(session.get('user_id'))
    return {
        'current_user': user,
        'site_language': site_language(),
        'tr': tr,
        'theme_url': theme_url,
        'language_token': generate_csrf,
        'csrf_token': generate_csrf,
        'profile_complete': is_profile_complete(user),
        'get_room_image': lambda img: url_for('static', filename=img) if img and not img.startswith('http') else (img or theme_url('logo.png'))
    }

@app.after_request
def add_security_headers(response):
    headers = {
        'X-Content-Type-Options': 'nosniff',
        'X-Frame-Options': 'DENY',
        'X-XSS-Protection': '1; mode=block',
        'Strict-Transport-Security': 'max-age=31536000; includeSubDomains; preload',
        'Referrer-Policy': 'strict-origin-when-cross-origin'
    }
    for k, v in headers.items():
        response.headers.setdefault(k, v)
    return response

# ===================== GOOGLE AUTH =====================
@app.route('/login/google')
def google_login():
    session['login_destination'] = local_return_path(request.args.get('next'))
    return google.authorize_redirect(url_for('google_callback', _external=True))

@app.route('/login/google/callback')
def google_callback():
    destination = session.pop('login_destination', None)
    try:
        token = google.authorize_access_token()
        info = token.get('userinfo') or google.get('https://openidconnect.googleapis.com/v1/userinfo').json()
        
        email = info.get('email')
        if not email:
            flash(tr('Could not retrieve email from Google.', 'Google থেকে ইমেইল ঠিকানা পাওয়া যায়নি।'), "danger")
            return redirect(url_for('login'))

        user = User.query.filter_by(google_id=info.get('sub')).first()

        if not user:
            user = get_user_by_email(email)
            if user:
                user.google_id = info.get('sub')
            else:
                user = User(
                    username=info.get('name', email.split('@')[0]),
                    email=email,
                    google_id=info.get('sub'),
                    role='traveler'
                )
                db.session.add(user)
            db.session.commit()

        if user.blocked:
            flash(tr('Your account has been blocked.', 'আপনার অ্যাকাউন্ট বন্ধ করা হয়েছে।'), 'danger')
            return redirect(url_for('login'))

        session.clear()
        session['user_id'] = user.id
        session['username'] = user.username
        session['is_admin'] = user.is_admin

        flash(tr('Successfully logged in with Google!', 'Google দিয়ে সাইন ইন হয়েছে।'), 'success')
        return redirect(destination or url_for('admin' if user.is_admin else 'profile'))

    except Exception as e:
        logger.error(f"Google Callback Error: {e}")
        flash(tr('Google login failed. Please try again.', 'Google দিয়ে সাইন ইন করা যায়নি। আবার চেষ্টা করুন।'), "danger")
        return redirect(url_for('login'))

# ===================== AUTH ROUTES =====================
@app.route('/signup', methods=['GET', 'POST'])
def signup():
    destination = local_return_path(request.values.get('next'))
    if request.method == 'POST':
        verify_form_csrf()
        email = request.form.get('email', '').strip().lower()
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')

        if not 1 <= len(username) <= 100:
            flash(tr('Enter a name up to 100 characters.', 'সর্বোচ্চ ১০০ অক্ষরের নাম দিন।'), 'warning')
            return redirect(url_for('signup', next=destination))
        if not is_allowed_email(email):
            flash(tr('Please use a valid email address.', 'একটি সঠিক ইমেইল ঠিকানা দিন।'), 'danger')
            return redirect(url_for('signup', next=destination))
        if get_user_by_email(email):
            flash(tr('Email already registered!', 'এই ইমেইল ঠিকানায় ইতিমধ্যে অ্যাকাউন্ট আছে।'), 'danger')
            return redirect(url_for('signup', next=destination))
        if len(password) > 128 or not is_strong_password(password):
            flash(tr('Password too weak!', 'আরও শক্তিশালী পাসওয়ার্ড ব্যবহার করুন।'), 'danger')
            return redirect(url_for('signup', next=destination))

        try:
            u = User(username=username, email=email, password=generate_password_hash(password))
            db.session.add(u)
            db.session.commit()
            flash(tr('Account created! Please login.', 'অ্যাকাউন্ট তৈরি হয়েছে। সাইন ইন করুন।'), 'success')
            return redirect(url_for('login', next=destination))
        except Exception:
            db.session.rollback()
            logger.exception('Signup failed')
            flash(tr('Could not create your account.', 'অ্যাকাউন্ট তৈরি করা যায়নি।'), 'danger')
    return render_template('signup.html', destination=destination)

@app.route('/login', methods=['GET', 'POST'])
def login():
    destination = local_return_path(request.values.get('next'))
    if request.method == 'POST':
        verify_form_csrf()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        u = get_user_by_email(email)
        if u and u.password and len(password) <= 128 and check_password_hash(u.password, password):
            if u.blocked:
                flash(tr('Account blocked.', 'অ্যাকাউন্ট বন্ধ করা হয়েছে।'), 'danger')
                return redirect(url_for('login', next=destination))
            session.clear()
            session['user_id'] = u.id
            session['username'] = u.username
            session['is_admin'] = u.is_admin
            return redirect(destination or url_for('admin' if u.is_admin else 'profile'))
        flash(tr('Invalid email or password.', 'ইমেইল বা পাসওয়ার্ড সঠিক নয়।'), 'danger')
    return render_template('login.html', destination=destination)

@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    configured = delivery_available()
    if request.method == 'POST':
        try:
            validate_csrf(request.form.get('csrf_token'))
        except ValidationError:
            abort(400)

        if configured and time() - session.get('last_reset_request', 0) >= 60:
            session['last_reset_request'] = time()
            email = request.form.get('email', '').strip().lower()[:120]
            user = User.query.filter(func.lower(User.email) == email).first()
            if user and not user.blocked and user.password:
                token = make_reset_token(app.secret_key, user.id, user.password)
                link = app.config['UDDOKTAPAY_SITE_URL'] + url_for('reset_password', token=token)
                try:
                    send_reset_email(
                        user.email, link,
                        tr('Reset your Traveller Stop password', 'ট্রাভেলার স্টপের পাসওয়ার্ড বদলান'),
                        tr('This link expires in 30 minutes. Ignore this message if you did not ask for a reset.',
                           'লিংকটি ৩০ মিনিটের মধ্যে মেয়াদ শেষ হবে। আপনি অনুরোধ না করলে বার্তাটি উপেক্ষা করুন।'),
                    )
                except (OSError, ValueError, KeyError):
                    logger.warning('Password reset email could not be delivered')

        flash(tr('If the address is eligible, you will receive a password reset link.',
                 'ইমেইলটি যোগ্য হলে পাসওয়ার্ড বদলানোর লিংক পাবেন।'), 'info')
        return redirect(url_for('forgot_password'), code=303)
    return render_template('password_recovery.html', configured=configured)


@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    claims = read_reset_token(app.secret_key, token)
    user = db.session.get(User, claims[0], with_for_update=request.method == 'POST') if claims else None
    valid = bool(
        user and not user.blocked and user.password
        and reset_token_matches(app.secret_key, claims[1], user.password)
    )
    if request.method == 'POST' and valid:
        try:
            validate_csrf(request.form.get('csrf_token'))
        except ValidationError:
            abort(400)

        password = request.form.get('password', '')
        if len(password) > 128 or not is_strong_password(password) or password != request.form.get('confirm_password'):
            flash(tr('Use a strong password and make sure both entries match.',
                     'শক্তিশালী পাসওয়ার্ড দিন এবং দুবার একই পাসওয়ার্ড লিখুন।'), 'warning')
        else:
            user.password = generate_password_hash(password)
            db.session.commit()
            session.clear()
            flash(tr('Password updated. Sign in with your new password.',
                     'পাসওয়ার্ড বদলানো হয়েছে। নতুন পাসওয়ার্ড দিয়ে সাইন ইন করুন।'), 'success')
            return redirect(url_for('login'), code=303)
    response = make_response(render_template('password_recovery.html', reset=True, valid=valid, token=token))
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


@app.route('/logout')
def logout():
    session.clear()
    flash(tr('Logged out successfully.', 'সাইন আউট হয়েছে।'), 'info')
    return redirect(url_for('index'))

# ===================== MAIN ROUTES =====================
@app.get('/robots.txt')
def robots():
    sitemap_url = app.config['PUBLIC_SITE_URL'] + url_for('sitemap')
    return f'User-agent: *\nSitemap: {sitemap_url}\n', 200, {'Content-Type': 'text/plain; charset=utf-8'}


@app.get('/sitemap.xml')
def sitemap():
    origin = app.config['PUBLIC_SITE_URL']
    root = ElementTree.Element('urlset', xmlns='http://www.sitemaps.org/schemas/sitemap/0.9')
    pages = ['index', 'rooms_page', 'about', 'services', 'contact', 'help_center', 'safety_tips']
    paths = [url_for(endpoint) for endpoint in pages]
    paths.extend(url_for('room_detail', room_id=room_id) for room_id in db.session.scalars(select(Room.id).order_by(Room.id)))
    for path in paths:
        entry = ElementTree.SubElement(root, 'url')
        ElementTree.SubElement(entry, 'loc').text = origin + path
    document = ElementTree.tostring(root, encoding='utf-8', xml_declaration=True)
    return document, 200, {'Content-Type': 'application/xml; charset=utf-8'}


def room_summary_context(rooms):
    ids = [room.id for room in rooms]
    details = db.session.scalars(select(RoomDetails).where(RoomDetails.room_id.in_(ids))) if ids and room_details_ready() else []
    return {
        'room_details': {detail.room_id: detail for detail in details},
        'ratings': room_review_summaries(ids),
        'property_types': PROPERTY_TYPES,
    }


@app.route('/')
def index():
    featured = Room.query.order_by(Room.created_at.desc(), Room.id.desc()).limit(8).all()
    return render_template('index.html', featured_rooms=featured, **room_summary_context(featured))

def available_rooms(query, checkin, checkout):
    return query.filter(
        or_(Room.available_from.is_(None), Room.available_from == '', Room.available_from <= checkin),
        or_(Room.available_to.is_(None), Room.available_to == '', Room.available_to >= checkout),
        ~Room.bookings.any(
            Booking.status.in_(('confirmed', 'cancel_requested'))
            & (Booking.checkin < checkout) & (Booking.checkout > checkin)
        ),
    )


@app.get('/api/destinations')
def destination_suggestions():
    term = request.args.get('q', '').strip()[:100]
    if len(normalize_place(term)) < 2:
        return jsonify(suggestions=[])

    suggestions = known_destination_suggestions(term, site_language())
    seen = {normalize_place(item['value']) for item in suggestions}
    if len(suggestions) < 8:
        matches = (
            db.session.query(Room.title, Room.location)
            .filter(or_(
                Room.title.icontains(term, autoescape=True),
                Room.location.icontains(term, autoescape=True),
            ))
            .order_by(Room.created_at.desc(), Room.id.desc())
            .limit(24)
        )
        for title, location in matches:
            for kind, label in (('destination', location), ('stay', title)):
                normalized = normalize_place(label)
                if normalized not in seen and normalize_place(term) in normalized:
                    suggestions.append({'label': label, 'value': label, 'kind': kind})
                    seen.add(normalized)
                    if len(suggestions) == 8:
                        return jsonify(suggestions=suggestions)
    return jsonify(suggestions=suggestions)


@app.get('/rooms')
def rooms_page():
    location = request.args.get('location', '').strip()[:100]
    checkin = request.args.get('checkin', '')[:10]
    checkout = request.args.get('checkout', '')[:10]
    dates = search_dates(request.args.get('checkin'), request.args.get('checkout'))
    if dates and dates[0] < dhaka_today().isoformat():
        dates = None

    nearby = request.args.get('nearby') == '1'
    origin = nearby_origin(request.args.get('lat'), request.args.get('lng')) if nearby else None
    saved = request.args.get('saved') == '1'
    saved_ids = saved_room_ids(request.args) if saved else ()
    page = bounded_int(request.args.get('page'), 1, 1, MAX_PAGE)
    filters = search_filters(request.args, PROPERTY_TYPES, MAX_GUESTS)
    params = {
        name: value for name, value in filters.items()
        if value != '' and value != () and (name != 'radius' or nearby or value != 100)
    }
    params.update({name: value for name, value in (
        ('location', location), ('checkin', checkin), ('checkout', checkout),
    ) if value})
    if nearby:
        params['nearby'] = 1
    if origin:
        params['lat'], params['lng'] = origin
    if saved:
        params.update(saved=1, saved_id=saved_ids)

    # A directly entered URL may contain more precision than the browser
    # form sends. Keep only the coarse coordinates in the rendered URL.
    requested_coordinates = request.args.getlist('lat'), request.args.getlist('lng')
    rounded_coordinates = tuple([f'{value:.1f}'] for value in origin) if origin else ([], [])
    if requested_coordinates != rounded_coordinates:
        response = redirect(url_for('rooms_page', page=page, **params))
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    aliases, fuzzy_aliases = matching_places(location)
    query = Room.query
    if dates:
        query = available_rooms(query, *dates)
    if saved:
        query = query.filter(Room.id.in_(saved_ids))
    if filters['min_price'] != '':
        query = query.filter(Room.price_per_night >= float(filters['min_price']))
    if filters['max_price'] != '':
        query = query.filter(Room.price_per_night <= float(filters['max_price']))

    details_ready = room_details_ready()
    if details_ready:
        query = query.outerjoin(RoomDetails, RoomDetails.room_id == Room.id)
        property_type = RoomDetails.property_type
        capacity = func.coalesce(RoomDetails.max_guests, 1)
        latitude, longitude = RoomDetails.latitude, RoomDetails.longitude
        if filters['guests'] > 1:
            query = query.filter(capacity >= filters['guests'])
        if filters['property_type']:
            query = query.filter(property_type == filters['property_type'])
    else:
        property_type, capacity = literal(None), literal(1)
        latitude = longitude = literal(None)
        if filters['guests'] > 1 or filters['property_type']:
            query = query.filter(false())

    if room_reviews_ready():
        summaries = (
            db.session.query(
                RoomReview.room_id,
                func.avg(RoomReview.rating).label('average'),
                func.count(RoomReview.id).label('total'),
            )
            .group_by(RoomReview.room_id)
            .subquery()
        )
        query = query.outerjoin(summaries, summaries.c.room_id == Room.id)
        rating = func.coalesce(summaries.c.average, 0)
        rating_count = func.coalesce(summaries.c.total, 0)
    else:
        rating = rating_count = literal(0)

    if aliases or origin or filters['amenities'] or filters['trip']:
        rows = query.with_entities(
            Room.id, Room.title, Room.location, Room.price_per_night, Room.created_at, Room.amenities,
            property_type.label('property_type'), capacity.label('capacity'),
            latitude.label('latitude'), longitude.label('longitude'),
            rating.label('rating'), rating_count.label('rating_count'),
        ).yield_per(200)
        matches, total_results = ranked_rooms(rows, aliases, fuzzy_aliases, origin, filters, page)
    else:
        order = {
            'recommended': (rating.desc(), rating_count.desc()),
            'price_asc': (Room.price_per_night.asc(),),
            'price_desc': (Room.price_per_night.desc(),),
            'rating': (rating.desc(), rating_count.desc()),
        }.get(filters['sort'], ())
        total_results = query.with_entities(Room.id).count()
        rows = (
            query.with_entities(Room.id, rating, rating_count)
            .order_by(*order, Room.created_at.desc().nulls_last(), Room.id.desc())
            .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
        )
        matches = [(room_id, None, False, average, count) for room_id, average, count in rows]

    ids = [match[0] for match in matches]
    room_by_id = {room.id: room for room in Room.query.filter(Room.id.in_(ids))} if ids else {}
    room_details = {
        detail.room_id: detail for detail in RoomDetails.query.filter(RoomDetails.room_id.in_(ids))
    } if ids and details_ready else {}
    rooms = [room_by_id[room_id] for room_id in ids if room_id in room_by_id]
    distances = {room_id: distance for room_id, distance, _, _, _ in matches if distance is not None}
    distance_approximate = {room_id for room_id, _, approximate, _, _ in matches if approximate}
    ratings = {
        room_id: {'average': float(average), 'count': count}
        for room_id, _, _, average, count in matches if count
    }

    response = make_response(render_template(
        'rooms.html', rooms=rooms, location=location, checkin=checkin, checkout=checkout,
        invalid_dates=bool(checkin or checkout) and not dates, nearby=nearby,
        origin=origin, distances=distances, distance_approximate=distance_approximate, saved=saved,
        filters=filters, property_types=PROPERTY_TYPES, amenity_options=AMENITY_OPTIONS,
        sort_options=SORT_OPTIONS, trip_options=TRIP_OPTIONS, max_guests=MAX_GUESTS,
        room_details=room_details, ratings=ratings, total_results=total_results, page=page,
        previous_url=url_for('rooms_page', page=page - 1, **params) if page > 1 else None,
        next_url=url_for('rooms_page', page=page + 1, **params)
        if page < MAX_PAGE and page * PAGE_SIZE < total_results else None,
    ))
    if nearby or saved:
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
    return response


@app.get('/rooms/compare')
def compare_stays():
    ids = list(dict.fromkeys(
        int(value) for value in request.args.getlist('room')[:3]
        if re.fullmatch(r'[1-9][0-9]{0,8}', value)
    ))
    rooms_by_id = {
        room.id: room for room in Room.query.filter(Room.id.in_(ids)).all()
    } if ids else {}
    rooms = [rooms_by_id[room_id] for room_id in ids if room_id in rooms_by_id]
    dates = search_dates(request.args.get('checkin'), request.args.get('checkout'))
    guests = request.args.get('guests', 1, type=int)
    guests = guests if 1 <= guests <= MAX_GUESTS else 1
    nights = 0
    available = set()
    if dates and rooms:
        start, end = (datetime.fromisoformat(day).date() for day in dates)
        nights = (end - start).days
        if start >= datetime.now(ZoneInfo('Asia/Dhaka')).date():
            available = {room.id for room in available_rooms(Room.query.filter(Room.id.in_(ids)), *dates)}

    return render_template(
        'compare_stays.html', rooms=rooms, dates=dates, guests=guests, nights=nights, available=available,
        **room_summary_context(rooms),
    )


@app.route('/room/<int:room_id>')
def room_detail(room_id):
    room = db.session.get(Room, room_id)
    if not room:
        return redirect(url_for('rooms_page'))

    details = details_for_room(room_id)
    capacity = details.max_guests if details else 1
    property_type = next((
        tr(english, bangla) for slug, english, bangla in PROPERTY_TYPES
        if details and details.property_type == slug
    ), None)
    try:
        guests = normalise_guest_count(request.args.get('guests'))
    except ValueError:
        guests = 1
    guests = guests if guests <= capacity else 1

    today = dhaka_today().isoformat()
    dates = search_dates(request.args.get('checkin'), request.args.get('checkout'))
    dates = dates if dates and dates[0] >= today else None
    nights = (datetime.fromisoformat(dates[1]) - datetime.fromisoformat(dates[0])).days if dates else 0
    estimate = payment_amount(room.price_per_night * nights) if nights else None
    available_for_dates = not dates or available_rooms(Room.query.filter_by(id=room_id), *dates).first() is not None

    summary = room_review_summaries([room_id]).get(room_id)
    review_total = summary['count'] if summary else 0
    reviews_per_page = 8
    review_pages = (review_total + reviews_per_page - 1) // reviews_per_page
    review_page = max(1, min(request.args.get('review_page', 1, type=int), review_pages))
    reviews = db.session.scalars(
        select(RoomReview).where(RoomReview.room_id == room_id)
        .order_by(RoomReview.created_at.desc(), RoomReview.id.desc())
        .offset((review_page - 1) * reviews_per_page).limit(reviews_per_page),
    ).all() if review_total else []
    user = get_user_by_id(session.get('user_id'))
    eligible_bookings = unreviewed_bookings(Booking, Room, user.id, room_id) if user and not user.blocked else []
    preferred_booking = request.args.get('review_booking_id', type=int)
    review_booking = next((booking for booking in eligible_bookings if booking.id == preferred_booking), None)

    return render_template(
        'room_detail.html', room=room, property_type=property_type, capacity=capacity,
        today=today, dates=dates, guests=guests, nights=nights, estimate=estimate,
        available_for_dates=available_for_dates, review_summary=summary, reviews=reviews,
        review_booking=review_booking or (eligible_bookings[0] if eligible_bookings else None),
        review_page=review_page, review_pages=review_pages,
    )


@app.route('/post-room', methods=['GET', 'POST'])
def post_room():
    user = get_user_by_id(session.get('user_id'))
    if not user or user.blocked:
        return redirect(url_for('login'))
    if not is_profile_complete(user):
        flash(tr('Please complete your profile first.', 'আগে আপনার প্রোফাইল পূরণ করুন।'), 'warning')
        return redirect(url_for('profile'))

    discovery_ready = room_details_ready()
    if request.method == 'POST':
        verify_form_csrf()
        try:
            values = room_form_values()
            metadata = room_discovery_values(request.form) if discovery_ready else None
            img = save_uploaded_file(request.files.get('room_image'), 'room')
            room = Room(owner_id=user.id, image_url=img, **values)
            db.session.add(room)
            if metadata is not None:
                db.session.flush()
                db.session.add(RoomDetails(room_id=room.id, **metadata))
            db.session.commit()
            flash(tr('Room posted successfully!', 'কক্ষ যোগ করা হয়েছে।'), 'success')
            return redirect(url_for('profile'), code=303)
        except ValueError:
            db.session.rollback()
            flash(tr('Check your listing details, dates and image.', 'আবাসনের তথ্য, তারিখ ও ছবি যাচাই করুন।'), 'warning')
        except Exception:
            db.session.rollback()
            logger.exception('Room could not be posted')
            flash(tr('Could not save the listing.', 'আবাসনটি সংরক্ষণ করা যায়নি।'), 'danger')
    return render_template(
        'post_room.html', discovery_ready=discovery_ready, room_metadata=None,
        property_types=PROPERTY_TYPES, max_guests_limit=MAX_GUESTS,
    )


@app.route('/edit-room/<int:room_id>', methods=['GET', 'POST'])
def edit_room(room_id):
    user = get_user_by_id(session.get('user_id'))
    if not user or user.blocked:
        return redirect(url_for('login'))
    room = db.session.get(Room, room_id, with_for_update=request.method == 'POST')
    if not room or room.owner_id != user.id:
        abort(404)
    discovery_ready = room_details_ready()
    room_metadata = db.session.get(RoomDetails, room.id) if discovery_ready else None
    if request.method == 'POST':
        verify_form_csrf()
        try:
            values = room_form_values()
            metadata = (
                room_discovery_values(request.form)
                if discovery_ready and 'property_type' in request.form else None
            )
            img = save_uploaded_file(request.files.get('room_image'), 'room')
            for field, value in values.items():
                setattr(room, field, value)
            if img:
                room.image_url = img
            if metadata is not None:
                if room_metadata is None:
                    db.session.add(RoomDetails(room_id=room.id, **metadata))
                else:
                    for field, value in metadata.items():
                        setattr(room_metadata, field, value)
            db.session.commit()
            flash(tr('Room updated successfully!', 'কক্ষের তথ্য হালনাগাদ হয়েছে।'), 'success')
            return redirect(url_for('profile'), code=303)
        except ValueError:
            db.session.rollback()
            flash(tr('Check your listing details, dates and image.', 'আবাসনের তথ্য, তারিখ ও ছবি যাচাই করুন।'), 'warning')
        except Exception:
            db.session.rollback()
            logger.exception('Room could not be edited')
            flash(tr('Could not update the listing.', 'আবাসনের তথ্য হালনাগাদ করা যায়নি।'), 'danger')
    return render_template(
        'edit_room.html', room=room, discovery_ready=discovery_ready, room_metadata=room_metadata,
        property_types=PROPERTY_TYPES, max_guests_limit=MAX_GUESTS,
    )


@app.post('/delete-room/<int:room_id>')
def delete_room(room_id):
    user = get_user_by_id(session.get('user_id'))
    if not user or user.blocked:
        return redirect(url_for('login'))
    verify_form_csrf()
    room = db.session.get(Room, room_id, with_for_update=True)
    if not room or room.owner_id != user.id:
        abort(404)
    if Booking.query.filter_by(room_id=room_id).first():
        flash(tr('A listing with booking history cannot be deleted.', 'বুকিংয়ের ইতিহাস থাকলে আবাসন মুছে ফেলা যায় না।'), 'warning')
        return redirect(url_for('profile'), code=303)
    try:
        room_metadata = details_for_room(room_id)
        if room_metadata is not None:
            db.session.delete(room_metadata)
            db.session.flush()
        db.session.delete(room)
        db.session.commit()
        flash(tr('Room deleted!', 'কক্ষ মুছে ফেলা হয়েছে।'), 'success')
    except Exception:
        db.session.rollback()
        logger.exception('Room could not be deleted')
        flash(tr('Could not delete the listing.', 'আবাসনটি মুছে ফেলা যায়নি।'), 'danger')
    return redirect(url_for('profile'), code=303)


FIRST_BOOKING_CODE = 'FIRSTHERE'


def first_booking_offer(user_id):
    offer = db.session.get(FirstBookingOffer, user_id)
    if offer is None:
        first = Booking.query.filter_by(user_id=user_id).order_by(Booking.id).first()
        offer = FirstBookingOffer(
            user_id=user_id, first_booking_id=first.id, redeemed=first.coupon_used == FIRST_BOOKING_CODE,
        )
        db.session.add(offer)
    return offer


def apply_booking_promo(booking, code, offer=None):
    original = payment_amount(booking.original_amount)
    if not original or booking.coupon_used:
        return False

    if code == FIRST_BOOKING_CODE:
        if offer is None or offer.first_booking_id != booking.id or offer.redeemed:
            return False
        discount = min(Decimal('200'), original * Decimal('.15'))
    else:
        coupon = Coupon.query.filter_by(code=code, active=True).with_for_update().first()
        if not coupon or coupon.used >= coupon.max_uses:
            return False
        discount = original * Decimal(coupon.discount_percent) / 100

    discount = discount.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    if not 0 < discount < original:
        return False

    if code == FIRST_BOOKING_CODE:
        offer.redeemed = True
    else:
        coupon.used += 1
    booking.discount = float(discount)
    booking.total_amount = float(original - discount)
    booking.coupon_used = code
    return True


@app.route('/book/<int:room_id>', methods=['POST'])
def book_room(room_id):
    dates = search_dates(request.form.get('checkin'), request.form.get('checkout'))
    try:
        guests = normalise_guest_count(request.form.get('guests'))
    except ValueError:
        guests = None
    if 'user_id' not in session:
        destination = url_for(
            'room_detail', room_id=room_id, guests=guests,
            checkin=dates[0] if dates else None, checkout=dates[1] if dates else None,
        )
        return redirect(url_for('login', next=destination))

    verify_form_csrf()
    user = get_user_by_id(session['user_id'])
    if not user or user.blocked or not is_profile_complete(user):
        flash(tr('Please complete your profile first.', 'আগে আপনার প্রোফাইল পূরণ করুন।'), 'warning')
        return redirect(url_for('profile'))

    if guests is None:
        flash(tr('Choose a valid number of guests.', 'অতিথির সঠিক সংখ্যা বেছে নিন।'), 'warning')
        return redirect(url_for('room_detail', room_id=room_id))

    if not dates or dates[0] < datetime.now(ZoneInfo('Asia/Dhaka')).date().isoformat():
        flash(tr('Choose future stay dates with check-out after check-in.', 'আজ থেকে পরবর্তী তারিখ বেছে নিন এবং চেক-ইনের পর চেক-আউট দিন।'), 'warning')
        return redirect(url_for('room_detail', room_id=room_id))

    ci, co = dates
    nights = (datetime.fromisoformat(co) - datetime.fromisoformat(ci)).days
    room = available_rooms(Room.query.filter_by(id=room_id), ci, co).with_for_update().first()
    if not room:
        flash(tr('This stay is unavailable for those dates.', 'এই তারিখগুলোতে এই আবাসনটি খালি নেই।'), 'warning')
        return redirect(url_for('room_detail', room_id=room_id))

    if room.owner_id == user.id:
        flash(tr('You cannot reserve your own listing.', 'আপনার নিজের আবাসন বুক করতে পারবেন না।'), 'warning')
        return redirect(url_for('room_detail', room_id=room_id))

    discovery_ready = room_details_ready()
    metadata = db.session.get(RoomDetails, room.id) if discovery_ready else None
    capacity = metadata.max_guests if metadata else 1
    if guests > capacity:
        flash(tr('This listing cannot accommodate the selected number of guests.',
                 'এই আবাসনে বেছে নেওয়া সংখ্যক অতিথি থাকতে পারবেন না।'), 'warning')
        return redirect(url_for('room_detail', room_id=room_id, checkin=ci, checkout=co, guests=capacity))

    total = payment_amount(room.price_per_night * nights)
    if total is None:
        flash(tr('This listing has an invalid rate. Contact support.', 'এই আবাসনের মূল্য সঠিক নয়। সহায়তা নিন।'), 'warning')
        return redirect(url_for('room_detail', room_id=room_id))
    coupon_code = request.form.get('coupon_code', '').strip().upper()[:50]
    try:
        booking = Booking(
            room_id=room_id, user_id=user.id, checkin=ci, checkout=co,
            original_amount=float(total), total_amount=float(total),
        )
        db.session.get(User, user.id, with_for_update=True)
        db.session.add(booking)
        db.session.flush()
        if discovery_ready:
            db.session.add(BookingGuestCount(booking_id=booking.id, guest_count=guests))
        offer = first_booking_offer(user.id)
        if coupon_code and not apply_booking_promo(booking, coupon_code, offer):
            flash(tr('This promo code is unavailable for your booking.',
                     'এই বুকিংয়ে প্রোমো কোডটি ব্যবহার করা যাচ্ছে না।'), 'warning')
        db.session.commit()
        flash(tr('Booking created successfully!', 'বুকিং তৈরি হয়েছে।'), 'success')
        return redirect(url_for('payment_page', booking_id=booking.id))
    except Exception:
        db.session.rollback()
        logger.exception('Booking failed')
        flash(tr('Could not create your booking.', 'বুকিং তৈরি করা যায়নি।'), 'danger')
        return redirect(url_for('room_detail', room_id=room_id))

def payment_under_review(booking_id):
    return Payment.query.filter_by(
        booking_id=booking_id, method='uddoktapay', status='REVIEW_REQUIRED',
    ).first() is not None


@app.route('/payment/<int:booking_id>')
def payment_page(booking_id):
    b = db.session.get(Booking, booking_id)
    if not b or b.user_id != session.get('user_id') or b.user.blocked:
        return redirect(url_for('profile'))
    under_review = payment_under_review(booking_id)
    payment_expired = not booking_has_current_dates(b)
    capacity_changed = not booking_matches_capacity(b)
    wallet_enabled = wallet_schema_ready()
    balance = wallet_balance(b.user_id) if wallet_enabled else 0
    amount = wallet_booking_amount(b)
    wallet_can_pay = (
        wallet_enabled and not (payment_expired or capacity_changed) and 0 < amount <= balance and b.status == 'pending_payment'
        and b.payment_status == 'unpaid' and not under_review
    )
    return render_template(
        'payment.html', booking=b, payment_token=generate_csrf(),
        uddoktapay_enabled=bool(app.config['UDDOKTAPAY_API_KEY']),
        under_review=under_review, wallet_enabled=wallet_enabled,
        wallet_balance_minor=balance, wallet_can_pay=wallet_can_pay,
        payment_expired=payment_expired, capacity_changed=capacity_changed,
        guest_count=booking_guest_counts([b]).get(b.id, 1),
    )

@app.post('/payment/<int:booking_id>/promo')
def payment_promo(booking_id):
    try:
        validate_csrf(request.form.get('csrf_token'))
    except ValidationError:
        abort(400)

    booking = lock_booking(booking_id)
    if not booking or booking.user_id != session.get('user_id') or booking.user.blocked:
        abort(404)
    code = request.form.get('coupon_code', '').strip().upper()[:50]
    try:
        eligible = (
            booking.status == 'pending_payment' and booking.payment_status == 'unpaid'
            and booking_has_current_dates(booking) and booking_matches_capacity(booking)
            and not payment_under_review(booking.id)
        )
        offer = None
        if eligible and code == FIRST_BOOKING_CODE:
            db.session.get(User, booking.user_id, with_for_update=True)
            offer = first_booking_offer(booking.user_id)
        if eligible and apply_booking_promo(booking, code, offer):
            db.session.commit()
            flash(tr('Promo code applied.', 'প্রোমো কোড প্রয়োগ হয়েছে।'), 'success')
        else:
            flash(tr('This promo code is unavailable for your booking.',
                     'এই বুকিংয়ে প্রোমো কোডটি ব্যবহার করা যাচ্ছে না।'), 'warning')
    except IntegrityError:
        db.session.rollback()
        flash(tr('This promo code is unavailable for your booking.',
                 'এই বুকিংয়ে প্রোমো কোডটি ব্যবহার করা যাচ্ছে না।'), 'warning')
    return redirect(url_for('payment_page', booking_id=booking_id), code=303)


def lock_booking(booking_id):
    if db.session.get_bind().dialect.name == 'sqlite':
        db.session.execute(db.update(Booking).where(Booking.id == booking_id).values(id=Booking.id))
    return db.session.get(Booking, booking_id, with_for_update=True, populate_existing=True)


def booking_has_current_dates(booking):
    dates = search_dates(booking.checkin, booking.checkout)
    return bool(dates and dates[0] >= datetime.now(ZoneInfo('Asia/Dhaka')).date().isoformat())


def booking_matches_capacity(booking):
    if not room_details_ready():
        return True
    count = db.session.get(BookingGuestCount, booking.id)
    details = db.session.get(RoomDetails, booking.room_id)
    return (count.guest_count if count else 1) <= (details.max_guests if details else 1)


def uddoktapay_request(endpoint, payload):
    return gateway_request(
        app.config['UDDOKTAPAY_API_URL'], app.config['UDDOKTAPAY_API_KEY'], endpoint, payload
    )


@app.post('/payment/<int:booking_id>/uddoktapay')
def uddoktapay_checkout(booking_id):
    verify_form_csrf()
    booking = lock_booking(booking_id)
    if not booking or booking.user_id != session.get('user_id') or booking.user.blocked:
        abort(404)

    amount = payment_amount(booking.total_amount)
    if not app.config['UDDOKTAPAY_API_KEY'] or amount is None or (
        booking.payment_status == 'paid' or booking.status != 'pending_payment' or not booking_has_current_dates(booking)
    ):
        flash(tr('Online checkout is unavailable for this booking.', 'এই বুকিংয়ের জন্য অনলাইন পেমেন্ট পাওয়া যাচ্ছে না।'), 'warning')
        return redirect(url_for('payment_page', booking_id=booking_id), code=303)

    if payment_under_review(booking_id):
        return redirect(url_for('payment_page', booking_id=booking_id), code=303)
    eligible_room = available_rooms(
        Room.query.filter_by(id=booking.room_id), booking.checkin, booking.checkout
    ).first()
    if not eligible_room or not booking_matches_capacity(booking):
        flash(tr('This stay is no longer available for that party and dates.', 'এই তারিখগুলোতে আবাসনটি আর খালি নেই।'), 'warning')
        return redirect(url_for('payment_page', booking_id=booking_id), code=303)

    site = app.config['UDDOKTAPAY_SITE_URL']
    payload = {
        'full_name': booking.user.username,
        'email': booking.user.email,
        'amount': format(amount, '.2f'),
        'metadata': {'travellerstop_booking_id': str(booking.id)},
        'redirect_url': site + url_for('uddoktapay_return'),
        'cancel_url': site + url_for('payment_page', booking_id=booking.id),
        'webhook_url': site + url_for('uddoktapay_webhook'),
        'return_type': 'GET',
    }
    # Keep the amount stable once a hosted invoice can exist.
    booking.payment_status = 'checkout_started'
    db.session.commit()
    try:
        gateway = uddoktapay_request('checkout-v2', payload)
        return redirect(checkout_url(gateway, app.config['UDDOKTAPAY_API_URL']), code=303)
    except (requests.RequestException, ValueError):
        logger.warning('UddoktaPay checkout could not be started for booking %s', booking_id)
        flash(tr('Could not open UddoktaPay. Please try again in a moment.', 'উদ্যোক্তাপে খোলা যায়নি। একটু পরে আবার চেষ্টা করুন।'), 'warning')
        return redirect(url_for('payment_page', booking_id=booking_id), code=303)


def verify_uddoktapay_invoice(invoice_id):
    if not isinstance(invoice_id, str) or not invoice_id.strip() or len(invoice_id) > 80:
        abort(400)
    if not app.config['UDDOKTAPAY_API_KEY']:
        abort(503)
    try:
        payment = uddoktapay_request('verify-payment', {'invoice_id': invoice_id})
    except (requests.RequestException, ValueError):
        abort(502)

    if payment.get('status') != 'COMPLETED':
        abort(409)
    metadata = payment.get('metadata')
    if not isinstance(metadata, dict):
        abort(422)
    try:
        booking_id = int(metadata['travellerstop_booking_id'])
    except (KeyError, TypeError, ValueError, OverflowError):
        abort(422)
    if not 1 <= booking_id <= 2_147_483_647:
        abort(422)
    try:
        paid_minor = amount_to_minor(payment.get('amount'))
    except WalletError:
        abort(422)
    if paid_minor <= 0:
        abort(422)
    paid_amount = Decimal(paid_minor) / 100

    booking = lock_booking(booking_id)
    if not booking:
        abort(422)
    amount_changed = payment_amount(booking.total_amount) != paid_amount
    if amount_changed and payment_amount(booking.original_amount) != paid_amount:
        abort(422)

    reference = f'uddoktapay:{invoice_id}'
    existing = Payment.query.filter_by(trxid=reference).first()
    if existing:
        if existing.booking_id != booking.id or existing.method != 'uddoktapay':
            abort(409)
        return booking

    # Serialize confirmations for the same room, including invoices for overlapping dates.
    db.session.get(Room, booking.room_id, with_for_update=True)
    eligible_room = available_rooms(
        Room.query.filter_by(id=booking.room_id), booking.checkin, booking.checkout
    ).first()
    requires_review = (
        amount_changed or booking.payment_status == 'paid' or booking.status != 'pending_payment'
        or eligible_room is None or not booking_has_current_dates(booking) or not booking_matches_capacity(booking)
    )
    db.session.add(Payment(
        booking_id=booking.id, user_id=booking.user_id, name=booking.user.username,
        method='uddoktapay', amount=float(paid_amount), trxid=reference,
        status='REVIEW_REQUIRED' if requires_review else 'CONFIRMED',
    ))
    if not requires_review:
        booking.payment_status = 'paid'
        booking.status = 'confirmed'
    db.session.commit()
    return booking


@app.get('/payment/uddoktapay/return')
def uddoktapay_return():
    try:
        booking = verify_uddoktapay_invoice(request.args.get('invoice_id'))
    except HTTPException:
        flash(tr('Payment verification is pending or unavailable. Check your bookings before retrying.', 'পেমেন্ট যাচাই অপেক্ষমাণ অথবা করা যাচ্ছে না। আবার চেষ্টা করার আগে আপনার বুকিং দেখুন।'), 'warning')
        return redirect(url_for('profile'))
    if booking.user_id != session.get('user_id'):
        return redirect(url_for('profile'))
    if booking.payment_status == 'paid':
        flash(tr('Payment received. Check your booking status below.', 'পেমেন্ট পাওয়া গেছে। নিচে বুকিংয়ের অবস্থা দেখুন।'), 'success')
    else:
        flash(tr('Payment received and awaiting review.', 'পেমেন্ট পাওয়া গেছে এবং পর্যালোচনার অপেক্ষায় আছে।'), 'info')
    return redirect(url_for('profile'))


@app.post('/payment/uddoktapay/webhook')
def uddoktapay_webhook():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = request.form
    verify_uddoktapay_invoice(payload.get('invoice_id'))
    return jsonify({'status': 'success'})


# ===================== WALLET =====================
@app.cli.command('init-wallet')
def init_wallet_schema():
    """Create the wallet tables on an existing database."""
    db.metadata.create_all(db.engine, tables=[
        WalletAccount.__table__, WalletEntry.__table__, WalletTopUp.__table__,
    ])


def wallet_current_user():
    user = get_user_by_id(session.get('user_id'))
    if user and user.blocked:
        abort(403)
    return user


@app.get('/wallet')
def wallet_page():
    user = wallet_current_user()
    if not user:
        return redirect(url_for('login'))
    if not wallet_schema_ready():
        flash(tr('The wallet will be available after setup.', 'সেটআপের পরে ওয়ালেট পাওয়া যাবে।'), 'info')
        return redirect(url_for('profile'))
    entries = WalletEntry.query.filter_by(user_id=user.id).order_by(WalletEntry.id.desc()).limit(50).all()
    topups = WalletTopUp.query.filter_by(user_id=user.id).order_by(WalletTopUp.created_at.desc()).limit(10).all()
    return render_template(
        'wallet.html', wallet_balance_minor=wallet_balance(user.id), wallet_entries=entries,
        wallet_topups=topups, wallet_request_id=str(uuid4()), wallet_token=generate_csrf(),
        uddoktapay_enabled=bool(app.config['UDDOKTAPAY_API_KEY']),
    )


@app.post('/wallet/top-up')
def wallet_topup():
    user = wallet_current_user()
    if not user:
        return redirect(url_for('login'))
    verify_form_csrf()
    if not app.config['UDDOKTAPAY_API_KEY'] or not wallet_schema_ready():
        abort(503)
    try:
        reference = str(UUID(request.form.get('request_id', '')))
        amount = amount_to_minor(request.form.get('amount'))
        if not MIN_TOPUP_MINOR <= amount <= MAX_TOPUP_MINOR:
            raise WalletError('Enter an amount from ৳10 to ৳100,000.')
    except WalletError as error:
        flash(str(error), 'warning')
        return redirect(url_for('wallet_page'), code=303)
    except ValueError:
        abort(400)

    created = wallet_insert(WalletTopUp.__table__, {
        'id': reference, 'user_id': user.id, 'amount_minor': amount,
    }, 'id')
    if not created:
        previous = db.session.get(WalletTopUp, reference)
        if previous.user_id != user.id or previous.amount_minor != amount:
            abort(409)
        if previous.status == 'pending' and previous.checkout_url:
            return redirect(previous.checkout_url, code=303)
        return redirect(url_for('wallet_page'), code=303)

    site = app.config['UDDOKTAPAY_SITE_URL']
    payload = {
        'full_name': user.username,
        'email': user.email,
        'amount': f'{Decimal(amount) / 100:.2f}',
        'metadata': {'travellerstop_wallet_topup_id': reference},
        'redirect_url': site + url_for('wallet_topup_return'),
        'cancel_url': site + url_for('wallet_page'),
        'webhook_url': site + url_for('wallet_topup_webhook'),
        'return_type': 'GET',
    }
    db.session.commit()
    try:
        gateway = uddoktapay_request('checkout-v2', payload)
        redirect_url = checkout_url(gateway, app.config['UDDOKTAPAY_API_URL'])
    except (requests.RequestException, ValueError):
        db.session.execute(
            db.update(WalletTopUp).where(
                WalletTopUp.id == reference, WalletTopUp.status == 'pending',
            ).values(status='failed'),
        )
        db.session.commit()
        logger.warning('Could not start wallet top-up %s', reference)
        flash(tr('Could not start the top-up. Please try again.', 'ওয়ালেটে টাকা যোগ করা যায়নি। আবার চেষ্টা করুন।'), 'warning')
        return redirect(url_for('wallet_page'), code=303)

    db.session.execute(
        db.update(WalletTopUp).where(
            WalletTopUp.id == reference, WalletTopUp.status == 'pending',
        ).values(checkout_url=redirect_url),
    )
    db.session.commit()
    return redirect(redirect_url, code=303)


def verify_wallet_topup(invoice_id):
    if not isinstance(invoice_id, str) or not invoice_id.strip() or len(invoice_id) > 80:
        abort(400)
    if not app.config['UDDOKTAPAY_API_KEY'] or not wallet_schema_ready():
        abort(503)
    try:
        payment = uddoktapay_request('verify-payment', {'invoice_id': invoice_id})
    except (requests.RequestException, ValueError):
        abort(502)
    if payment.get('status') != 'COMPLETED':
        abort(409)
    metadata = payment.get('metadata')
    reference = metadata.get('travellerstop_wallet_topup_id') if isinstance(metadata, dict) else None
    if not isinstance(reference, str) or len(reference) != 36:
        abort(422)
    try:
        amount = amount_to_minor(payment.get('amount'))
    except WalletError:
        abort(422)

    # Claim the top-up conditionally so concurrent callbacks cannot replace
    # its invoice or credit funds twice, even on SQLite.
    try:
        user_id = db.session.execute(
            db.update(WalletTopUp).where(
                WalletTopUp.id == reference,
                WalletTopUp.amount_minor == amount,
                WalletTopUp.invoice_id.is_(None),
            ).values(status='completed', invoice_id=invoice_id).returning(WalletTopUp.user_id),
        ).scalar_one_or_none()
        if user_id is None:
            previous = db.session.get(WalletTopUp, reference)
            if not previous or previous.amount_minor != amount:
                abort(422)
            if previous.invoice_id != invoice_id:
                abort(409)
            return previous.user_id

        post_wallet_entry(
            user_id, amount, 'topup', f'topup:{reference}', 'UddoktaPay top-up',
        )
        db.session.commit()
        return user_id
    except (IntegrityError, WalletError):
        db.session.rollback()
        logger.warning('Could not credit verified wallet top-up %s', reference)
        abort(409)


@app.get('/wallet/top-up/return')
def wallet_topup_return():
    try:
        user_id = verify_wallet_topup(request.args.get('invoice_id'))
    except HTTPException:
        flash(tr('Top-up verification is pending or unavailable. Check your wallet before retrying.',
                 'টপ-আপ যাচাই অপেক্ষমাণ অথবা করা যাচ্ছে না। আবার চেষ্টা করার আগে ওয়ালেট দেখুন।'), 'warning')
    else:
        if user_id == session.get('user_id'):
            flash(tr('Wallet top-up confirmed.', 'ওয়ালেটে টাকা যোগ হয়েছে।'), 'success')
    return redirect(url_for('wallet_page'))


@app.post('/wallet/top-up/webhook')
def wallet_topup_webhook():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = request.form
    verify_wallet_topup(payload.get('invoice_id'))
    return jsonify({'status': 'success'})


def wallet_booking_amount(booking):
    amount = payment_amount(booking.total_amount)
    if amount is None:
        return 0
    try:
        return amount_to_minor(amount)
    except WalletError:
        return 0


@app.post('/payment/<int:booking_id>/wallet')
def wallet_checkout(booking_id):
    user = wallet_current_user()
    if not user:
        return redirect(url_for('login'))
    verify_form_csrf()
    if not wallet_schema_ready():
        abort(503)
    booking = lock_booking(booking_id)
    if not booking or booking.user_id != user.id:
        abort(404)

    # Use the same room lock as gateway confirmation before testing availability.
    db.session.get(Room, booking.room_id, with_for_update=True)
    minor = wallet_booking_amount(booking)
    try:
        if (
            not minor or booking.status != 'pending_payment' or booking.payment_status != 'unpaid'
            or not booking_has_current_dates(booking) or payment_under_review(booking_id)
        ):
            raise WalletError('Wallet payment is unavailable for this booking.')
        eligible_room = available_rooms(
            Room.query.filter_by(id=booking.room_id), booking.checkin, booking.checkout,
        ).first()
        if not eligible_room or not booking_matches_capacity(booking):
            raise WalletError('This stay is no longer available for that party and dates.')
        if not post_wallet_entry(user.id, -minor, 'booking', f'booking:{booking_id}', f'Booking #{booking_id}'):
            raise WalletError('This booking has already been paid from your wallet.')

        db.session.add(Payment(
            booking_id=booking_id, user_id=user.id, name=user.username, method='wallet',
            amount=float(Decimal(minor) / 100), trxid=f'wallet:{booking_id}', status='CONFIRMED',
        ))
        booking.payment_status = 'paid'
        booking.status = 'confirmed'
        db.session.commit()
    except WalletError as error:
        db.session.rollback()
        flash(str(error), 'warning')
        return redirect(url_for('payment_page', booking_id=booking_id), code=303)
    except IntegrityError:
        db.session.rollback()
        flash(tr('Could not complete the wallet payment. Check the booking before retrying.',
                 'ওয়ালেট পেমেন্ট সম্পন্ন হয়নি। আবার চেষ্টা করার আগে বুকিংটি দেখুন।'), 'warning')
        return redirect(url_for('payment_page', booking_id=booking_id), code=303)

    flash(tr('Booking paid from your wallet.', 'ওয়ালেট থেকে বুকিংয়ের টাকা পরিশোধ হয়েছে।'), 'success')
    return redirect(url_for('profile'), code=303)


@app.post('/pay')
def pay():
    return jsonify({
        'status': 'failed',
        'msg': tr('Continue to UddoktaPay from your booking.', 'বুকিং থেকে উদ্যোক্তাপে-তে পেমেন্ট করুন।'),
    }), 410


@app.post('/cancel-booking/<int:booking_id>')
def cancel_booking(booking_id):
    wants_json = request.is_json or request.accept_mimetypes.best == 'application/json'
    user = get_user_by_id(session.get('user_id'))
    if not user or user.blocked:
        return (jsonify({'success': False}), 401) if wants_json else redirect(url_for('login'))
    verify_form_csrf()
    booking = lock_booking(booking_id)
    if not booking or booking.user_id != user.id:
        abort(404)

    if booking.status in ('confirmed', 'pending_payment'):
        booking.status = 'cancel_requested' if booking.payment_status == 'paid' else 'cancelled'
        db.session.commit()

    if booking.status == 'cancel_requested':
        message = tr('Cancellation submitted for review.', 'বাতিলের অনুরোধ পর্যালোচনার জন্য জমা হয়েছে।')
    elif booking.status == 'cancelled':
        message = tr('Booking cancelled.', 'বুকিং বাতিল হয়েছে।')
    else:
        message = tr('This booking cannot be cancelled.', 'এই বুকিংটি বাতিল করা যায় না।')
        if wants_json:
            return jsonify({'success': False, 'message': message}), 409
        flash(message, 'warning')
        return redirect(url_for('profile'), code=303)

    if wants_json:
        return jsonify({'success': True, 'message': message})
    flash(message, 'success')
    return redirect(url_for('profile'), code=303)


@app.get('/bookings/<int:booking_id>/calendar.ics')
def booking_calendar(booking_id):
    user = get_user_by_id(session.get('user_id'))
    booking = db.session.get(Booking, booking_id) if user and not user.blocked else None
    if (
        not booking or booking.user_id != user.id or booking.status != 'confirmed'
        or booking.payment_status != 'paid' or not booking.room
    ):
        abort(404)

    try:
        calendar = stay_calendar(
            booking.id, booking.checkin, booking.checkout, booking.room.title, booking.room.location,
        )
    except (TypeError, ValueError):
        abort(404)
    return calendar, 200, {
        'Content-Type': 'text/calendar; charset=utf-8',
        'Content-Disposition': f'attachment; filename="traveller-stop-booking-{booking.id}.ics"',
        'Cache-Control': 'private, no-store',
    }


# ===================== PROFILE =====================
@app.route('/profile')
def profile():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    user = get_user_by_id(session.get('user_id'))
    if not user or user.blocked:
        session.clear()
        return redirect(url_for('login'))
    return render_template(
        'profile.html', user=user, my_rooms=user.rooms, my_bookings=user.bookings,
        booking_guest_counts=booking_guest_counts(user.bookings),
    )

@app.route('/update-profile', methods=['POST'])
def update_profile():
    if 'user_id' not in session:
        return jsonify({"success": False, "message": tr('Please login first.', 'আগে সাইন ইন করুন।')}), 401

    user = get_user_by_id(session.get('user_id'))
    if not user or user.blocked:
        return jsonify({"success": False, "message": tr('User not found.', 'ব্যবহারকারীকে পাওয়া যায়নি।')}), 404

    verify_form_csrf()
    try:
        for field, limit in (
            ('phone', 20), ('location', 200), ('profession', 100), ('qualification', 100), ('nid', 50)
        ):
            if field in request.form:
                value = request.form.get(field, '').strip() or None
                if value and len(value) > limit:
                    raise ValueError('Profile field exceeds its length limit')
                if field == 'nid' and value != user.nid:
                    user.nid_verified = False
                setattr(user, field, value)

        file = request.files.get('profile_pic')
        if file and file.filename:
            uploaded_image = save_uploaded_file(file, 'profile')
            if uploaded_image:
                user.profile_pic = uploaded_image

        db.session.commit()
        return jsonify({
            "success": True,
            "message": tr('Profile updated successfully!', 'প্রোফাইল হালনাগাদ হয়েছে।'),
            "profile_pic": url_for('static', filename=user.profile_pic) if user.profile_pic else None
        })
    except ValueError:
        db.session.rollback()
        return jsonify({'success': False, 'message': tr(
            'Check the profile fields and choose a valid image.', 'প্রোফাইলের তথ্য ও ছবিটি যাচাই করুন।'
        )}), 400
    except Exception:
        db.session.rollback()
        logger.exception('Profile update failed')
        return jsonify({"success": False, "message": tr('Server error. Please try again.', 'সার্ভারে সমস্যা হয়েছে। আবার চেষ্টা করুন।')}), 500

# ===================== ADMIN ROUTES =====================
def require_admin(write=False):
    user = get_user_by_id(session.get('user_id'))
    if not user or not user.is_admin or user.blocked:
        abort(403)
    if write:
        try:
            validate_csrf(request.form.get('csrf_token'))
        except ValidationError:
            abort(400)
    return user


def render_admin(section, **context):
    response = make_response(render_template(
        'admin.html', section=section, admin_token=generate_csrf(), **context,
    ))
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/admin')
def admin():
    require_admin()
    return render_admin(
        'overview',
        guest_count=User.query.count(),
        listing_count=Room.query.count(),
        cancellation_count=Booking.query.filter_by(status='cancel_requested').count(),
        review_count=Payment.query.filter_by(status='REVIEW_REQUIRED').count(),
        recent_bookings=Booking.query.order_by(Booking.id.desc()).limit(6).all(),
    )


@app.get('/admin/<any(bookings,rooms,users,identity,payments):section>')
def admin_section(section):
    require_admin()
    model = {'bookings': Booking, 'rooms': Room, 'users': User,
             'identity': User, 'payments': Payment}[section]
    statement = select(model)
    if section == 'identity':
        statement = statement.where(User.nid.is_not(None), User.nid != '')
    if section == 'payments' and request.args.get('status') == 'review':
        statement = statement.where(Payment.status == 'REVIEW_REQUIRED')
    if section == 'bookings' and request.args.get('status') == 'cancellations':
        statement = statement.where(Booking.status == 'cancel_requested')
    page = db.paginate(statement.order_by(model.id.desc()), per_page=25, error_out=False)
    return render_admin(section, page=page)


@app.post('/admin/block-user/<int:uid>')
def block_user(uid):
    require_admin(write=True)
    user = db.get_or_404(User, uid, with_for_update=True)
    if user.is_admin:
        abort(403)
    action = request.form.get('action')
    if action not in ('block', 'unblock'):
        abort(400)
    user.blocked = action == 'block'
    db.session.commit()
    flash('Account blocked.' if user.blocked else 'Account unblocked.', 'success')
    return redirect(url_for('admin_section', section='users'), code=303)


@app.post('/admin/verify-nid/<int:uid>')
def verify_nid(uid):
    require_admin(write=True)
    user = db.get_or_404(User, uid, with_for_update=True)
    if not user.nid:
        abort(409)
    user.nid_verified = True
    db.session.commit()
    flash('Identity verified.', 'success')
    return redirect(url_for('admin_section', section='identity'), code=303)


def admin_booking_payable(booking):
    if (
        booking.status != 'pending_payment' or booking.payment_status != 'unpaid'
        or not booking_has_current_dates(booking)
    ):
        return False
    db.session.get(Room, booking.room_id, with_for_update=True)
    return booking_matches_capacity(booking) and available_rooms(
        Room.query.filter_by(id=booking.room_id), booking.checkin, booking.checkout,
    ).first() is not None


@app.post('/admin/confirm-payment/<int:pid>')
def confirm_payment(pid):
    require_admin(write=True)
    payment = db.get_or_404(Payment, pid)
    booking = lock_booking(payment.booking_id)
    if booking is None:
        abort(404)
    payment = db.get_or_404(Payment, pid, with_for_update=True, populate_existing=True)
    amount = payment_amount(payment.amount)
    if (payment.status == 'PENDING' and payment.method not in ('uddoktapay', 'wallet')
            and payment.user_id == booking.user_id
            and amount is not None and amount == payment_amount(booking.total_amount)
            and admin_booking_payable(booking) and not payment_under_review(booking.id)):
        payment.status = 'CONFIRMED'
        booking.payment_status = 'paid'
        booking.status = 'confirmed'
        db.session.commit()
        flash('Payment confirmed.', 'success')
    else:
        flash('This payment cannot be confirmed. Check the amount and booking status.', 'warning')
    return redirect(url_for('admin_section', section='payments'), code=303)


@app.post('/admin/manual-confirm-booking/<int:bid>')
def admin_manual_confirm(bid):
    require_admin(write=True)
    booking = lock_booking(bid)
    if booking is None:
        abort(404)
    reference = request.form.get('reference', '').strip()
    amount = payment_amount(booking.total_amount)
    if (not re.fullmatch(r'[\w-]{4,70}', reference, flags=re.ASCII)
            or amount is None or not admin_booking_payable(booking)
            or payment_under_review(booking.id)):
        flash('Enter a valid payment reference for an available, unpaid booking.', 'warning')
        return redirect(url_for('admin_section', section='bookings'), code=303)
    db.session.add(Payment(
        booking_id=booking.id, user_id=booking.user_id, name=booking.user.username,
        method='admin_manual', amount=float(amount), trxid=f'manual:{reference}', status='CONFIRMED',
    ))
    booking.payment_status = 'paid'
    booking.status = 'confirmed'
    try:
        db.session.commit()
        flash('Payment recorded and booking confirmed.', 'success')
    except IntegrityError:
        db.session.rollback()
        flash('That payment reference is already in use.', 'warning')
    return redirect(url_for('admin_section', section='bookings'), code=303)


@app.post('/admin/approve-cancellation/<int:bid>')
def admin_approve_cancellation(bid):
    actor = require_admin(write=True)
    booking = lock_booking(bid)
    if booking is None:
        abort(404)
    if booking.status == 'cancel_requested':
        try:
            message = 'Cancellation approved.'
            if booking.payment_status == 'paid':
                percent = request.form.get('refund_percent', type=int)
                if percent not in (0, 50, 100):
                    abort(400)
                if percent:
                    if not wallet_schema_ready():
                        raise WalletError('Initialize wallet tables before crediting a refund.')
                    payment = (
                        Payment.query.filter(
                            Payment.booking_id == booking.id, Payment.user_id == booking.user_id,
                            Payment.status.in_(('CONFIRMED', 'PAID')),
                        )
                        .order_by(Payment.id).with_for_update().first()
                    )
                    if payment is None:
                        raise WalletError('No confirmed payment is recorded. Review this booking before approving.')
                    paid_minor = amount_to_minor(payment_amount(payment.amount))
                    refund_minor = (paid_minor * percent + 50) // 100
                    refund_payment_to_wallet(
                        booking, payment, actor.id, 'Approved booking cancellation', amount_minor=refund_minor,
                    )
                    booking.payment_status = 'refunded' if refund_minor == paid_minor else 'partially_refunded'
                    message = 'Cancellation approved and refund credited to the guest wallet.'
            booking.status = 'cancelled'
            db.session.commit()
            flash(message, 'success')
        except WalletError as error:
            db.session.rollback()
            flash(str(error), 'warning')
    return redirect(url_for('admin_section', section='bookings'), code=303)


@app.post('/admin/payments/<int:pid>/wallet-refund')
def admin_refund_payment(pid):
    actor = require_admin(write=True)
    payment = db.get_or_404(Payment, pid)
    booking = lock_booking(payment.booking_id)
    if booking is None:
        abort(404)
    payment = db.get_or_404(Payment, pid, with_for_update=True, populate_existing=True)
    if payment.status == 'REVIEW_REQUIRED':
        try:
            if not wallet_schema_ready():
                raise WalletError('Initialize wallet tables before crediting a refund.')
            refund_payment_to_wallet(booking, payment, actor.id, 'Payment exception resolved by staff')
            db.session.commit()
            flash('Payment credited to the guest wallet.', 'success')
        except WalletError as error:
            db.session.rollback()
            flash(str(error), 'warning')
    return redirect(url_for('admin_section', section='payments'), code=303)


@app.route('/admin/coupons', methods=['GET', 'POST'])
def admin_coupons():
    require_admin(write=request.method == 'POST')
    if request.method == 'POST':
        code = request.form.get('code', '').strip().upper()
        discount = request.form.get('discount', type=int)
        limit = request.form.get('max_uses', type=int)
        if (not re.fullmatch(r'[A-Z0-9_-]{3,50}', code)
                or code == FIRST_BOOKING_CODE or not discount or not 1 <= discount <= 90
                or not limit or not 1 <= limit <= 100_000):
            flash('Use a unique code, a 1–90% discount and a limit between 1 and 100,000.', 'warning')
        else:
            db.session.add(Coupon(code=code, discount_percent=discount, max_uses=limit))
            try:
                db.session.commit()
                flash('Coupon created.', 'success')
            except IntegrityError:
                db.session.rollback()
                flash('That coupon code is already in use.', 'warning')
        return redirect(url_for('admin_coupons'), code=303)
    page = db.paginate(select(Coupon).order_by(Coupon.id.desc()), per_page=25, error_out=False)
    return render_admin('coupons', page=page)


@app.post('/admin/coupons/<int:coupon_id>/status')
def admin_coupon_status(coupon_id):
    require_admin(write=True)
    coupon = db.get_or_404(Coupon, coupon_id, with_for_update=True)
    action = request.form.get('action')
    if action not in ('activate', 'deactivate'):
        abort(400)
    coupon.active = action == 'activate'
    db.session.commit()
    flash('Coupon status updated.', 'success')
    return redirect(url_for('admin_coupons'), code=303)


@app.get('/admin/wallets')
def admin_wallets():
    require_admin()
    if not wallet_schema_ready():
        return render_admin('wallets', wallet_unavailable=True)
    query = request.args.get('q', '').strip()[:100]
    statement = select(User).order_by(User.id.desc())
    if query:
        statement = statement.where(or_(
            User.username.icontains(query, autoescape=True),
            User.email.icontains(query, autoescape=True),
        ))
    page = db.paginate(statement, per_page=25, error_out=False)
    accounts = WalletAccount.query.filter(WalletAccount.user_id.in_([user.id for user in page.items])).all()
    return render_admin('wallets', page=page, query=query, balances={
        account.user_id: account.balance_minor for account in accounts
    })


@app.get('/admin/wallets/<int:uid>')
def admin_wallet(uid):
    require_admin()
    if not wallet_schema_ready():
        return render_admin('wallets', wallet_unavailable=True)
    user = db.get_or_404(User, uid)
    account = db.session.get(WalletAccount, user.id)
    page = db.paginate(
        select(WalletEntry).where(WalletEntry.user_id == user.id).order_by(WalletEntry.id.desc()),
        per_page=25, error_out=False,
    )
    topups = WalletTopUp.query.filter_by(user_id=user.id).order_by(WalletTopUp.id.desc()).limit(10).all()
    return render_admin(
        'wallets', wallet_user=user, balance_minor=account.balance_minor if account else 0,
        page=page, topups=topups, operation=secrets.token_hex(16),
    )


@app.post('/admin/wallets/<int:uid>/adjust')
def admin_wallet_adjust(uid):
    actor = require_admin(write=True)
    if not wallet_schema_ready():
        abort(503)
    db.get_or_404(User, uid)
    raw_amount = request.form.get('amount', '')
    direction = request.form.get('direction')
    note = request.form.get('note', '').strip()
    operation = request.form.get('operation', '')
    if (not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,2})?', raw_amount)
            or direction not in ('credit', 'debit')
            or not 1 <= len(note) <= 200 or not re.fullmatch(r'[0-9a-f]{32}', operation)):
        abort(400)
    amount = payment_amount(raw_amount)
    if amount is None:
        abort(400)
    delta_minor = int(amount * 100) * (1 if direction == 'credit' else -1)
    try:
        added = post_wallet_entry(
            uid, delta_minor, 'admin_adjustment', f'admin:{actor.id}:{operation}', note, actor.id,
        )
        db.session.commit()
        flash('Wallet adjustment recorded.' if added else 'Wallet adjustment was already recorded.', 'success')
    except WalletError as error:
        db.session.rollback()
        flash(str(error), 'warning')
    return redirect(url_for('admin_wallet', uid=uid), code=303)


# ===================== STATIC PAGES =====================
@app.route('/about')
def about(): return render_template('about_us.html')
@app.route('/services')
def services(): return render_template('our_services.html')
@app.route('/contact')
def contact(): return render_template('contact_us.html')
@app.route('/help')
def help_center(): return render_template('help_center.html')
@app.route('/safety-tips')
def safety_tips(): return render_template('safe_tips.html')
@app.route('/terms')
def terms(): return render_template('terms_of_service.html')
@app.route('/privacy')
def privacy(): return render_template('privacy_policy.html')
@app.route('/cancellation-policy')
def cancellation_policy(): return render_template('cancellation_policy.html')

# ===================== INIT =====================
@app.cli.command('init-discovery')
def init_discovery():
    """Create the listing metadata, booking guest counts and stay review tables."""
    table_names = ('room_details', 'booking_guest_counts', 'room_reviews')
    tables = [db.metadata.tables[name] for name in table_names if name in db.metadata.tables]
    db.metadata.create_all(bind=db.engine, tables=tables)


@app.cli.command('init-db')
def init_db():
    """Create the application tables and optionally bootstrap an admin account."""
    with app.app_context():
        db.create_all()
        admin_email = os.getenv('ADMIN_EMAIL', '').strip().lower()
        admin_pass = os.getenv('ADMIN_PASSWORD', '')
        if admin_email and admin_pass and not get_user_by_email(admin_email):
            if len(admin_pass) > 128 or not is_strong_password(admin_pass):
                raise RuntimeError('ADMIN_PASSWORD must satisfy the site password requirements.')
            admin = User(username='Admin', email=admin_email,
                        password=generate_password_hash(admin_pass),
                        is_admin=True, role='admin', nid_verified=True)
            db.session.add(admin)
            db.session.commit()
            logger.info("Initial admin account created")

register_reviews(app, Booking, Room, User, lock_booking, verify_form_csrf, tr)


if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', 5000)), debug=False)
