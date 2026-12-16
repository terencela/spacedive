"""Listing picks: a mileage limit is not a price cap."""
from spacedive.brain import recommend

CARS = [{"title": "VW Golf", "price": 18000, "year": 2019}, {"title": "VW Golf", "price": 9000, "year": 2015}]


def test_mileage_is_not_a_price_cap():
    assert recommend.filter_constraints("a VW Golf under 100,000 km", CARS) == CARS
    assert recommend.filter_constraints("a VW Golf under 60,000 miles", CARS) == CARS


def test_price_cap_still_works():
    assert recommend.filter_constraints("a VW Golf under $10,000", CARS) == [CARS[1]]
    assert recommend.filter_constraints("a VW Golf under 20,000 with less than 100,000 km", CARS) == CARS
    assert recommend.filter_constraints("max price 15,000, under 100,000 km", CARS) == [CARS[1]]
