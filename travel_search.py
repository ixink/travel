import math
import re
import unicodedata
from datetime import date
from decimal import Decimal
from functools import lru_cache
from heapq import nsmallest


# Approximate centres used for listings without a host-provided location.
# Each entry starts with the English and Bangla display names.
PLACES = (
    (23.81, 90.41, ('Dhaka', 'ঢাকা', 'Dacca')),
    (23.89, 90.10, ('Savar', 'সাভার')),
    (24.00, 90.42, ('Gazipur', 'গাজীপুর')),
    (24.44, 90.78, ('Kishoreganj', 'কিশোরগঞ্জ')),
    (23.86, 90.00, ('Manikganj', 'মানিকগঞ্জ')),
    (23.55, 90.53, ('Munshiganj', 'মুন্সীগঞ্জ')),
    (23.62, 90.50, ('Narayanganj', 'নারায়ণগঞ্জ', 'নারায়ণগঞ্জ')),
    (23.92, 90.72, ('Narsingdi', 'নরসিংদী')),
    (24.25, 89.92, ('Tangail', 'টাঙ্গাইল')),
    (23.61, 89.84, ('Faridpur', 'ফরিদপুর')),
    (23.01, 89.83, ('Gopalganj', 'গোপালগঞ্জ')),
    (23.17, 90.20, ('Madaripur', 'মাদারীপুর')),
    (23.76, 89.65, ('Rajbari', 'রাজবাড়ী', 'রাজবাড়ী')),
    (23.21, 90.35, ('Shariatpur', 'শরীয়তপুর', 'শরীয়তপুর')),
    (24.75, 90.40, ('Mymensingh', 'ময়মনসিংহ', 'ময়মনসিংহ')),
    (24.93, 89.94, ('Jamalpur', 'জামালপুর')),
    (25.02, 90.01, ('Sherpur', 'শেরপুর')),
    (24.88, 90.73, ('Netrokona', 'নেত্রকোণা', 'Netrakona', 'নেত্রকোনা')),
    (22.36, 91.78, ('Chattogram', 'চট্টগ্রাম', 'Chittagong')),
    (21.43, 92.01, ("Cox's Bazar", 'কক্সবাজার', 'Coxs Bazar', 'Cox Bazar', 'কক্স বাজার')),
    (21.82, 92.37, ('Bandarban', 'বান্দরবান')),
    (22.65, 92.17, ('Rangamati', 'রাঙামাটি', 'রাঙ্গামাটি')),
    (23.12, 91.98, ('Khagrachhari', 'খাগড়াছড়ি', 'Khagrachari', 'খাগড়াছড়ি')),
    (23.97, 91.11, ('Brahmanbaria', 'ব্রাহ্মণবাড়িয়া', 'ব্রাহ্মণবাড়িয়া')),
    (23.23, 90.66, ('Chandpur', 'চাঁদপুর')),
    (23.46, 91.18, ('Cumilla', 'কুমিল্লা', 'Comilla')),
    (23.02, 91.40, ('Feni', 'ফেনী')),
    (22.95, 90.83, ('Lakshmipur', 'লক্ষ্মীপুর', 'Laxmipur')),
    (22.82, 91.10, ('Noakhali', 'নোয়াখালী', 'নোয়াখালী')),
    (24.89, 91.87, ('Sylhet', 'সিলেট')),
    (24.37, 91.41, ('Habiganj', 'হবিগঞ্জ')),
    (24.48, 91.78, ('Moulvibazar', 'মৌলভীবাজার', 'Maulvibazar', 'Moulvi Bazar', 'মৌলভী বাজার')),
    (25.07, 91.40, ('Sunamganj', 'সুনামগঞ্জ')),
    (22.70, 90.35, ('Barishal', 'বরিশাল', 'Barisal')),
    (22.16, 90.13, ('Barguna', 'বরগুনা')),
    (22.69, 90.65, ('Bhola', 'ভোলা')),
    (22.64, 90.20, ('Jhalokati', 'ঝালকাঠি', 'Jhalakathi')),
    (22.36, 90.33, ('Patuakhali', 'পটুয়াখালী', 'পটুয়াখালী')),
    (22.58, 89.98, ('Pirojpur', 'পিরোজপুর')),
    (22.85, 89.54, ('Khulna', 'খুলনা')),
    (22.66, 89.79, ('Bagerhat', 'বাগেরহাট')),
    (23.64, 88.85, ('Chuadanga', 'চুয়াডাঙ্গা', 'চুয়াডাঙ্গা')),
    (23.16, 89.22, ('Jashore', 'যশোর', 'Jessore')),
    (23.54, 89.17, ('Jhenaidah', 'ঝিনাইদহ')),
    (23.90, 89.12, ('Kushtia', 'কুষ্টিয়া', 'কুষ্টিয়া')),
    (23.49, 89.42, ('Magura', 'মাগুরা')),
    (23.77, 88.63, ('Meherpur', 'মেহেরপুর')),
    (23.17, 89.50, ('Narail', 'নড়াইল', 'নড়াইল')),
    (22.72, 89.07, ('Satkhira', 'সাতক্ষীরা')),
    (24.37, 88.60, ('Rajshahi', 'রাজশাহী')),
    (24.85, 89.37, ('Bogura', 'বগুড়া', 'Bogra', 'বগুড়া')),
    (24.59, 88.28, ('Chapainawabganj', 'চাঁপাইনবাবগঞ্জ', 'Chapai Nawabganj')),
    (25.10, 89.03, ('Joypurhat', 'জয়পুরহাট', 'Jaipurhat', 'জয়পুরহাট')),
    (24.80, 88.94, ('Naogaon', 'নওগাঁ')),
    (24.41, 88.99, ('Natore', 'নাটোর')),
    (24.01, 89.24, ('Pabna', 'পাবনা')),
    (24.46, 89.70, ('Sirajganj', 'সিরাজগঞ্জ')),
    (25.75, 89.25, ('Rangpur', 'রংপুর')),
    (25.63, 88.64, ('Dinajpur', 'দিনাজপুর')),
    (25.33, 89.54, ('Gaibandha', 'গাইবান্ধা')),
    (25.81, 89.64, ('Kurigram', 'কুড়িগ্রাম', 'কুড়িগ্রাম')),
    (25.92, 89.45, ('Lalmonirhat', 'লালমনিরহাট')),
    (25.94, 88.85, ('Nilphamari', 'নীলফামারী')),
    (26.33, 88.55, ('Panchagarh', 'পঞ্চগড়', 'পঞ্চগড়')),
    (26.03, 88.47, ('Thakurgaon', 'ঠাকুরগাঁও')),
    (23.79, 90.41, ('Gulshan', 'গুলশান')),
    (23.79, 90.40, ('Banani', 'বনানী')),
    (23.75, 90.38, ('Dhanmondi', 'ধানমন্ডি', 'ধানমণ্ডি')),
    (23.87, 90.40, ('Uttara', 'উত্তরা')),
    (23.82, 90.36, ('Mirpur', 'মিরপুর')),
    (23.82, 90.45, ('Bashundhara', 'বসুন্ধরা')),
    (23.81, 90.43, ('Baridhara', 'বারিধারা')),
    (22.27, 91.80, ('Patenga', 'পতেঙ্গা')),
    (22.49, 92.22, ('Kaptai', 'কাপ্তাই')),
    (24.31, 91.73, ('Sreemangal', 'শ্রীমঙ্গল', 'Srimangal')),
    (25.18, 92.01, ('Jaflong', 'জাফলং')),
    (25.10, 91.90, ('Ratargul', 'রাতারগুল')),
    (21.82, 90.12, ('Kuakata', 'কুয়াকাটা', 'কুয়াকাটা')),
    (20.63, 92.32, ("Saint Martin's Island", 'সেন্ট মার্টিন', 'St Martin', 'Saint Martin', 'সেন্টমার্টিন')),
    (21.24, 92.05, ('Inani', 'ইনানী', 'ইনানি')),
)

