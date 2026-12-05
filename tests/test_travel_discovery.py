from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase

from werkzeug.datastructures import MultiDict

from room_discovery import MAX_GUESTS, PROPERTY_TYPES
from travel_calendar import stay_calendar
from travel_search import (
    destination_suggestions,
    distance_km,
    district_centre,
    match_rank,
    matching_places,
    nearby_origin,
    normalize_place,
    ranked_rooms,
    search_filters,
)


def listing(id, title, location, *, amenities=None, price=2000, latitude=None, longitude=None):
    return SimpleNamespace(
        id=id, title=title, location=location, amenities=amenities or [],
        price_per_night=price, latitude=latitude, longitude=longitude,
        property_type='guesthouse', capacity=2, created_at=datetime(2026, 1, 1),
        rating=None, rating_count=None,
    )


class DiscoveryTests(TestCase):
    def filters(self, **params):
        return search_filters(MultiDict(params), PROPERTY_TYPES, MAX_GUESTS)

    def test_bilingual_aliases_rank_exact_before_typo(self):
        self.assertEqual(
            match_rank(*matching_places('কক্সবাজার'), normalize_place('Sea View'), normalize_place("Cox’s Bazar")),
            0,
        )
        self.assertIsNotNone(match_rank(*matching_places('Sylht'), 'garden stay', 'sylhet'))
        self.assertGreaterEqual(match_rank(*matching_places('Comila'), 'tea stay', 'কুমিল্লা'), 6)
        self.assertIsNone(match_rank(*matching_places('Sylhet'), 'city studio', 'khulna'))
        self.assertTrue(any('সিলেট' in item['label'] for item in destination_suggestions('syl', 'bn')))

    def test_work_preference_boosts_listings_with_wifi(self):
        rows = [
            listing(1, 'Tea Gardens', 'Sylhet', amenities=['Free WiFi']),
            listing(2, 'Forest Lodge', 'Sylhet', amenities=['Kitchen']),
        ]
        matches, total = ranked_rooms(rows, *matching_places('Sylhet'), None, self.filters(trip='work'), 1)
        self.assertEqual([room_id for room_id, *_ in matches], [1, 2])
        self.assertEqual(total, 2)

    def test_proximity_respects_radius_and_labels_district_estimates(self):
        centre = district_centre('Sylhet, Bangladesh')
        self.assertIsNotNone(centre)
        origin = nearby_origin(*centre)
        rows = [
            listing(1, 'Town guesthouse', 'Sylhet'),
            listing(2, 'Pin stay', 'Unmapped area', latitude=origin[0], longitude=origin[1]),
            listing(3, 'Far from Sylhet', 'Dhaka'),
        ]
        matches, total = ranked_rooms(rows, (), (), origin, self.filters(radius='25', sort='nearest'), 1)
        self.assertEqual(total, 2)
        self.assertEqual([room_id for room_id, *_ in matches], [2, 1])
        self.assertFalse(matches[0][2])
        self.assertTrue(matches[1][2])
        self.assertAlmostEqual(distance_km(origin, origin), 0)

    def test_calendar_uses_checkout_as_exclusive_end_and_escapes_text(self):
        result = stay_calendar(2, '2026-12-10', '2026-12-12', 'Stay, Tea Garden\nনিরিবিলি', 'Sylhet; Bangladesh')
        self.assertIn('DTSTART;VALUE=DATE:20261210\r\n', result)
        self.assertIn('DTEND;VALUE=DATE:20261212\r\n', result)
        self.assertIn(r'SUMMARY:Stay\, Tea Garden\nনিরিবিলি', result)
        self.assertIn(r'LOCATION:Sylhet\; Bangladesh', result)
