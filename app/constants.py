"""Fixed values taken from the FPGA Cloud master brief.

These are deliberately not environment-configurable: they are part of the shared
contract with the ESP32 and frontend teams.
"""

APP_NAME = "FPGA Cloud Backend"
APP_VERSION = "0.1.0"
API_VERSION = "v1"

# Master brief, section 5: heartbeat every 30 s; online if last heartbeat <= 90 s ago.
HEARTBEAT_INTERVAL_SECONDS = 30
ONLINE_THRESHOLD_SECONDS = 90

DB_SCHEMA = "fpga_cloud"
EXPECTED_SCHEMA_VERSION = "001_init"