AMENITY_OPTIONS = (
    ('Free WiFi', 'Free WiFi', 'বিনামূল্যে ওয়াই-ফাই'),
    ('Air Conditioning', 'Air conditioning', 'শীতাতপ নিয়ন্ত্রণ'),
    ('Parking', 'Parking', 'পার্কিং'),
    ('Television', 'Television', 'টেলিভিশন'),
    ('Kitchen', 'Kitchen', 'রান্নাঘর'),
    ('Washing Machine', 'Washing machine', 'ওয়াশিং মেশিন'),
    ('Balcony', 'Balcony', 'বারান্দা'),
    ('Hot Water', 'Hot water', 'গরম পানি'),
    ('Breakfast', 'Breakfast', 'সকালের নাশতা'),
    ('Security', 'Security', 'নিরাপত্তা'),
)
TRIP_OPTIONS = (
    ('family', 'Family trip', 'পারিবারিক ভ্রমণ'),
    ('work', 'Work trip', 'কাজের ভ্রমণ'),
    ('budget', 'Budget trip', 'সাশ্রয়ী ভ্রমণ'),
    ('quiet', 'Quiet getaway', 'নিরিবিলি ভ্রমণ'),
)
SORT_OPTIONS = (
    ('recommended', 'Recommended', 'প্রস্তাবিত'),
    ('price_asc', 'Lowest price', 'সর্বনিম্ন দাম'),
    ('price_desc', 'Highest price', 'সর্বোচ্চ দাম'),
    ('nearest', 'Nearest', 'সবচেয়ে কাছে'),
    ('newest', 'Newest', 'নতুন আবাসন'),
    ('rating', 'Highest rated', 'সর্বোচ্চ রেটিং'),
)

