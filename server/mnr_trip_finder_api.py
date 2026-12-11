from threading import Lock

from flask import Flask, request, jsonify
from mnr_trip_finder import MNR_Trip_Finder, NJT_STATIC_URL

app = Flask(__name__)

# Initialize the trip finder with real-time updates enabled
trip_finder = MNR_Trip_Finder(use_realtime=True)
njt_trip_finder = None
njt_lock = Lock()


def get_njt_trip_finder():
    global njt_trip_finder
    with njt_lock:
        if njt_trip_finder is None:
            njt_trip_finder = MNR_Trip_Finder(static_url=NJT_STATIC_URL, realtime_url=None)
        return njt_trip_finder

@app.route("/")
def home():
    return "Welcome to the Trip Finder API. Use /find-trips with agency=mnr or agency=njt."

@app.route('/find-mnr-trips', methods=['GET'])
def get_mnr_trips():
    return get_trips_for_agency('mnr')

@app.route('/find-trips', methods=['GET'])
def get_trips():
    agency = request.args.get('agency', 'mnr').strip().lower()
    if agency not in ('mnr', 'njt'):
        return jsonify({'error': 'Agency must be mnr or njt.'}), 400
    return get_trips_for_agency(agency)


def get_trips_for_agency(agency):
    origin = request.args.get('origin')
    destination = request.args.get('destination')
    date = request.args.get('date')  # Optional: format YYYY-MM-DD

    if not origin or not destination:
        return jsonify({'error': 'Both origin and destination parameters are required.'}), 400

    try:
        finder = get_njt_trip_finder() if agency == 'njt' else trip_finder
        trips = finder.find_trips(origin, destination, date)
        return jsonify({"trips": trips})
    except ValueError as ve:
        return jsonify({'error': str(ve)}), 400
    except Exception as e:
        return jsonify({
            'error': 'Failed to retrieve trips.',
            'details': str(e)
        }), 500

if __name__ == '__main__':
    app.run(debug=False, host='0.0.0.0', port=8080)
