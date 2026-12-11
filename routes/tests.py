"""Unit and API tests for the fuel-stop route planner.

Run: python manage.py test
"""
from unittest.mock import patch

from django.test import Client, SimpleTestCase

from .services import (
    ApiError,
    cumulative_miles,
    haversine_miles,
    load_stations,
    plan_fuel_stops,
    _sample_route,
    stations_near_route,
)


def _station(route_miles, price, name="STOP"):
    return {
        "station": {"price": price, "name": name},
        "route_miles": route_miles,
        "detour_miles": 2.0,
    }


class HaversineTests(SimpleTestCase):
    def test_known_distance(self):
        d = haversine_miles(40.7128, -74.0060, 41.8781, -87.6298)
        self.assertAlmostEqual(d, 713, delta=5)

    def test_zero(self):
        self.assertEqual(haversine_miles(10, 20, 10, 20), 0.0)


class PlanFuelStopsTests(SimpleTestCase):
    def test_short_trip_needs_no_stop(self):
        self.assertEqual(plan_fuel_stops(300, [_station(100, 3.0)]), [])

    def test_one_stop_picks_cheapest_reachable(self):
        stations = [
            _station(450, 3.90, "expensive-near"),
            _station(470, 3.10, "cheapest"),
            _station(490, 3.50, "pricey-far"),
        ]
        stops = plan_fuel_stops(800, stations)
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["station"]["name"], "cheapest")
        self.assertAlmostEqual(stops[0]["gallons_purchased"], 30.0, places=2)

    def test_early_cheap_station_tops_up_to_full(self):
        stations = [
            _station(200, 2.50, "cheap-early"),
            _station(450, 3.50, "pricey-mid"),
            _station(650, 3.50, "end-leg"),
        ]
        stops = plan_fuel_stops(790, stations)
        self.assertEqual([s["station"]["name"] for s in stops], ["cheap-early", "end-leg"])
        total_cost = sum(s["gallons_purchased"] * s["station"]["price"] for s in stops)
        self.assertAlmostEqual(total_cost, 81.50, places=2)

    def test_buys_only_enough_to_reach_cheaper_station(self):
        stations = [
            _station(400, 4.00, "expensive-bridge"),
            _station(600, 2.50, "cheap-ahead"),
        ]
        stops = plan_fuel_stops(1000, stations)
        self.assertEqual(len(stops), 2)
        self.assertAlmostEqual(stops[0]["gallons_purchased"], 10.0, places=2)
        self.assertAlmostEqual(stops[1]["gallons_purchased"], 40.0, places=2)

    def test_long_trip_needs_multiple_stops(self):
        stations = [_station(m, 3.0 + (m % 7) * 0.1) for m in range(100, 2900, 100)]
        stops = plan_fuel_stops(2800, stations)
        self.assertGreaterEqual(len(stops), 5)
        positions = [0] + [s["route_miles"] for s in stops] + [2800]
        for a, b in zip(positions, positions[1:]):
            self.assertLessEqual(b - a, 500)

    def test_no_station_in_reach_raises(self):
        with self.assertRaises(ApiError):
            plan_fuel_stops(900, [_station(100, 3.0)])


class SpatialMatchingTests(SimpleTestCase):
    def test_sample_route_interpolates_long_segments(self):
        coords = [[-74.0, 40.7], [-87.6, 41.8]]
        cum = cumulative_miles(coords)
        samples = _sample_route(coords, cum, step_miles=10.0)
        self.assertGreater(len(samples), 60)

    def test_stations_near_route_and_dataset_integrity(self):
        stations = load_stations()
        self.assertGreater(len(stations), 6000)
        for st in stations:
            self.assertGreater(st["price"], 0)
            self.assertTrue(18.0 <= st["lat"] <= 72.0)
            self.assertTrue(-180.0 <= st["lon"] <= -66.0)

        coords = [[-74.006, 40.7128], [-80.0, 41.1], [-87.6298, 41.8781]]
        cum = cumulative_miles(coords)
        near = stations_near_route(_sample_route(coords, cum), 15)
        self.assertGreater(len(near), 10)
        self.assertTrue(all(s["detour_miles"] <= 15 for s in near))


class ApiViewTests(SimpleTestCase):
    def setUp(self):
        self.client = Client()

    def test_index_and_health(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)

        res = self.client.get("/api/v1/health/")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "ok")
        self.assertGreater(data["stations_loaded"], 6000)

    def test_route_validation_errors(self):
        res = self.client.post("/api/v1/route/", data="{}", content_type="application/json")
        self.assertEqual(res.status_code, 400)

        res = self.client.post("/api/v1/route/", data="not-json", content_type="application/json")
        self.assertEqual(res.status_code, 400)

        res = self.client.post(
            "/api/v1/route/",
            data='{"start": {"lat": 48.85, "lon": 2.35}, "finish": {"lat": 41.87, "lon": -87.62}}',
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("USA", res.json()["error"])

    @patch("routes.services.get_route")
    def test_route_post_with_coords_uses_single_route_call(self, mock_get_route):
        coords = [
            [-74.0060, 40.7128],
            [-77.8600, 40.7934],
            [-80.6500, 41.1000],
            [-83.5379, 41.6528],
            [-87.6298, 41.8781],
        ]
        mock_get_route.return_value = (coords, 789.0, 12.5)

        res = self.client.post(
            "/api/v1/route/",
            data='{"start": {"lat": 40.7128, "lon": -74.0060}, "finish": {"lat": 41.8781, "lon": -87.6298}}',
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        mock_get_route.assert_called_once()
        body = res.json()
        self.assertGreaterEqual(len(body["fuel_stops"]), 1)
        self.assertAlmostEqual(
            body["total_fuel_cost_usd"],
            sum(s["cost_usd"] for s in body["fuel_stops"]),
            places=2,
        )
        self.assertEqual(body["route"]["geometry"]["type"], "LineString")