PAGE_SIZE = 18
MAX_PAGE = 100
MAX_SAVED = 100
BENGALI_DIGITS = str.maketrans('০১২৩৪৫৬৭৮৯', '0123456789')


def normalize_place(text):
    text = unicodedata.normalize('NFKC', text).casefold().translate(BENGALI_DIGITS)
    cleaned = (
        char if unicodedata.category(char)[0] in 'LMN' else ' '
        for char in text if char not in "'’ʼ\u200c\u200d"
    )
    return ' '.join(''.join(cleaned).split())


NORMALIZED_PLACES = tuple(
    (latitude, longitude, names, tuple(dict.fromkeys(map(normalize_place, names))))
    for latitude, longitude, names in PLACES
)
PLACE_LOOKUP = {
    alias: names for _, _, names, aliases in NORMALIZED_PLACES for alias in aliases
}


def place_aliases(text):
    return PLACE_LOOKUP.get(normalize_place(text), (text,))


def contains_phrase(text, term):
    return f' {term} ' in f' {text} '


@lru_cache(maxsize=2048)
def district_centre(address):
    location = normalize_place(address)
    best_match = None
    best_length = 0
    for latitude, longitude, _, aliases in NORMALIZED_PLACES:
        for alias in aliases:
            if len(alias) > best_length and contains_phrase(location, alias):
                best_match = latitude, longitude
                best_length = len(alias)
    return best_match


def coordinate_pair(latitude, longitude):
    try:
        latitude, longitude = float(latitude), float(longitude)
    except (TypeError, ValueError, OverflowError):
        return None
    if -90 <= latitude <= 90 and -180 <= longitude <= 180:
        return latitude, longitude
    return None


def nearby_origin(latitude, longitude):
    pair = coordinate_pair(latitude, longitude)
    return tuple(round(value, 1) for value in pair) if pair else None


def distance_km(origin, destination):
    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, destination)
    value = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1, value)))


def search_dates(checkin, checkout):
    try:
        start, end = date.fromisoformat(checkin), date.fromisoformat(checkout)
    except (TypeError, ValueError):
        return None
    if start.isoformat() == checkin and end.isoformat() == checkout and start < end:
        return checkin, checkout
    return None


