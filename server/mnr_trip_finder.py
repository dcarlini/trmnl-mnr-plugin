import csv
import json
import zipfile
import requests
import os
import threading
from io import BytesIO
from datetime import datetime, time, timedelta
from collections import defaultdict
from google.transit import gtfs_realtime_pb2
from zoneinfo import ZoneInfo

GTFS_STATIC_URL = "http://web.mta.info/developers/data/mnr/google_transit.zip"
GTFS_REALTIME_URL = "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/mnr%2Fgtfs-mnr"
NJT_STATIC_URL = "https://raildata.njtransit.com/api/GTFSRT/getGTFS"
TZ = ZoneInfo("America/New_York")

class MNR_Trip_Finder:
    def __init__(self, use_local_path=None, use_realtime=False, *,
                 static_url=GTFS_STATIC_URL, realtime_url=GTFS_REALTIME_URL):
        self.gtfs_data = {}
        self.use_realtime = use_realtime
        self.static_url = static_url
        self.realtime_url = realtime_url
        self._gtfs_lock = threading.Lock()
        self._update_gtfs_data(use_local_path)
        self._gtfs_thread = threading.Thread(target=lambda: self._periodic_update_gtfs(use_local_path), daemon=True)
        self._gtfs_thread.start()

    def _update_gtfs_data(self, use_local_path=None):
        with self._gtfs_lock:
            self.gtfs_data = self.download_and_extract(use_local_path)

    def _periodic_update_gtfs(self, use_local_path):
        while True:
            threading.Event().wait(7 * 24 * 60 * 60)  # Sleep for 1 week
            self._update_gtfs_data(use_local_path)

    def download_and_extract(self, use_local_path=None):
        required_files = ["stops.txt", "trips.txt", "stop_times.txt", "calendar_dates.txt"]
        optional_files = ["calendar.txt"]
        files = {}

        if use_local_path and os.path.isfile(use_local_path):
            zip_source = open(use_local_path, "rb")
        else:
            response = requests.get(self.static_url, timeout=30)
            response.raise_for_status()
            zip_source = BytesIO(response.content)

        with zipfile.ZipFile(zip_source) as z:
            names = set(z.namelist())
            missing_files = [name for name in required_files if name not in names]
            if missing_files:
                raise ValueError(f"GTFS archive missing required file(s): {', '.join(missing_files)}")

            for name in required_files:
                with z.open(name) as f:
                    files[name] = list(csv.DictReader(f.read().decode("utf-8").splitlines()))
            for name in optional_files:
                if name in names:
                    with z.open(name) as f:
                        files[name] = list(csv.DictReader(f.read().decode("utf-8").splitlines()))
                else:
                    files[name] = []

        if use_local_path:
            zip_source.close()

        return files

    def get_trip_updates(self):
        response = requests.get(self.realtime_url)
        response.raise_for_status()

        feed = gtfs_realtime_pb2.FeedMessage()
        feed.ParseFromString(response.content)

        updates = {}
        for entity in feed.entity:
            if not entity.HasField("trip_update"):
                continue

            trip_id = entity.trip_update.trip.trip_id
            start_date = entity.trip_update.trip.start_date
            entry_id = entity.id

            for stop_time_update in entity.trip_update.stop_time_update:
                stop_id = stop_time_update.stop_id

                # Determine delay status early
                has_dep_delay = stop_time_update.HasField("departure") and stop_time_update.departure.HasField("delay")
                delay_seconds = stop_time_update.departure.delay if has_dep_delay else None

                if has_dep_delay and delay_seconds == 0:
                    status = "On Time"
                elif has_dep_delay:
                    status = f"Delayed {int(delay_seconds // 60)} min(s)"
                else:
                    status = "On Time"

                # Optional arrival and departure times
                arrival = stop_time_update.arrival.time if stop_time_update.HasField("arrival") and stop_time_update.arrival.HasField("time") else None
                departure = stop_time_update.departure.time if stop_time_update.HasField("departure") and stop_time_update.departure.HasField("time") else None

                updates[(entry_id, stop_id, start_date)] = {
                    "trip_id": trip_id,
                    "stop_id": stop_id,
                    # "arrival_time": datetime.fromtimestamp(arrival).strftime("%I:%M %p") if arrival else None,
                    # "departure_time": datetime.fromtimestamp(departure).strftime("%I:%M %p") if departure else None,
                    # "arrival_delay": stop_time_update.arrival.delay if stop_time_update.HasField("arrival") and stop_time_update.arrival.HasField("delay") else None,
                    # "departure_delay": delay_seconds,
                    "status": status,
                }

        return updates
    
    def parse_gtfs_time(self, t_str, service_date):
        hours, minutes, seconds = map(int, t_str.split(":"))
        return datetime.combine(service_date, time.min, TZ) + timedelta(
            hours=hours, minutes=minutes, seconds=seconds)

    def build_lookup_tables(self):
        stop_name_to_id = {}
        stop_id_to_name = {}
        for stop in self.gtfs_data["stops.txt"]:
            name = stop["stop_name"].strip().upper()
            stop_id = stop["stop_id"].strip()
            stop_name_to_id[name] = stop_id
            stop_id_to_name[stop_id] = stop["stop_name"].strip()
        return stop_name_to_id, stop_id_to_name

    def get_service_ids_for_date(self, target_date):
        day_name = target_date.strftime('%A').lower()
        valid_services = set()
        for row in self.gtfs_data["calendar.txt"]:
            start_date = datetime.strptime(row["start_date"], "%Y%m%d").date()
            end_date = datetime.strptime(row["end_date"], "%Y%m%d").date()
            if start_date <= target_date <= end_date and row.get(day_name) == "1":
                valid_services.add(row["service_id"])
        for row in self.gtfs_data["calendar_dates.txt"]:
            service_date = datetime.strptime(row["date"], "%Y%m%d").date()
            if service_date == target_date:
                if row["exception_type"] == "1":
                    valid_services.add(row["service_id"])
                elif row["exception_type"] == "2":
                    valid_services.discard(row["service_id"])
        return valid_services

    def get_realtime_updates_for_trip(self, realtime_updates, trip_short_name, trip_id,
                                      from_id, to_id, service_date, allow_undated):
        start_date = service_date.strftime("%Y%m%d")
        dates = (start_date, "") if allow_undated else (start_date,)

        def get_stop_update(stop_id):
            for date_key in dates:
                for trip_key in (trip_short_name, trip_id):
                    update = realtime_updates.get((trip_key, stop_id, date_key))
                    if update is not None:
                        return update

        dep_update = get_stop_update(from_id)
        arr_update = get_stop_update(to_id)

        # updated_departure_time = safe_format(dep_update["departure_time"]) if dep_update else None
        # updated_arrival_time = safe_format(arr_update["arrival_time"]) if arr_update else None

        # departure_delay = dep_update["departure_delay"] if dep_update else None
        # arrival_delay = arr_update["arrival_delay"] if arr_update else None

        # get status messages
        departure_status = dep_update["status"] if dep_update and dep_update.get("status") else None
        arrival_status = arr_update["status"] if arr_update and arr_update.get("status") else None

        return departure_status, arrival_status

    def find_trips(self, origin, destination, date_str=None):
        now = datetime.now(TZ)
        target_date = datetime.strptime(date_str, "%Y-%m-%d").date() if date_str else now.date()
        upcoming_only = target_date == now.date()

        stop_name_to_id, stop_id_to_name = self.build_lookup_tables()
        from_id = stop_name_to_id.get(origin.strip().upper())
        to_id = stop_name_to_id.get(destination.strip().upper())
        if not from_id or not to_id:
            raise ValueError("Invalid station names.")

        service_dates = [target_date]
        if upcoming_only:
            service_dates.append(target_date - timedelta(days=1))
        dates_by_service = defaultdict(list)
        for service_date in service_dates:
            for service_id in self.get_service_ids_for_date(service_date):
                dates_by_service[service_id].append(service_date)

        trip_stops = defaultdict(list)
        for entry in self.gtfs_data["stop_times.txt"]:
            trip_stops[entry["trip_id"]].append(entry)

        trip_service = {t["trip_id"]: t["service_id"] for t in self.gtfs_data["trips.txt"]}
        trip_short_name_map = {t["trip_id"]: t.get("trip_short_name", "") for t in self.gtfs_data["trips.txt"]}
        upcoming_trips = []
        realtime_updates = {}
        if self.use_realtime and self.realtime_url:
            try:
                realtime_updates = self.get_trip_updates()
            except Exception as e:
                print(f"Warning: failed to fetch real-time updates: {e}")

        for trip_id, stops in trip_stops.items():
            trip_dates = dates_by_service.get(trip_service.get(trip_id))
            if not trip_dates:
                continue

            stops_sorted = sorted(stops, key=lambda x: int(x["stop_sequence"]))
            stop_ids = [s["stop_id"] for s in stops_sorted]

            if from_id in stop_ids and to_id in stop_ids and stop_ids.index(from_id) < stop_ids.index(to_id):
                from_stop = next(s for s in stops_sorted if s["stop_id"] == from_id)
                to_stop = next(s for s in stops_sorted if s["stop_id"] == to_id)
                if from_stop.get("pickup_type") == "1" or to_stop.get("drop_off_type") == "1":
                    continue

                track = from_stop.get("stop_headsign", "") or from_stop.get("track", "") or "N/A"
                trip_short_name = trip_short_name_map.get(trip_id, "")

                last_stop = stop_id_to_name.get(stops_sorted[-1]["stop_id"], stops_sorted[-1]["stop_id"])
                allow_undated = True
                for service_date in sorted(trip_dates):
                    dep_time_dt = self.parse_gtfs_time(from_stop["departure_time"], service_date)
                    if upcoming_only and dep_time_dt <= now:
                        continue

                    departure_status, arrival_status = self.get_realtime_updates_for_trip(
                        realtime_updates, trip_short_name, trip_id, from_id, to_id, service_date, allow_undated)
                    allow_undated = False

                    arr_time_dt = self.parse_gtfs_time(to_stop["arrival_time"], service_date)
                    if arr_time_dt < dep_time_dt:
                        arr_time_dt += timedelta(days=1)

                    upcoming_trips.append({
                        "trip_short_name": trip_short_name,
                        "origin": origin,
                        "destination": destination,
                        "trip_id": trip_id,
                        "raw_departure_time": dep_time_dt,
                        "scheduled_departure_time": dep_time_dt.strftime("%I:%M %p"),
                        # "updated_departure_time": updated_departure_time,
                        "scheduled_arrival_time": arr_time_dt.strftime("%I:%M %p"),
                        # "updated_arrival_time": updated_arrival_time,
                        # "departure_delay": departure_delay,
                        # "arrival_delay": arrival_delay,
                        "departure_status": departure_status,
                        "arrival_status": arrival_status,
                        "duration_minutes": int((arr_time_dt - dep_time_dt).total_seconds() // 60),
                        "track": track,
                        # "stops": [stop_id_to_name.get(s["stop_id"], s["stop_id"]) for s in stops_sorted],
                        "stop_count": stop_ids.index(to_id) - stop_ids.index(from_id) + 1,
                        "last_stop": last_stop
                    })

        return sorted(upcoming_trips, key=lambda x: x["raw_departure_time"])[:10]


if __name__ == "__main__":
    use_realtime = True
    output_format = "text"
    origin = "Stamford"
    destination = "Grand Central"

    finder = MNR_Trip_Finder(use_realtime=use_realtime)
    trips = finder.find_trips(origin, destination)

    if output_format == "json":
        print(json.dumps(trips, indent=2))
    else:
        for trip in trips:
            print(f"{trip['scheduled_departure_time']} - {trip['scheduled_arrival_time']} | {trip['origin']} -> {trip['destination']}  | Track: {trip['track']} | Duration: {trip['duration_minutes']} min | Stops: {trip['stop_count']} | Last Stop: {trip['last_stop']}  | Dep Status: {trip['departure_status']} | Arr Status: {trip['arrival_status']}\n")
