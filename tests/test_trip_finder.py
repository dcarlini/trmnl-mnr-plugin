import importlib
import io
import sys
import unittest
import zipfile
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import mnr_trip_finder as finder


def schedule_zip(origin, destination, **overrides):
    files = {
        "stops.txt": f"stop_id,stop_name\n1,{origin}\n2,{destination}\n",
        "trips.txt": "trip_id,service_id,trip_short_name\ntrip,weekend,123\n",
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "trip,08:00:00,08:00:00,1,1\n"
            "trip,08:25:00,08:25:00,2,2\n"
        ),
        "calendar_dates.txt": "service_id,date,exception_type\nweekend,20990103,1\n",
    }
    files.update({f"{name}.txt": content for name, content in overrides.items()})
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


def realtime_fixture(start_date=None):
    feed = finder.gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    entity = feed.entity.add(id="123")
    entity.trip_update.trip.trip_id = "trip"
    if start_date is not None:
        entity.trip_update.trip.start_date = start_date
    stop = entity.trip_update.stop_time_update.add(stop_id="1")
    stop.departure.delay = 300
    return feed.SerializeToString()


class TestTripFinder(unittest.TestCase):
    def setUp(self):
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch.object(finder.threading.Thread, "start"))
        self.http_get = mocks.enter_context(patch.object(finder.requests, "get"))

    def test_schedule_only_uses_configured_njt_url_and_service_date(self):
        self.http_get.return_value = Mock(content=schedule_zip("Newark Penn Station", "New York Penn Station"))
        service = finder.MNR_Trip_Finder(static_url=finder.NJT_STATIC_URL, realtime_url=None)
        trips = service.find_trips("newark penn station", "NEW YORK PENN STATION", "2099-01-03")

        self.assertEqual(len(trips), 1)
        self.assertEqual(trips[0]["scheduled_departure_time"], "08:00 AM")
        self.assertEqual(trips[0]["duration_minutes"], 25)
        self.assertIsNone(trips[0]["departure_status"])
        self.assertEqual(service.find_trips("Newark Penn Station", "New York Penn Station", "2099-01-04"), [])
        self.http_get.assert_called_once_with(finder.NJT_STATIC_URL, timeout=30)

    def test_configured_realtime_url_supplies_status(self):
        self.http_get.side_effect = [
            Mock(content=schedule_zip("Stamford", "Grand Central")),
            Mock(content=realtime_fixture()),
        ]
        realtime_url = "https://example.test/realtime"
        service = finder.MNR_Trip_Finder(use_realtime=True, realtime_url=realtime_url)
        trips = service.find_trips("Stamford", "Grand Central", "2099-01-03")

        self.assertEqual(trips[0]["departure_status"], "Delayed 5 min(s)")
        self.assertEqual(self.http_get.call_args_list[0].args, (finder.GTFS_STATIC_URL,))
        self.http_get.assert_called_with(realtime_url)

    def test_realtime_delay_only_applies_to_one_service_day(self):
        schedule = schedule_zip(
            "Stamford", "Grand Central",
            calendar_dates="service_id,date,exception_type\nweekend,20990103,1\nweekend,20990104,1\n",
            stop_times=(
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "trip,24:30:00,24:30:00,1,1\n"
                "trip,24:59:00,24:59:00,2,2\n"
            ),
        )
        delayed = "Delayed 5 min(s)"
        for start_date, expected in (
            ("20990103", [delayed, None]),
            ("20990104", [None, delayed]),
            ("20990102", [None, None]),
            (None, [delayed, None]),
        ):
            with self.subTest(start_date=start_date):
                self.http_get.side_effect = [Mock(content=schedule), Mock(content=realtime_fixture(start_date))]
                service = finder.MNR_Trip_Finder(use_realtime=True)
                with patch.object(finder, "datetime", wraps=datetime) as clock:
                    clock.now.return_value = datetime(2099, 1, 4, 0, 5, tzinfo=finder.TZ)
                    trips = service.find_trips("Stamford", "Grand Central")

                self.assertEqual([t["raw_departure_time"].day for t in trips], [4, 5])
                self.assertEqual([t["departure_status"] for t in trips], expected)

    def find_at(self, now, host_date, **fixture):
        self.http_get.return_value = Mock(content=schedule_zip("Origin", "Destination", **fixture))
        service = finder.MNR_Trip_Finder(static_url=finder.NJT_STATIC_URL, realtime_url=None)
        frozen_now = datetime.fromisoformat(now).replace(tzinfo=finder.TZ)
        with patch.object(finder, "datetime", wraps=datetime) as clock:
            clock.now.return_value = frozen_now
            with patch.object(finder, "date", create=True) as host_clock:
                host_clock.today.return_value = date.fromisoformat(host_date)
                return service.find_trips("Origin", "Destination")

    def test_default_service_date_stays_eastern_when_utc_date_rolls_over(self):
        trips = self.find_at(
            "2099-01-03T20:00", "2099-01-04",
            stop_times=(
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                "trip,20:31:00,20:31:00,1,1\n"
                "trip,20:55:00,20:55:00,2,2\n"
            ),
        )
        self.assertEqual([t["scheduled_departure_time"] for t in trips], ["08:31 PM"])

    def test_after_midnight_departure_appears_on_both_sides_of_midnight(self):
        for now, host_date in (("2099-01-03T23:50", "2099-01-03"), ("2099-01-04T00:05", "2099-01-04")):
            with self.subTest(now=now):
                trips = self.find_at(
                    now, host_date,
                    stop_times=(
                        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                        "trip,24:11:00,24:11:00,1,1\n"
                        "trip,24:35:00,24:35:00,2,2\n"
                    ),
                )
                self.assertEqual([t["scheduled_departure_time"] for t in trips], ["12:11 AM"])
                self.assertEqual(trips[0]["raw_departure_time"], datetime(2099, 1, 4, 0, 11, tzinfo=finder.TZ))
                self.assertEqual(trips[0]["duration_minutes"], 24)

    def test_prohibited_pickup_or_dropoff_is_excluded_but_blank_is_allowed(self):
        trips = self.find_at(
            "2099-01-03T07:00", "2099-01-03",
            trips=(
                "trip_id,service_id\n"
                "no_pickup,weekend\nno_dropoff,weekend\nallowed,weekend\n"
            ),
            stop_times=(
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type\n"
                "no_pickup,08:00:00,08:00:00,1,1,1,0\n"
                "no_pickup,08:25:00,08:25:00,2,2,0,0\n"
                "no_dropoff,08:30:00,08:30:00,1,1,0,0\n"
                "no_dropoff,08:55:00,08:55:00,2,2,0,1\n"
                "allowed,09:00:00,09:00:00,1,1,,1\n"
                "allowed,09:25:00,09:25:00,2,2,1,\n"
            ),
        )
        self.assertEqual([t["trip_id"] for t in trips], ["allowed"])


class TestTripAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        mnr_schedule = Mock(content=schedule_zip("Stamford", "Grand Central"))
        with patch.object(finder.requests, "get", return_value=mnr_schedule) as http_get:
            with patch.object(finder.threading.Thread, "start"):
                cls.api = importlib.import_module("mnr_trip_finder_api")
            cls.startup_calls = http_get.call_args_list

    def setUp(self):
        self.client = self.api.app.test_client()
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch.object(self.api, "njt_trip_finder", None))
        mocks.enter_context(patch.object(finder.threading.Thread, "start"))
        self.http_get = mocks.enter_context(patch.object(finder.requests, "get"))

    def test_shared_mnr_default_and_legacy_ignore_agency(self):
        self.http_get.return_value = Mock(content=realtime_fixture())
        query = {"origin": "Stamford", "destination": "Grand Central", "date": "2099-01-03"}
        default = self.client.get("/find-trips", query_string=query)
        explicit = self.client.get("/find-trips", query_string={**query, "agency": "mnr"})
        legacy = self.client.get("/find-mnr-trips", query_string={**query, "agency": "njt"})

        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json, explicit.json)
        self.assertEqual(default.json, legacy.json)
        self.assertEqual(default.json["trips"][0]["departure_status"], "Delayed 5 min(s)")
        self.assertIsNone(self.api.njt_trip_finder)

    def test_njt_initializes_lazily_and_only_fetches_static_feed(self):
        self.assertEqual(len(self.startup_calls), 1)
        self.assertEqual(self.startup_calls[0].args, (finder.GTFS_STATIC_URL,))
        self.http_get.return_value = Mock(content=schedule_zip("Newark Penn Station", "New York Penn Station"))
        query = {"agency": "njt", "origin": "Newark Penn Station", "destination": "New York Penn Station", "date": "2099-01-03"}
        response = self.client.get("/find-trips", query_string=query)
        second = self.client.get("/find-trips", query_string=query)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, second.json)
        self.assertEqual(response.json["trips"][0]["scheduled_arrival_time"], "08:25 AM")
        self.assertIsNone(response.json["trips"][0]["departure_status"])
        self.http_get.assert_called_once_with(finder.NJT_STATIC_URL, timeout=30)

    def test_invalid_agency_or_missing_stations_return_400_without_loading_njt(self):
        for query in ({"agency": "other"}, {"agency": "njt", "origin": "Newark Penn Station"}):
            with self.subTest(query=query):
                self.assertEqual(self.client.get("/find-trips", query_string=query).status_code, 400)
        self.http_get.assert_not_called()