def bounded_int(value, default, minimum, maximum):
    normalized = value.translate(BENGALI_DIGITS) if isinstance(value, str) else ''
    if not re.fullmatch(r'[0-9]{1,10}', normalized):
        return default
    return min(maximum, max(minimum, int(normalized)))


def price_filter(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,2})?', value.translate(BENGALI_DIGITS)):
        return ''
    return Decimal(value.translate(BENGALI_DIGITS))


def search_filters(args, property_types, max_guests):
    minimum = price_filter(args.get('min_price'))
    maximum = price_filter(args.get('max_price'))
    inverted_prices = minimum != '' and maximum != '' and minimum > maximum
    amenities = set(args.getlist('amenities'))
    return {
        'guests': bounded_int(args.get('guests'), 1, 1, max_guests),
        'property_type': args.get('property_type') if args.get('property_type') in {item[0] for item in property_types} else '',
        'min_price': maximum if inverted_prices else minimum,
        'max_price': minimum if inverted_prices else maximum,
        'amenities': tuple(value for value, _, _ in AMENITY_OPTIONS if value in amenities),
        'sort': args.get('sort') if args.get('sort') in {item[0] for item in SORT_OPTIONS} else 'recommended',
        'trip': args.get('trip') if args.get('trip') in {item[0] for item in TRIP_OPTIONS} else '',
        'radius': bounded_int(args.get('radius'), 100, 10, 200),
    }


def saved_room_ids(args):
    ids = (
        bounded_int(value, 0, 0, 2_147_483_647)
        for value in args.getlist('saved_id')[:MAX_SAVED]
    )
    return tuple(dict.fromkeys(value for value in ids if value))


def typo_distance(source, target, maximum):
    """Bounded edit distance with one edit for adjacent transpositions."""
    if abs(len(source) - len(target)) > maximum:
        return maximum + 1
    two_back = None
    previous = list(range(len(target) + 1))
    for i, left in enumerate(source, 1):
        current = [i]
        for j, right in enumerate(target, 1):
            edits = min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (left != right))
            if two_back is not None and j > 1 and left == target[j - 2] and source[i - 2] == right:
                edits = min(edits, two_back[j - 2] + 1)
            current.append(edits)
        if min(current) > maximum:
            return maximum + 1
        two_back, previous = previous, current
    return previous[-1]


def matching_places(term):
    query = normalize_place(term)
    if not query:
        return (), ()
    exact = tuple(dict.fromkeys(map(normalize_place, place_aliases(term))))
    if query in PLACE_LOOKUP or not 4 <= len(query) <= 24:
        return exact, ()

    threshold = 1 if len(query) <= 8 else 2
    best = threshold + 1
    fuzzy = set()
    for _, _, _, aliases in NORMALIZED_PLACES:
        distance = min(
            (typo_distance(query, alias, threshold) for alias in aliases if alias[0] == query[0]),
            default=threshold + 1,
        )
        if distance <= threshold:
            if distance < best:
                best = distance
                fuzzy.clear()
            if distance == best:
                fuzzy.update(aliases)
    return exact, tuple(sorted(fuzzy))


def match_rank(aliases, fuzzy_aliases, title, location):
    """Smaller ranks indicate a better match. Ranks 6+ are typo fallback."""
    if not aliases:
        return 0
    if title in aliases or location in aliases:
        return 0
    if any(contains_phrase(location, name) for name in aliases):
        return 1
    if any(contains_phrase(title, name) for name in aliases):
        return 2
    text = f'{location} {title}'
    words = text.split()
    best = None
    for name in aliases:
        terms = name.split()
        if all(word in words for word in terms):
            return 3
        if len(name) >= 3 and any(word.startswith(name) for word in words):
            return 4
        if not 4 <= len(name) <= 24 or len(terms) > 3:
            continue
        threshold = 1 if len(name) <= 8 else 2
        for i in range(len(words) - len(terms) + 1):
            phrase = ' '.join(words[i:i + len(terms)])
            if phrase[0] != name[0]:
                continue
            distance = typo_distance(name, phrase, threshold)
            if 0 < distance <= threshold and (best is None or distance < best):
                best = distance
    if best is not None:
        return 5 + best
    if any(contains_phrase(location, name) or contains_phrase(title, name) for name in fuzzy_aliases):
        return 7
    return None


