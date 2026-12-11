# TRMNL-MNR-PLUGIN 

This [TRMNL](https://usetrmnl.com/) plugin displays upcoming Metro-North Railroad (MNR) and NJ Transit (NJT) departures on e-ink displays. Its Flask API reads **static GTFS** schedules for both agencies and adds **GTFS-Realtime** status for Metro-North when available. NJ Transit results are schedule-only; they do not include live status or track assignments.

## Server Side

- Search for upcoming trips by **origin** and **destination**
- Real-time status for Metro-North departures and arrivals
- GTFS static + real-time data integration
- CLI utility and Flask API
- Docker-ready deployment

## Plugin Integration

Choose **Metro-North Railroad** (the default) or **NJ Transit** in the **Agency** setting, then enter the origin and destination station names as listed in that agency's GTFS feed (case-insensitive). For NJ Transit, try `Newark Penn Station` to `New York Penn Station`. The plugin labels NJ Transit rows **Scheduled**.


## 📦 Installation

```bash
git clone https://github.com/yourusername/mnr-trip-finder.git
cd mnr-trip-finder
pip install -r requirements.txt
```

## 🐳 Docker

Build and run using Docker:

```bash
docker build -t mnr-finder .
docker run -p 5000:5000 mnr-finder
```

## 🧪 Usage (Command Line)

You can run the trip finder as a script:

```bash
python server/mnr_trip_finder.py
```

## 🌐 Usage (Flask API)

Start the API server:

```bash
python server/mnr_trip_finder_api.py
```

Query NJ Transit:

```bash
curl -fsSG http://localhost:8080/find-trips --data-urlencode agency=njt --data-urlencode 'origin=Newark Penn Station' --data-urlencode 'destination=New York Penn Station'
```

Use `agency=mnr` or omit `agency` for Metro-North. The existing `/find-mnr-trips` endpoint still works. Both endpoints accept an optional `date` in `YYYY-MM-DD` format and return a JSON object with a `trips` array. For NJ Transit, `departure_status` and `arrival_status` are `null`.

Upcoming departures use the New York date and time, including trains still to depart from the previous day's service. A `date` other than today selects that GTFS service day, which can include departures after midnight.

## Tests

```bash
python -m unittest discover -s tests -v
```


## 🗃️ Data Sources

- **GTFS Static**: [Metro-North Google Transit Feed](http://web.mta.info/developers/data/mnr/google_transit.zip)
- **GTFS Realtime**: [MTA Realtime Feed](https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/mnr%2Fgtfs-mnr)
- **NJ Transit static GTFS**: [NJ Transit Rail Feed](https://raildata.njtransit.com/api/GTFSRT/getGTFS)