def preference_key(trip, property_type, capacity, amenities, price):
    """Rank explicit preferences using listing attributes only."""
    if trip == 'family':
        return (-int(capacity >= 3), -int('Kitchen' in amenities), -int('Parking' in amenities))
    if trip == 'work':
        return (-int('Free WiFi' in amenities), -int('Air Conditioning' in amenities))
    if trip == 'budget':
        return (price,)
    if trip == 'quiet':
        return (-int(property_type in ('homestay', 'resort')), -int('Balcony' in amenities))
    return ()


def ranked_rooms(rows, aliases, fuzzy_aliases, origin, filters, page):
    """Stream narrow listing rows and retain only as many matches as the page needs."""
    matches = [0, 0]
    max_results = page * PAGE_SIZE
    required = set(filters['amenities'])

    def candidates():
        for row in rows:
            amenities = {item for item in row.amenities if isinstance(item, str)} if isinstance(row.amenities, list) else set()
            if not required <= amenities or not math.isfinite(row.price_per_night):
                continue
            rank = match_rank(aliases, fuzzy_aliases, normalize_place(row.title), normalize_place(row.location))
            if rank is None:
                continue
            distance = None
            approximate = False
            if origin:
                coordinates = coordinate_pair(row.latitude, row.longitude)
                approximate = coordinates is None
                destination = coordinates or district_centre(row.location)
                if not destination:
                    continue
                distance = distance_km(origin, destination)
                if distance > filters['radius']:
                    continue
            fallback = int(rank >= 6)
            matches[fallback] += 1
            price = row.price_per_night
            rating = row.rating or 0
            rating_count = row.rating_count or 0
            proximity = distance if distance is not None else math.inf
            match filters['sort']:
                case 'price_asc':
                    score = (price, rank)
                case 'price_desc':
                    score = (-price, rank)
                case 'nearest' if origin:
                    score = (proximity, rank)
                case 'newest':
                    score = ()
                case 'rating':
                    score = (-rating, -rating_count, rank)
                case _:
                    preference = preference_key(filters['trip'], row.property_type, row.capacity, amenities, price)
                    score = (rank, *preference, proximity, -rating, -rating_count)
            newer = -(row.created_at.toordinal() if row.created_at else 0)
            clock = row.created_at.time() if row.created_at else None
            newer_time = -((clock.hour * 60 + clock.minute) * 60 + clock.second) if clock else 0
            micros = -clock.microsecond if clock else 0
            key = (fallback, *score, newer, newer_time, micros, -row.id)
            yield key, (row.id, round(distance) if distance is not None else None, approximate, rating, rating_count)

    best = nsmallest(max_results, candidates(), key=lambda match: match[0])
    fallback = not matches[0]
    start = (page - 1) * PAGE_SIZE
    items = [item for key, item in best if key[0] == fallback][start:max_results]
    return items, matches[int(fallback)]


def destination_suggestions(query, language):
    term = normalize_place(query)
    if len(term) < 2:
        return []
    matches = []
    for _, _, names, aliases in NORMALIZED_PLACES:
        scores = [
            0 if term == alias else 1 if alias.startswith(term) else 2
            for alias in aliases if term in alias
        ]
        if not scores:
            continue
        label = names[1 if language == 'bn' else 0]
        matches.append((min(scores), label.casefold(), {'label': label, 'value': label, 'kind': 'destination'}))
    return [item for _, _, item in sorted(matches, key=lambda match: match[:2])[:8]]
