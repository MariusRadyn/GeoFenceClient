#Raspberry Pi GeoFence Client

import argparse
import json
import subprocess
from socket import socket
from unicodedata import name
import unicodedata
from xmlrpc import client
import firebase_admin
from firebase_admin import credentials, firestore
import datetime
import asyncio
from bleak import BleakScanner, BleakClient
from bleak.exc import BleakDBusError
import re
import MqttService
import MqttCredentials
import Settings as cfg
import WifiCredentials
from Settings import args
import os
import time
import threading
import uuid
from datetime import datetime, timezone
from queue import Empty
import pickle  # For binary file operations
from dataclasses import dataclass
from typing import List, Optional
#import paho.mqtt.client as mqtt


# Create Arguments
# --newcreds : Create new wifi credentials
# --wifi : ignore Ethernet Connection, Use
# --verbose : enable all PRINT_DEBUG flags
# --mqtt : enable MQTT RX/TX logging (PRINT_MQTT_COMMS)
# --config : path to geofence.conf (default ~/Secure/geofence.conf)
# Boot/service options also come from ~/Secure/geofence.conf
# parser = argparse.ArgumentParser(description="GeoFence Client")
# parser.add_argument(
#     "--wifi", 
#     action="store_true",  # This makes it a boolean flag
#     help="Ignore Ethernet LAN, use Wifi connection"
# )

# # Include wifi_parser arguments
# for action in wifi_parser._actions:
#     parser._add_action(action)

#args = parser.parse_args()

# Settings
home_dir = os.path.expanduser("~")
settingsFilePath = os.path.expanduser("~/Secure/settings.json") 
settings = {
    "ipadr": "0.0.0.0",
}
INTERFACE_ETH = "eth0"  # Use Ethernet
INTERFACE_WIFI = "wlan0" # Use WiFi
IP_ADDRESS = ''

#WiFi
WIFI_SSID = ""
WIFI_PASSWORD = ""
WIFI_WATCHDOG_INTERVAL_S = 15  # idle check when --wifi / config wifi=true
_wifi_watchdog_next = 0.0
_wifi_was_down = False

# Bluetooth
BT_NAME = ""
BT_CLIENTS = {}
SERVICE_UUID = 'f3a1c2d0-6b4e-4e9a-9f3e-8d2f1c9b7a1e'
CHAR_UUID = 'c7b2e3f4-1a5d-4c3b-8e2f-9a6b1d8c2f3a'
lstBtConnectedDevices = []
CONNECT_ADR = "address"
CONNECT_NAME =  "name"
CONNECT_STATUS =  "connected"
CONNECT_TIME =  "last_seen"
_pair_busy = False
_pair_from_device_id = ""
_pair_to_device_id = ""

# Commands
CMD_SHARED_WIFI_CREDENTIALS = "wificred" # Format: wificred:ssid>password>ipAdress>mqttUser>mqttPw

# iOT Type
IOT_TYPE_VEHICLE = "Vehicle"
IOT_TYPE_MOBILE_MACHINE = "Mobile Machine"
IOT_TYPE_STATIONARY_MACHINE = "Stationary Machine"
IOT_TYPE_WHEEL = "Distance Wheel"

# Payload Settings
JSON_WHEEL_OPERATOR = "operator"
JSON_WHEEL_SUPERVISOR = "supervisor"
JSON_WHEEL_DISTANCE = "distance"
JSON_WHEEL_LINES = "lines"  
JSON_WHEEL_TICKS = "ticks"  
JSON_SET_TIMESTAMP = "timestamp"  
JSON_USER_DOC_ID = "userDocId"  
JSON_MONITOR_DOC_ID = "monDocId"
JSON_MONITOR_DEVICE_ID = "monitorId"
JSON_IOT_TYPE = "iotType" 
JSON_IOT_NAME = "iotName"

# Firestore
TARGET_PREFIX = "iOT"
FIRE_COLLECT_CLIENTS = "clients"
FIRE_COLLECT_USERS = "users"
FIRE_COLLECT_BASE_STATIONS = "baseStations"
FIRE_COLLECT_MONITORS = "monitors"
FIRE_COLLECT_IOT_DATA = "iotData"
FIRE_COLLECT_OPERATORS = "operators"

# (Firsetore) Base IP Address
FIRE_SET_IP_ADR = "IPAdress"
FIRE_SET_IP_LAST_CON = "LastConnected"
FIRE_SET_MQTT_USER = MqttCredentials.MQTT_PAYLOAD_USER
FIRE_SET_MQTT_PW = MqttCredentials.MQTT_PAYLOAD_PW

# (Firsetore) General Settings
FIRE_SETTING_IMAGE = "image"
FIRE_SETTING_MON_TYPE = "type"
FIRE_SETTING_MON_NAME = "iotName"
FIRE_SETTING_MON_ID = "monDocId"
FIRE_SETTING_USER_DOC_ID = "userDocId"
FIRE_BASE_STATION_DOC_ID = "baseStationDocId"
FIRE_TIMESTAMP = "timestamp"
# Client-generated id; used as the Firestore document id under iotData so retries cannot duplicate rows.
FIRE_IOT_WRITE_ID = "iotWriteId"
FIRE_DOC_ID = "docId"

# (Firsetore) Distance Wheel
FIRE_WHEEL_OPERATOR = "operator"
FIRE_WHEEL_OPERATOR_DOC_ID = "operatorDocId"
FIRE_WHEEL_SUPERVISOR = "supervisor"
FIRE_WHEEL_SUPERVISOR_DOC_ID = "supervisorDocId"
FIRE_WHEEL_DISTANCE = "distance"
FIRE_WHEEL_LINES = "lines"
FIRE_WHEEL_TICKS = "ticks"
FIRE_WHEEL_LAST_LOG_TIMESTAMP = "lastLogTimestamp"


# (Firsetore) Operators
FIRE_OPERATOR_VERSION = "operatorsVer"
FIRE_OPERATOR_NAME = "name"
FIRE_OPERATOR_SURNAME = "surname"
FIRE_OPERATOR_ACCESS_LEVEL = "accessLevel"
FIRE_OPERATOR_TAG_ID = "tagId"


# (Firsetore) Monitors
FIRE_MONITOR_NAME = "name"
FIRE_MONITOR_IMAGE_URL = "imageURL"
FIRE_MONITOR_IMAGE_FILENAME = "imageFilename"
FIRE_MONITOR_ID = "monitorId"
FIRE_MONITOR_BT_NAME = "bluetoothDeviceName"
FIRE_MONITOR_BT_MAC = "bluetoothMAC"
FIRE_MONITOR_MARKED_FOR_DELETE = "markedToDelete"

_shoesh_last_sent: dict = {}  # ble_name -> monotonic time
_SHOESH_COOLDOWN_S = 60
# Last BLE pair-state per IoT (PAIRING / WIFI_OK / IDLE) — log only on change
_ble_last_state: dict = {}
# Serialize BlueZ scan/connect (bt_discover + #DISCOVER race → "not connected")
_ble_adapter_lock: asyncio.Lock | None = None
_ble_discover_paused = False  # True while #DISCOVER owns the adapter
_BT_CONNECT_RETRIES = 3
_BT_CONNECT_TIMEOUT_S = 20.0
_BT_CONNECT_GAP_S = 1.5


# Coalesce rapid operatorsVer bumps (Firestore+fire_apply) into one NEW_DATA.
_NEW_DATA_DEBOUNCE_S = 1.5
_new_operator_data_since = 0.0  # monotonic when flag first set this burst
# Skip re-sending the same operatorsVer to the same IoT (double SYNC / double NEW_DATA).
_ops_last_pushed: dict = {}  # device_id -> operatorsVer str
_OPS_PUSH_DEDUP_S = 60.0
_ops_last_pushed_at: dict = {}  # device_id -> monotonic

# Lock guards the on-disk offline queue against concurrent access.
# Today only the main loop writes to it, but firestore listeners run on
# their own thread, so cheap insurance.
_iot_queue_lock = threading.Lock()

@dataclass
class MONITOR_DATA:
    mon_doc_id: str = ""
    mon_device_id: str = ""
    mon_name: str = ""
    image_url: str = ""
    image_filename: str = ""
    mon_: str = ""
    mon_type: str = ""
    base_station_doc_id: str = ""
    bt_name: str = ""
    bt_mac: str = ""

MONITOR_DATA_LIST: List[MONITOR_DATA] = []
# baseStationDocId -> monitors for that base ("" = legacy users/{uid}/monitors)
_monitors_by_base: dict = {}
_base_monitor_listeners: dict = {}  # base_id -> listener
_bases_listener_ref = None
_legacy_monitors_listener_ref = None

cred = credentials.Certificate(os.path.expanduser("~/Secure/ServiceAccountKey.json"))
if not firebase_admin._apps:
    firebase_admin.initialize_app(cred)
dbFire = firestore.client()
operators_version = None
operators_version_doc_ref = None
operators_version_listener_uid = None
operators_version_file = os.path.expanduser("~/Secure/operator_version.bin")
operators_data_file = os.path.expanduser("~/Secure/operators.bin")
uid_data_file = os.path.expanduser("~/Secure/uid.bin")
iot_offline_file = os.path.expanduser("~/Secure/iot_offline_queue.bin")
_iot_list_ready = False;

monitors_listener_uid = None
monitors_doc_ref = None
new_operator_data_available = False

# Firestore write tuning (kept short so a network blip doesn't freeze the device for 60s)
FIRESTORE_WRITE_TIMEOUT = 15  # seconds, per attempt
FIRESTORE_RETRY_BACKOFF = (1, 3, 9)  # delays between attempts; len = retries after first try
FIRESTORE_OFFLINE_QUEUE_MAX = 5000  # cap so disk doesn't grow forever

# fire_sync_operator_list results
SYNC_OPS_EQUAL = "equal"   # versions match — nothing to do
SYNC_OPS_PUSH = "push"     # cloud newer — send operators to IoT
SYNC_OPS_PULL = "pull"     # IoT newer (e.g. BLE sync) — request operators from IoT


# Listeners
def on_snapshot_operator(doc_snapshot, changes, read_time):
    global operators_version

    for doc in doc_snapshot:
        data = doc.to_dict()
        current_version = data.get(FIRE_OPERATOR_VERSION)

        # First load: just store value
        if operators_version is None:
            operators_version = current_version
            printDebug(f"Firestore Operators (tags) Version: {current_version}",cfg.PRINT_DEBUG_OPERATOR)
            return

        # Only trigger if version increased (numeric — epoch ms strings)
        if current_version is not None and _operators_ver_int(current_version) > _operators_ver_int(
            operators_version
        ):
            printDebug(f"Operators (tags) Version updated: {operators_version} → {current_version}",cfg.PRINT_DEBUG_OPERATOR)

            # update stored version
            operators_version = current_version
            _mark_new_operator_data_available("firestore")
def start_operators_version_listener(uid):
    """Attach Firestore snapshot listener for operatorsVer; safe to call repeatedly (same uid no-op)."""
    global operators_version_doc_ref, operators_version_listener_uid, operators_version
    
    printDebug(f"\nStarting Operator Tags listener ...",cfg.PRINT_DEBUG_GENERAL)
    
    if uid is None:
        printDebug("\nCloud listener not started: No UID. (Connect Android to BASE).",cfg.PRINT_DEBUG_ERROR)
        return False
    uid = str(uid).strip()
    if len(uid) < 28:
        printDebug("\nCloud listener not started: No UID. (Connect Android to BASE).",cfg.PRINT_DEBUG_ERROR)
        return False

    if operators_version_doc_ref is not None and operators_version_listener_uid == uid:
        return False

    try:
        if operators_version_doc_ref is not None:
            operators_version_doc_ref.unsubscribe()
        operators_version_doc_ref = None
        operators_version_listener_uid = None

        operators_version = None
        doc_ref = dbFire.collection(FIRE_COLLECT_USERS).document(uid)
        operators_version_doc_ref = doc_ref.on_snapshot(on_snapshot_operator)
        operators_version_listener_uid = uid
        printDebug(f"Operator Cloud listener started on: {uid}",cfg.PRINT_DEBUG_GENERAL)
        return True
    except Exception as e:
        printDebug(f"Operator listener ERROR: {e}",cfg.PRINT_DEBUG_ERROR)
        operators_version_doc_ref = None
        operators_version_listener_uid = None
        return False
def on_snapshot_monitors(doc_snapshot, changes, read_time):
    """Legacy listener for users/{uid}/monitors (pre baseStations nesting)."""
    _ingest_monitor_snapshot(doc_snapshot, base_station_doc_id="")
def _ingest_monitor_snapshot(doc_snapshot, base_station_doc_id: str):
    """Parse a monitors collection snapshot into cache for one base (or legacy)."""
    global _monitors_by_base

    mons = []
    to_delete = []  # (mon_doc_id, mon_device_id, mon_name, base_id)

    for doc in doc_snapshot:
        if not doc.exists:
            continue
        data = doc.to_dict()
        if not data:
            continue

        mon_id = doc.id
        mon_device_id = data.get(FIRE_MONITOR_ID) or ""
        mon_name = data.get(FIRE_MONITOR_NAME) or ""
        mon_image_url = data.get(FIRE_MONITOR_IMAGE_URL)
        mon_image_filename = data.get(FIRE_MONITOR_IMAGE_FILENAME)
        mon_type = data.get(FIRE_SETTING_MON_TYPE)
        mon_bt_name = data.get(FIRE_MONITOR_BT_NAME) or ""
        mon_bt_mac = data.get(FIRE_MONITOR_BT_MAC) or ""

        if data.get(FIRE_MONITOR_MARKED_FOR_DELETE) is True:
            to_delete.append((mon_id, mon_device_id, mon_name, base_station_doc_id))
            printDebug(
                f"Monitor markedForDelete: doc={mon_id} device={mon_device_id} base={base_station_doc_id}",
                cfg.PRINT_DEBUG_MONITOR,
            )
            continue

        mons.append(
            MONITOR_DATA(
                mon_doc_id=mon_id,
                mon_device_id=mon_device_id,
                mon_name=mon_name,
                image_url=mon_image_url or "",
                image_filename=mon_image_filename or "",
                mon_type=mon_type or "",
                base_station_doc_id=base_station_doc_id or "",
                bt_name=str(mon_bt_name or ""),
                bt_mac=str(mon_bt_mac or ""),
            )
        )

    _monitors_by_base[base_station_doc_id or ""] = mons
    _rebuild_monitor_list()

    for mon_id, mon_device_id, mon_name, base_id in to_delete:
        _delete_marked_monitor(
            mon_id,
            mon_device_id,
            mon_name,
            base_station_doc_id=base_id,
        )
def _make_base_monitors_handler(base_id: str):
    def handler(doc_snapshot, changes, read_time):
        _ingest_monitor_snapshot(doc_snapshot, base_station_doc_id=base_id)
    return handler
def on_snapshot_base_stations(doc_snapshot, changes, read_time):
    """Keep a monitors listener attached for each baseStations/{baseId}."""
    global _base_monitor_listeners

    uid = monitors_listener_uid
    if not uid:
        return

    live_ids = set()
    for doc in doc_snapshot:
        if doc.exists:
            live_ids.add(doc.id)

    # Drop listeners for removed bases
    for base_id in list(_base_monitor_listeners.keys()):
        if base_id not in live_ids:
            try:
                _base_monitor_listeners[base_id].unsubscribe()
            except Exception:
                pass
            _base_monitor_listeners.pop(base_id, None)
            _monitors_by_base.pop(base_id, None)

    # Attach listeners for new bases
    for base_id in live_ids:
        if base_id in _base_monitor_listeners:
            continue
        try:
            ref = (
                dbFire.collection(FIRE_COLLECT_USERS)
                .document(uid)
                .collection(FIRE_COLLECT_BASE_STATIONS)
                .document(base_id)
                .collection(FIRE_COLLECT_MONITORS)
            )
            _base_monitor_listeners[base_id] = ref.on_snapshot(
                _make_base_monitors_handler(base_id)
            )
            printDebug(
                f"Monitors listener attached for base={base_id}",
                cfg.PRINT_DEBUG_GENERAL,
            )
        except Exception as e:
            printDebug(
                f"ERROR: monitors listener for base={base_id}: {e}",
                cfg.PRINT_DEBUG_ERROR,
            )

    _rebuild_monitor_list()
def start_monitors_listener(uid):
    """Listen to baseStations/*/monitors (+ legacy users/*/monitors)."""
    global MONITOR_DATA_LIST, monitors_doc_ref, monitors_listener_uid
    global _bases_listener_ref, _legacy_monitors_listener_ref
    global _base_monitor_listeners, _monitors_by_base

    if uid is None:
        printDebug("Cloud monitors listener not started: No UID. (Connect Android to BASE).", cfg.PRINT_DEBUG_ERROR)
        return False
    uid = str(uid).strip()
    if len(uid) < 28:
        printDebug(f"Cloud monitors listener not started: UID too short ({len(uid)} chars). Connect Android to BASE.", cfg.PRINT_DEBUG_ERROR)
        return False

    if monitors_doc_ref is not None and monitors_listener_uid == uid:
        printDebug(f"Monitors listener already running for uid={uid}", cfg.PRINT_DEBUG_GENERAL)
        return False

    try:
        # Tear down previous listeners
        if _bases_listener_ref is not None:
            try:
                _bases_listener_ref.unsubscribe()
            except Exception:
                pass
        if _legacy_monitors_listener_ref is not None:
            try:
                _legacy_monitors_listener_ref.unsubscribe()
            except Exception:
                pass
        for listener in _base_monitor_listeners.values():
            try:
                listener.unsubscribe()
            except Exception:
                pass

        _bases_listener_ref = None
        _legacy_monitors_listener_ref = None
        _base_monitor_listeners = {}
        _monitors_by_base = {}
        monitors_doc_ref = None
        monitors_listener_uid = None
        MONITOR_DATA_LIST = []

        monitors_listener_uid = uid

        # Nested path: users/{uid}/baseStations
        bases_ref = (
            dbFire.collection(FIRE_COLLECT_USERS)
            .document(uid)
            .collection(FIRE_COLLECT_BASE_STATIONS)
        )
        _bases_listener_ref = bases_ref.on_snapshot(on_snapshot_base_stations)
        # Keep a non-None marker so "already running" checks still work.
        monitors_doc_ref = _bases_listener_ref

        # Legacy flat path: users/{uid}/monitors (migration leftover / offline queue)
        legacy_ref = (
            dbFire.collection(FIRE_COLLECT_USERS)
            .document(uid)
            .collection(FIRE_COLLECT_MONITORS)
        )
        _legacy_monitors_listener_ref = legacy_ref.on_snapshot(on_snapshot_monitors)

        printDebug(f"Monitors Cloud listener started on: {uid}", cfg.PRINT_DEBUG_GENERAL)
        return True

    except Exception as e:
        printDebug(f"Monitors listener ERROR: {e}", cfg.PRINT_DEBUG_ERROR)
        monitors_doc_ref = None
        monitors_listener_uid = None
        return False

# Methods
def _resolve_uid_from_payload(payload) -> str:
    """Accept userId or userDocId from Android CONNECT_BASE payload."""
    if not isinstance(payload, dict):
        if isinstance(payload, str) and payload.strip():
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                return ""
        else:
            return ""
    uid = (
        payload.get(MqttService.MQTT_SETTING_USER_ID)
        or payload.get(JSON_USER_DOC_ID)
        or payload.get(FIRE_SETTING_USER_DOC_ID)
        or ""
    )
    return str(uid).strip()
def _delete_marked_monitor(
    mon_doc_id: str,
    mon_device_id: str = "",
    mon_name: str = "",
    base_station_doc_id: str = "",
):
    """Remove from paired list, then delete the Firestore monitor document."""
    uid = monitors_listener_uid
    if not uid:
        printDebug("ERROR: cannot delete monitor — no monitors listener uid", cfg.PRINT_DEBUG_ERROR)
        return

    printDebug(
        f"Removing Firestore monitor: device_id={mon_device_id!r} name={mon_name!r}",
        cfg.PRINT_DEBUG_MONITOR,
    )

    try:
        if base_station_doc_id:
            dbFire.collection(FIRE_COLLECT_USERS).document(uid) \
                .collection(FIRE_COLLECT_BASE_STATIONS).document(base_station_doc_id) \
                .collection(FIRE_COLLECT_MONITORS).document(mon_doc_id) \
                .delete()
        else:
            dbFire.collection(FIRE_COLLECT_USERS).document(uid) \
                .collection(FIRE_COLLECT_MONITORS).document(mon_doc_id) \
                .delete()
        printDebug(f"Deleted Firestore monitor: {mon_doc_id}", cfg.PRINT_DEBUG_FIRESTORE)
    except Exception as e:
        printDebug(f"ERROR: delete monitor {mon_doc_id}: {e}", cfg.PRINT_DEBUG_ERROR)
def get_monitor_data_by_device_id(iot_device_id: str) -> Optional[MONITOR_DATA]:
    """Return the monitor whose mon_device_id matches the IoT device id, or None."""
    if not iot_device_id:
        return None
    device_id = str(iot_device_id).strip()
    if not device_id:
        return None
    for mon in MONITOR_DATA_LIST:
        if mon.mon_device_id == device_id:
            return mon
    return None
def get_monitor_data_by_name(iot_name: str) -> Optional[MONITOR_DATA]:
    """Return the monitor whose mon_name matches (e.g. BLE / MQTT from id)."""
    name = (iot_name or "").strip()
    if not name:
        return None
    for mon in MONITOR_DATA_LIST:
        if (mon.mon_name or "").strip() == name:
            return mon
    return None
def resolve_monitor(payload_monitor_id: str = "", mqtt_from_id: str = "") -> Optional[MONITOR_DATA]:
    """Find monitor by payload monitorId, then MQTT from id (device id or name)."""
    for key in (payload_monitor_id, mqtt_from_id):
        key = (key or "").strip()
        if not key:
            continue
        mon = get_monitor_data_by_device_id(key)
        if mon:
            return mon
        mon = get_monitor_data_by_name(key)
        if mon:
            return mon
        for m in MONITOR_DATA_LIST:
            if (m.mon_doc_id or "").strip() == key:
                return m
    return None
def _normalize_ssid(ssid: str | None) -> str:
    """Normalize SSID for reliable comparison (escapes, invisible chars, BOM)."""
    if not ssid:
        return ""

    s = str(ssid)
    # Multi-line nmcli/iw dumps must NOT be joined — that concatenates duplicate SSIDs
    if "\n" in s or "\r" in s:
        for part in s.replace("\r", "\n").split("\n"):
            part = part.strip()
            if part:
                s = part
                break
        else:
            return ""
    s = s.replace("\x00", "")
    s = unicodedata.normalize("NFKC", s)
    # Strip BOM and zero-width / format chars (look identical when printed)
    s = s.replace("\ufeff", "").replace("\u200b", "").replace("\u200c", "")
    s = s.replace("\u200d", "")
    s = s.replace("\u00a0", " ")  # non-breaking space → normal space
    s = "".join(
        c
        for c in s
        if unicodedata.category(c) not in ("Cf", "Cc", "Zl", "Zp")
    )
    s = s.strip().strip('"').strip("'")
    # nmcli -t escapes
    s = s.replace("\\:", ":").replace("\\,", ",").replace("\\\\", "\\")
    # Collapse only edge whitespace again after unescape
    return s.strip()
def _ssid_debug(ssid: str | None) -> str:
    """Human + repr so hidden chars are visible in logs."""
    n = _normalize_ssid(ssid)
    raw = "" if ssid is None else str(ssid)
    if raw == n:
        return f"{n!r}"
    return f"normalized={n!r} raw={raw!r}"
def get_connected_wifi_ssid(ifname: str = INTERFACE_WIFI) -> str | None:
    """
    Return the single SSID the Pi is currently associated with, or None.
    Prefer active-connection queries (no scan cache). Never join multi-line scans.
    """
    def _run(argv, timeout=10):
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        except Exception:
            return None

    def _first_line(text: str | None) -> str:
        for part in (text or "").replace("\r", "\n").split("\n"):
            part = part.strip()
            if part:
                return part
        return ""

    def _split_nm_terse(line: str) -> list[str]:
        """Split nmcli -t fields; honour backslash-escaped colons."""
        parts: list[str] = []
        buf: list[str] = []
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "\\" and i + 1 < len(line):
                buf.append(line[i + 1])
                i += 2
                continue
            if ch == ":":
                parts.append("".join(buf))
                buf = []
                i += 1
                continue
            buf.append(ch)
            i += 1
        parts.append("".join(buf))
        return parts

    def _ssid_from_wifi_scan(stdout: str | None) -> str | None:
        """First IN-USE / ACTIVE row only (* or yes)."""
        for raw in (stdout or "").splitlines():
            line = raw.strip()
            if not line:
                continue
            parts = _split_nm_terse(line)
            if not parts:
                continue
            flag = parts[0].strip().lower()
            if flag not in ("*", "yes", "y"):
                continue
            ssid = _normalize_ssid(parts[1] if len(parts) > 1 else "")
            if ssid and ssid != "--":
                return ssid
        return None

    def _ssid_from_connection_name(con_name: str) -> str | None:
        con_name = (con_name or "").strip().replace("\\:", ":")
        if not con_name or con_name in ("--", ":"):
            return None
        r = _run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", con_name])
        if r and r.returncode == 0:
            ssid = _normalize_ssid(_first_line(r.stdout))
            if ssid and ssid != "--":
                return ssid
        # Pi / nmcli often names the profile after the SSID
        generic = {
            "preconfigured",
            "wired connection 1",
            "wi-fi",
            "wifi",
            "hotspot",
            "netplan-wlan0",
        }
        if con_name.lower() not in generic and not con_name.lower().startswith("wired"):
            return _normalize_ssid(con_name) or None
        return None

    def _wifi_devices() -> list[str]:
        """Prefer requested ifname, then any nmcli wifi device."""
        found = []
        r = _run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"])
        if r and r.returncode == 0:
            for line in (r.stdout or "").splitlines():
                parts = _split_nm_terse(line)
                if len(parts) < 2:
                    continue
                dev, typ = parts[0].strip(), parts[1].strip().lower()
                if typ in ("wifi", "802-11-wireless", "wl"):
                    found.append(dev)
        ordered = []
        if ifname:
            ordered.append(ifname)
        for d in found:
            if d not in ordered:
                ordered.append(d)
        return ordered or [ifname]

    # 1) Active wifi connection on device (does not need AP scan cache)
    for dev in _wifi_devices():
        r = _run(
            ["nmcli", "-t", "-f", "NAME,DEVICE,TYPE", "connection", "show", "--active"]
        )
        if r and r.returncode == 0:
            for line in (r.stdout or "").splitlines():
                parts = _split_nm_terse(line)
                if len(parts) < 3:
                    continue
                typ = parts[-1].strip().lower()
                device = parts[-2].strip()
                name = ":".join(parts[:-2]).replace("\\:", ":").strip()
                if device != dev:
                    continue
                if typ not in ("wifi", "802-11-wireless", "wireless") and "802-11" not in typ:
                    continue
                ssid = _ssid_from_connection_name(name)
                if ssid:
                    return ssid

        r = _run(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", dev])
        if r and r.returncode == 0:
            con = _first_line(r.stdout).replace("\\:", ":").strip()
            if con.lower().startswith("general.connection:"):
                con = con.split(":", 1)[1].strip()
            ssid = _ssid_from_connection_name(con)
            if ssid:
                return ssid

    # 2) Wifi scan list — first active row only (many BSSID duplicates)
    for fields in ("IN-USE,SSID", "ACTIVE,SSID", "IN-USE,SSID,ACTIVE"):
        r = _run(["nmcli", "-t", "-f", fields, "device", "wifi"])
        if r and r.returncode == 0:
            ssid = _ssid_from_wifi_scan(r.stdout)
            if ssid:
                return ssid

    # 3) iwgetid / iw / wpa_cli
    for dev in _wifi_devices():
        for cmd in (
            ["iwgetid", dev, "-r"],
            ["iwgetid", "-r"],
            ["/sbin/iwgetid", dev, "-r"],
            ["/usr/sbin/iwgetid", dev, "-r"],
        ):
            r = _run(cmd, timeout=5)
            if r and r.returncode == 0:
                ssid = _normalize_ssid(_first_line(r.stdout))
                if ssid:
                    return ssid

        for iw in ("iw", "/sbin/iw", "/usr/sbin/iw"):
            r = _run([iw, "dev", dev, "link"], timeout=5)
            if r and r.returncode == 0:
                for line in (r.stdout or "").splitlines():
                    line = line.strip()
                    if line.upper().startswith("SSID:"):
                        ssid = _normalize_ssid(line.split(":", 1)[1])
                        if ssid:
                            return ssid

        r = _run(["wpa_cli", "-i", dev, "status"], timeout=5)
        if r and r.returncode == 0:
            for line in (r.stdout or "").splitlines():
                if line.startswith("ssid="):
                    ssid = _normalize_ssid(line.split("=", 1)[1])
                    if ssid:
                        return ssid

    return None
def checkWifiConnection(quiet: bool = False):
    ssid = get_connected_wifi_ssid(INTERFACE_WIFI)
    if ssid:
        if not quiet:
            printDebug(f"WIFI Connected: {ssid}", cfg.PRINT_DEBUG_WIFI)
        return ssid
    if not quiet:
        printDebug("No WIFI Connection", cfg.PRINT_DEBUG_WIFI)
    return None
def wifi_ssids_match(saved: str | None, connected: str | None) -> bool:
    """True if both SSIDs are present and equal after normalization."""
    a = _normalize_ssid(saved)
    b = _normalize_ssid(connected)
    if not a or not b:
        return False
    if a == b:
        return True
    # Some APs / UIs differ only by trailing spaces already stripped; try casefold
    # only when NFKC forms match case-insensitively AND lengths match (rare false pos).
    if a.casefold() == b.casefold():
        return True
    return False
def wifi_link_ok() -> bool:
    """True if wlan0 has the saved SSID (when known) and a non-zero IPv4 address."""
    ssid = checkWifiConnection(quiet=True)
    ip = get_local_ip_address(INTERFACE_WIFI)
    if not ssid or not ip or ip == "0.0.0.0":
        return False
    if WIFI_SSID and not wifi_ssids_match(WIFI_SSID, ssid):
        return False
    return True
async def check_wifi_creds() -> bool:
    """
    Idle WiFi watchdog: if link is down or SSID mismatches saved creds,
    try nmcli reconnect with saved creds.
    Returns True when WiFi looks healthy.
    Logs only on state change (down once, restored once) — not every retry.
    """
    global IP_ADDRESS, WIFI_SSID, WIFI_PASSWORD, _wifi_was_down

    if not args.wifi:
        return True

    if not WIFI_SSID:
        WIFI_SSID, WIFI_PASSWORD = WifiCredentials.load_saved_credentials()

    was_down = _wifi_was_down
    current = checkWifiConnection(quiet=True)
    printDebug(
        f"My WiFi SSID '{_normalize_ssid(current)}' ",
        True,
    )

    if current and WIFI_SSID and not wifi_ssids_match(WIFI_SSID, current):
        _wifi_was_down = True
        if not was_down:
            printDebug(
                f"WiFi SSID MISMATCH: saved '{_normalize_ssid(WIFI_SSID)}' "
                f"but Pi is on '{_normalize_ssid(current)}' "
                "— reconnecting to saved network...",
                True,
            )
            printDebug(
                f"SSID compare detail: saved={_ssid_debug(WIFI_SSID)} "
                f"connected={_ssid_debug(current)}",
                True,
            )
        return False
        # Fall through to reconnect with saved credentials
    # elif wifi_link_ok():
    #     IP_ADDRESS = get_local_ip_address(INTERFACE_WIFI)
    #     if _wifi_was_down:
    #         printDebug(
    #             f"WiFi restored: WiFi SSID '{WIFI_SSID}' IP {IP_ADDRESS}",
    #             True,
    #         )
    #         try:
    #             fire_sync_ip_address(IP_ADDRESS)
    #         except Exception as e:
    #             printDebug(f"WiFi restore: fire_sync_ip_address failed: {e}", cfg.PRINT_DEBUG_ERROR)
    #         _wifi_was_down = False
    #     return True
    # else:
    #     _wifi_was_down = True
    #     if not was_down:
    #         printDebug("WiFi down — attempting reconnect ...", cfg.PRINT_DEBUG_ERROR)

    # if not WIFI_SSID:
    #     if not was_down:
    #         printDebug("No saved WiFi SSID — cannot reconnect", True)
    #     _wifi_was_down = True
    #     return False

    # announce = not was_down  # log details only on first failure / mismatch
    # ok = await asyncio.to_thread(
    #     WifiCredentials.verify_wifi_credentials,
    #     WIFI_SSID,
    #     WIFI_PASSWORD,
    #     20,
    #     INTERFACE_WIFI,
    #     not announce,  # quiet after first notice
    # )
    # if not ok:
    #     if announce:
    #         printDebug(
    #             f"WiFi reconnect failed for WiFi SSID '{WIFI_SSID}' "
    #             "(credentials wrong or network unavailable) — will retry quietly",
    #             True,
    #         )
    #     return False

    # IP_ADDRESS = get_local_ip_address(INTERFACE_WIFI)
    # connected = checkWifiConnection(quiet=True)
    # if connected and WIFI_SSID and not wifi_ssids_match(WIFI_SSID, connected):
    #     if announce:
    #         printDebug(
    #             f"WiFi SSID MISMATCH after reconnect: saved '{_normalize_ssid(WIFI_SSID)}' "
    #             f"but Pi is on '{_normalize_ssid(connected)}'",
    #             True,
    #         )
    #     return False
    # if not wifi_link_ok():
    #     if announce:
    #         printDebug("WiFi reconnect: joined but no IP yet — will retry quietly", cfg.PRINT_DEBUG_ERROR)
    #     return False

    # printDebug(f"WiFi reconnected: WiFi SSID '{WIFI_SSID}' IP {IP_ADDRESS}", True)
    # try:
    #     fire_sync_ip_address(IP_ADDRESS)
    # except Exception as e:
    #     printDebug(f"WiFi reconnect: fire_sync_ip_address failed: {e}", cfg.PRINT_DEBUG_ERROR)
    # _wifi_was_down = False
    return True
def _load_paired_iots():
    """Paired IoTs come from Firestore. Drop any leftover on-disk list."""
    printDebug("Paired IoT(s): using Firestore (no local list)", True)
    try:
        if os.path.exists(cfg.paired_iots_file):
            os.remove(cfg.paired_iots_file)
            printDebug(f"Removed leftover {cfg.paired_iots_file}", True)
    except Exception as e:
        printDebug(f"Could not remove leftover paired list: {e}", cfg.PRINT_DEBUG_ERROR)
def enter_pair_mode(seconds: int = cfg.PAIR_MODE_SECONDS):
    """Allow provisioning unknown BLE iOTs until deadline (Android started discover)."""
    cfg.pair_mode_until = time.monotonic() + max(1, int(seconds))
    printDebug(f"Pair mode ON (all unknown iOT) for {seconds}s", cfg.PRINT_DEBUG_MONITOR)
def is_pair_mode_active() -> bool:
    return time.monotonic() < cfg.pair_mode_until
def allow_iot_pair_for_ble(device_id: str = "", ble_name: str = "", seconds: int = cfg.PAIR_MODE_SECONDS):
    """IoT announced pair mode — allow BLE WiFi creds for that device only."""
    keys = []
    if device_id:
        keys.append(device_id)
    if ble_name:
        keys.append(ble_name)
    if not keys:
        return False
    for key in keys:
        cfg.allow_iot_pair(key, seconds)
    printDebug(
        f"IoT pair allowed for BLE creds: device_id={device_id!r} ble_name={ble_name!r} ({seconds}s)",
        cfg.PRINT_DEBUG_MONITOR,
    )
    return True
def add_paired_iot(ble_address: str = "", ble_name: str = "") -> bool:
    """
    No local paired file. Firestore is source of truth.
    During scan/BLE this only opens the short pair-allow window until
    the monitor document appears in Firestore.
    """
    addr = (ble_address or "").strip()
    name = (ble_name or "").strip()
    if not addr and not name:
        return False
    if cfg.is_iot_paired(ble_address=addr, ble_name=name):
        return True
    if addr:
        cfg.allow_iot_pair(addr, cfg.PAIR_MODE_SECONDS)
    if name:
        cfg.allow_iot_pair(name, cfg.PAIR_MODE_SECONDS)
    printDebug(
        f"Pair allow until Firestore: name={name!r} addr={addr!r}",
        cfg.PRINT_DEBUG_MONITOR,
    )
    return True
def _norm_iot_id(value: str = "") -> str:
    return (value or "").replace("\x00", "").strip().upper()
def _mac_alnum(value: str = "") -> str:
    return "".join(c for c in _norm_iot_id(value) if c.isalnum())
def find_paired_iot_address(ble_name: str = "", ble_address: str = "") -> str:
    """BLE MAC from currently connected devices (no local paired file)."""
    want_n = _norm_iot_id(ble_name)
    want_a = _norm_iot_id(ble_address)
    if not want_n and not want_a:
        return ""
    for entry in list(lstBtConnectedDevices):
        en = _norm_iot_id(entry.get(CONNECT_NAME) or "")
        ea = (entry.get(CONNECT_ADR) or "").strip()
        ea_n = _norm_iot_id(ea)
        if want_n and en == want_n:
            return ea
        if want_a and (ea_n == want_a or _mac_alnum(ea_n) == _mac_alnum(want_a)):
            return ea
    for addr in list(BT_CLIENTS.keys()):
        if want_a and (_norm_iot_id(addr) == want_a or _mac_alnum(addr) == _mac_alnum(want_a)):
            return addr
    return ""
def remove_paired_iot(ble_address: str = "", ble_name: str = "") -> bool:
    """Unpair is Firestore (app delete / markedToDelete). Clear BLE pair-allow only."""
    cfg.clear_iot_pair(ble_address=ble_address, ble_name=ble_name)
    return True
def remove_paired_iot_by_any_id(token: str = "") -> bool:
    token = (token or "").replace("\x00", "").strip()
    if not token:
        return False
    cfg.clear_iot_pair(device_key=token, ble_name=token, ble_address=token)
    cfg.clear_iot_mqtt_pending(device_key=token, ble_name=token, ble_address=token)
    mon = resolve_monitor(token, token)
    if mon:
        cfg.clear_iot_pair(
            ble_name=mon.mon_device_id or mon.mon_name,
            ble_address=token,
        )
    return True
def clear_all_paired_iots() -> list:
    """Return Firestore IoTs to notify; pairing membership is the cloud list."""
    removed = firestore_iot_unpair_targets()
    printDebug(f"Unpair-all targets from Firestore: {len(removed)}", True)
    return removed
def should_send_ble_credentials(device) -> bool:
    """
    Send WiFi/MQTT creds over BLE only when IoT sent PAIRING
    (iot_pair_allowed). Do not re-send just because the device is
    already paired — that floods BT and breaks MQTT during connect.
    """
    addr = getattr(device, "address", "") or ""
    name = getattr(device, "name", "") or ""
    if cfg.is_iot_pair_allowed(ble_address=addr, ble_name=name):
        return True
    printDebug(
        f"Skip BLE creds for {name} ({addr}): waiting for PAIRING",
        cfg.PRINT_DEBUG_BT,
    )
    return False
def _mark_new_operator_data_available(reason: str = "") -> None:
    """Set NEW_DATA flag; coalesce bursts so wheels are not pushed twice."""
    global new_operator_data_available, _new_operator_data_since
    now = time.monotonic()
    if not new_operator_data_available:
        _new_operator_data_since = now
    new_operator_data_available = True
    if reason:
        printDebug(f"Operators NEW_DATA armed ({reason})", cfg.PRINT_DEBUG_OPERATOR)
def _should_push_operators_to_device(device_id: str, ver) -> bool:
    """False if we already pushed this operatorsVer to this IoT recently."""
    did = (device_id or "").strip()
    ver_s = str(ver).strip() if ver is not None else ""
    if not did or not ver_s:
        return True
    now = time.monotonic()
    if _ops_last_pushed.get(did) == ver_s:
        last_at = float(_ops_last_pushed_at.get(did) or 0.0)
        if now - last_at < _OPS_PUSH_DEDUP_S:
            printDebug(
                f"Skip duplicate #OPERATORS to {did!r} ver={ver_s}",
                cfg.PRINT_DEBUG_OPERATOR,
            )
            return False
    return True
def _record_operators_pushed(device_id: str, ver) -> None:
    did = (device_id or "").strip()
    ver_s = str(ver).strip() if ver is not None else ""
    if not did or not ver_s:
        return
    _ops_last_pushed[did] = ver_s
    _ops_last_pushed_at[did] = time.monotonic()
def printDebug(msg, enabled):
    cfg.printDebug(msg, enabled)
def get_local_ip_address(interface = INTERFACE_ETH):
    ip = "0.0.0.0"
    try:
        if(interface == INTERFACE_ETH):
            # Get IP address for the specified interface
            result = subprocess.run(
                ["ifconfig", interface],
                capture_output=True,
                text=True,
                check=True
            )

            # Search for the IPv4 address
            match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", result.stdout)
            if match:
                ip = match.group(1)
                printDebug("LAN Connected",cfg.PRINT_DEBUG_GENERAL)
            else:
                printDebug("LAN Connection",cfg.PRINT_DEBUG_GENERAL)

    except subprocess.CalledProcessError:
        printDebug(f"Error: get_local_ip_address(), Could not get IP address for interface {interface}",cfg.PRINT_DEBUG_ERROR)
    
    # Switch to WiFi if no IP found on Ethernet
    if(interface == INTERFACE_WIFI or ip == "0.0.0.0"):
        try:
            # Try WiFi interface
            result = subprocess.run(
                ["ifconfig", INTERFACE_WIFI],
                capture_output=True,
                text=True,
                check=True
            )

            # Search for the IPv4 address
            match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", result.stdout)
            if match:
                ip = match.group(1)
            else:
                printDebug("No Wifi Connection",cfg.PRINT_DEBUG_WIFI)
        
        except subprocess.CalledProcessError:
            printDebug(f"ERROR: get_local_ip_address(), Could not get IP address for interface wlan0",cfg.PRINT_DEBUG_ERROR)
            
    return ip
def read_settings():
    global settings

    if os.path.exists(settingsFilePath):
        with open(settingsFilePath, "r") as f:
            settings = json.load(f)
            printDebug(f"Settings Found: {settings  }", cfg.PRINT_DEBUG_GENERAL)
    else:
        # Create Default Settings file
        printDebug(f"Setings file not found, create default SETTINGS file.", cfg.PRINT_DEBUG_ERROR)
        settings = {
            "ipadr": "0.0.0.0"
        }
        write_local_settings()        
def write_local_settings():   
    with open(settingsFilePath, "w") as f:
        json.dump(settings, f, indent=4)   
        printDebug(f"Write Local Settings: {settings} to {settingsFilePath}", cfg.PRINT_DEBUG_GENERAL)
def _resolve_timestamp(epoch):
    """Returns a timezone-aware UTC datetime; falls back to now() on garbage/missing/out-of-range."""
    if epoch is None:
        return datetime.now(timezone.utc)
    try:
        epoch_int = int(str(epoch).strip())
    except (ValueError, TypeError):
        printDebug(f"Warning: invalid timestamp {epoch!r}, using current UTC time",cfg.PRINT_DEBUG_ERROR)
        return datetime.now(timezone.utc)

    # Auto-detect ms vs s: anything >= 1e12 is treated as milliseconds.
    epoch_sec = epoch_int // 1000 if epoch_int >= 1_000_000_000_000 else epoch_int

    # Valid range: ~2023-11-14 (1700000000) to ~2099-01-01 (4070908800)
    if 1_700_000_000 <= epoch_sec <= 4_070_908_800:
        return datetime.fromtimestamp(epoch_sec, tz=timezone.utc)

    printDebug(f"Warning: timestamp {epoch_int} out of range, using current UTC time",cfg.PRINT_DEBUG_ERROR)
    return datetime.now(timezone.utc)
def _iot_queue_load():
    """Return list of pending writes; empty list if file is missing or unreadable."""
    if not os.path.exists(iot_offline_file):
        return []
    try:
        with open(iot_offline_file, 'rb') as f:
            data = pickle.load(f)
        if isinstance(data, list):
            return data
        printDebug(f"Warning: offline queue file has unexpected type {type(data).__name__}, discarding",cfg.PRINT_DEBUG_ERROR)
    except Exception as e:
        printDebug(f"ERROR: _iot_queue_load: {e}",cfg.PRINT_DEBUG_ERROR)
    return []
def _iot_queue_save(entries):
    """Atomic write so a power loss mid-save can't corrupt the queue."""
    tmp = iot_offline_file + ".tmp"
    try:
        with open(tmp, 'wb') as f:
            pickle.dump(entries, f)
        os.replace(tmp, iot_offline_file)
    except Exception as e:
        printDebug(f"ERROR: _iot_queue_save: {e}",cfg.PRINT_DEBUG_ERROR)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
def _iot_queue_append(entry):
    with _iot_queue_lock:
        queue = _iot_queue_load()
        # Cap queue size so a long outage can't fill the disk.
        if len(queue) >= FIRESTORE_OFFLINE_QUEUE_MAX:
            dropped = len(queue) - FIRESTORE_OFFLINE_QUEUE_MAX + 1
            printDebug(f"Warning: Offline queue Overflow, dropping {dropped} oldest entries", cfg.PRINT_DEBUG_GENERAL)
            queue = queue[dropped:]
        queue.append(entry)
        _iot_queue_save(queue)
        printDebug(f"Offline queue size: {len(queue)}", cfg.PRINT_DEBUG_GENERAL)
def _sanitize_iot_write_id(raw):
    """Return a Firestore-safe document id fragment, or None if unusable."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or len(s) > 128:
        return None
    for ch in s:
        if ch.isalnum() or ch in ("_", "-"):
            continue
        return None
    return s
def _ensure_iot_write_id(doc):
    """
    Guarantee doc[FIRE_IOT_WRITE_ID] is set and return it.
    Used as the iotData document id so ambiguous failures + retries upsert instead of duplicating.
    """
    existing = doc.get(FIRE_IOT_WRITE_ID)
    cleaned = _sanitize_iot_write_id(existing)
    if cleaned:
        doc[FIRE_IOT_WRITE_ID] = cleaned
        return cleaned
    nid = uuid.uuid4().hex
    doc[FIRE_IOT_WRITE_ID] = nid
    return nid
def _commit_wheel_write(userDocId, monDocId, doc, tStamp, baseStationDocId=""):
    """Build and commit the wheel batch with a short timeout. Returns True on success."""
    iot_write_id = _ensure_iot_write_id(doc)
    batch = dbFire.batch()

    base_id = (baseStationDocId or doc.get(FIRE_BASE_STATION_DOC_ID) or "").strip()
    if base_id:
        mon_doc_ref = (
            dbFire.collection(FIRE_COLLECT_USERS).document(userDocId)
            .collection(FIRE_COLLECT_BASE_STATIONS).document(base_id)
            .collection(FIRE_COLLECT_MONITORS).document(monDocId)
        )
    else:
        # Legacy flat path (pre multi-base nesting)
        mon_doc_ref = (
            dbFire.collection(FIRE_COLLECT_USERS).document(userDocId)
            .collection(FIRE_COLLECT_MONITORS).document(monDocId)
        )

    iot_doc_ref = mon_doc_ref.collection(FIRE_COLLECT_IOT_DATA).document(iot_write_id)
    batch.set(iot_doc_ref, doc, merge=False)
    batch.set(mon_doc_ref, {FIRE_WHEEL_LAST_LOG_TIMESTAMP: tStamp}, merge=True)

    batch.commit(timeout=FIRESTORE_WRITE_TIMEOUT)
    return True
def _commit_with_retry(userDocId, monDocId, doc, tStamp, baseStationDocId=""):
    """Try the write up to 1 + len(FIRESTORE_RETRY_BACKOFF) times. Returns True on success."""
    attempts = 1 + len(FIRESTORE_RETRY_BACKOFF)
    for i in range(attempts):
        try:
            return _commit_wheel_write(
                userDocId, monDocId, doc, tStamp, baseStationDocId=baseStationDocId
            )
        except Exception as e:
            is_last = (i == attempts - 1)
            if is_last:
                printDebug(f"ERROR: firestore commit failed after {attempts} attempts: {type(e).__name__}: {e}",cfg.PRINT_DEBUG_ERROR)
                return False
            delay = FIRESTORE_RETRY_BACKOFF[i]
            printDebug(f"Warning: firestore commit attempt {i + 1}/{attempts} failed ({type(e).__name__}: {e}), retrying in {delay}s",cfg.PRINT_DEBUG_ERROR)
            time.sleep(delay)
    return False
def _iot_queue_flush():
    """One attempt per queued entry; stop on first failure to avoid a long block."""
    with _iot_queue_lock:
        queue = _iot_queue_load()
        if not queue:
            return

        printDebug(f"Flushing {len(queue)} queued IoT writes", cfg.PRINT_DEBUG_GENERAL)
        remaining = list(queue)
        flushed = 0
        while remaining:
            entry = remaining[0]
            userDocId, monDocId, doc, tStamp = entry[:4]
            base_id = entry[4] if len(entry) > 4 else (doc.get(FIRE_BASE_STATION_DOC_ID) or "")
            try:
                _commit_wheel_write(
                    userDocId, monDocId, doc, tStamp, baseStationDocId=base_id
                )
                remaining.pop(0)
                flushed += 1
            except Exception as e:
                printDebug(f"Warning: queue flush stopped at entry {flushed} ({type(e).__name__}: {e}); {len(remaining)} remain",cfg.PRINT_DEBUG_ERROR)
                break

        if flushed:
            printDebug(f"Flushed {flushed} queued IoT writes; {len(remaining)} remain", cfg.PRINT_DEBUG_FIRESTORE)
        _iot_queue_save(remaining)
def read_user_id_from_file():
    global uid_data_file

    user_id = ""
    if os.path.exists(uid_data_file):
        try:
            with open(uid_data_file, 'rb') as f:
                user_id = pickle.load(f)
                printDebug(f"Read User ID from file: {user_id}",cfg.PRINT_DEBUG_GENERAL)
    
        except Exception as e:
            printDebug(f"read_user_id_from_file(): {e}", cfg.PRINT_DEBUG_ERROR)
            user_id = ""
    return user_id
def write_user_id_to_file(uid):
    global uid_data_file

    try:
        with open(uid_data_file, 'wb') as f:
            pickle.dump(uid, f)
            printDebug(f"Saved User ID to file: {uid}",cfg.PRINT_DEBUG_GENERAL)
    except Exception as e:
        printDebug(f"ERROR: write_uid_to_file(), {e}",cfg.PRINT_DEBUG_ERROR)
def _rebuild_monitor_list():
    global MONITOR_DATA_LIST
    global _iot_list_ready
    rebuilt = []
    for mons in _monitors_by_base.values():
        rebuilt.extend(mons)

    # Signature so we only log when the set of monitors actually changes
    # (Firestore on_snapshot also fires on metadata / unrelated field writes).
    new_sig = tuple(
        sorted(
            (
                m.base_station_doc_id or "",
                m.mon_doc_id or "",
                m.mon_device_id or "",
                m.mon_name or "",
            )
            for m in rebuilt
        )
    )
    old_sig = tuple(
        sorted(
            (
                m.base_station_doc_id or "",
                m.mon_doc_id or "",
                m.mon_device_id or "",
                m.mon_name or "",
            )
            for m in (MONITOR_DATA_LIST or [])
        )
    )
    changed = new_sig != old_sig
    MONITOR_DATA_LIST = rebuilt
    keys = []
    for m in rebuilt:
        keys.extend(
            (
                m.mon_device_id,
                m.mon_name,
                m.mon_doc_id,
                getattr(m, "bt_name", "") or "",
                getattr(m, "bt_mac", "") or "",
            )
        )
    cfg.set_firestore_iot_keys(keys)
    printDebug(f"\nIoT(s) Data: {MONITOR_DATA_LIST}\n", cfg.PRINT_DEBUG_MONITOR)
    if changed:
        if rebuilt:
            printDebug(f"IoT(s) loaded from Firestore: {len(rebuilt)}", True)
            mon_ids = [m.mon_device_id for m in rebuilt if m.mon_device_id]
            if mon_ids:
                printDebug("\n".join(f"   {n}" for n in mon_ids), True)
        else:
            printDebug("IoT(s) loaded from Firestore: 0", True)
            _iot_list_ready = True
    else:
        printDebug(
            f"IoT(s) snapshot unchanged ({len(rebuilt)}) — skip log",
            cfg.PRINT_DEBUG_MONITOR,
        )
async def _send_pair_result_to_android(from_id, to_id, result):
    try:
        broker = globals().get("mqtt_broker")
        client = getattr(broker, "client", None) if broker is not None else None
        my_id = BT_NAME or getattr(broker, "client_id", "") or "base"
        topic = (
            f"{MqttService.MQTT_TOPIC_TO_ANDROID}/{from_id}"
        )
        tx = {
            MqttService.MQTT_SETTING_FROM_DEVICE_ID: my_id,
            MqttService.MQTT_SETTING_TO_DEVICE_ID: from_id,
            MqttService.MQTT_SETTING_TOPIC: topic,
            MqttService.MQTT_SETTING_PAYLOAD: {"result": result, "iotName" : to_id},
            MqttService.MQTT_SETTING_CMD: MqttService.MQTT_CMD_PAIR_RESULT,
        }
        if client is not None:
            client.publish(topic, json.dumps(tx))
            printDebug(f"MQTT TX: {tx}", cfg.PRINT_MQTT_COMMS)
        else:
            printDebug("PAIR_RESULT: no MQTT client to publish reply", cfg.PRINT_DEBUG_ERROR)
    except Exception as e:
        printDebug(f"PAIR_RESULT publish failed: {e}", cfg.PRINT_DEBUG_ERROR)

# firestore
def fire_write_iot_data(payload, iot_device_id=None):
    """Synchronous Firestore write. Designed to be called via asyncio.to_thread()."""
    try:
        tStamp = _resolve_timestamp(payload.get(FIRE_TIMESTAMP))

        iotType = payload.get(JSON_IOT_TYPE)
        monDocId = payload.get(JSON_MONITOR_DOC_ID)
        userDocId = payload.get(JSON_USER_DOC_ID)
        operatorDocId = payload.get(FIRE_WHEEL_OPERATOR_DOC_ID)
        supervisorDocId = payload.get(FIRE_WHEEL_SUPERVISOR_DOC_ID)
        # MQTT from_id is the IoT BLE name; payload may also carry monitorId
        mqtt_from_id = (iot_device_id or "").strip()
        payload_monitor_id = str(payload.get(JSON_MONITOR_DEVICE_ID) or "").strip()
        iot_device_id = payload_monitor_id or mqtt_from_id
        iot_name = ""
        img_url = ""
        img_file = ""
        iot_type = ""
        
        mon_data = resolve_monitor(payload_monitor_id, mqtt_from_id)
        baseStationDocId = payload.get(FIRE_BASE_STATION_DOC_ID) or ""
        if mon_data:
            monDocId = monDocId or mon_data.mon_doc_id
            iot_name = mon_data.mon_name or payload.get(JSON_IOT_NAME, "")
            img_url = mon_data.image_url
            img_file = mon_data.image_filename
            iot_type = mon_data.mon_type
            iot_device_id = mon_data.mon_device_id or iot_device_id
            if not baseStationDocId:
                baseStationDocId = mon_data.base_station_doc_id or ""
        elif userDocId and monDocId:
            # Cache empty or slow to sync — IoT payload often carries Firestore IDs
            iot_name = payload.get(JSON_IOT_NAME, "") or mqtt_from_id
            iot_type = payload.get(JSON_IOT_TYPE, "") or iotType or ""
            printDebug(
                f"fire_write_iot_data: monitor not in cache, using payload IDs "
                f"(monDocId={monDocId!r}, from={mqtt_from_id!r}, cached={len(MONITOR_DATA_LIST)})",
                cfg.PRINT_DEBUG_GENERAL,
            )
        else:
            known = [
                f"{m.mon_device_id!r}/{m.mon_name!r}" for m in MONITOR_DATA_LIST
            ] or ["(none — connect Android to BASE / check monitors listener)"]
            printDebug(
                f"fire_write_iot_data(): Monitor not found "
                f"(monitorId={payload_monitor_id!r}, from={mqtt_from_id!r}, "
                f"userDocId={userDocId!r}, monDocId={monDocId!r}). "
                f"Known: {', '.join(known)}",
                cfg.PRINT_DEBUG_ERROR,
            )
            return

        if not userDocId or not monDocId:
            printDebug("ERROR: Missing userDocId or monDocId",cfg.PRINT_DEBUG_ERROR)
            return

        if iotType != IOT_TYPE_WHEEL:
            printDebug(f"fire_write_iot_data, Unknown Test Type: {iotType}",cfg.PRINT_DEBUG_ERROR)
            return

        try:
            distance = float(str(payload.get(JSON_WHEEL_DISTANCE, 0)).strip())
        except (ValueError, TypeError):
            printDebug(f"Warning: invalid distance {payload.get(JSON_WHEEL_DISTANCE)!r}, defaulting to 0.0", cfg.PRINT_DEBUG_ERROR)
            distance = 0.0

        try:
            lines = int(float(str(payload.get(JSON_WHEEL_LINES, 0)).strip()))
        except (ValueError, TypeError):
            printDebug(f"Warning: invalid lines {payload.get(JSON_WHEEL_LINES)!r}, defaulting to 0", cfg.PRINT_DEBUG_ERROR)
            lines = 0

        try:
            ticks = int(float(str(payload.get(JSON_WHEEL_TICKS, 0)).strip()))
        except (ValueError, TypeError):
            printDebug(f"Warning: invalid lines {payload.get(JSON_WHEEL_TICKS)!r}, defaulting to 0", cfg.PRINT_DEBUG_ERROR)
            ticks = 0

        doc = {
            FIRE_SETTING_MON_TYPE: iot_type,
            FIRE_SETTING_MON_NAME: iot_name,
            FIRE_MONITOR_ID: iot_device_id,
            FIRE_MONITOR_IMAGE_URL: img_url,
            FIRE_MONITOR_IMAGE_FILENAME: img_file,
            FIRE_SETTING_USER_DOC_ID: userDocId,
            FIRE_SETTING_MON_ID: monDocId,
            FIRE_BASE_STATION_DOC_ID: baseStationDocId,
            FIRE_WHEEL_OPERATOR_DOC_ID: operatorDocId,
            FIRE_WHEEL_SUPERVISOR_DOC_ID: supervisorDocId,
            FIRE_WHEEL_LINES: lines,
            FIRE_WHEEL_TICKS: ticks,
            FIRE_TIMESTAMP: tStamp
        }

        supplied = _sanitize_iot_write_id(payload.get(FIRE_IOT_WRITE_ID))
        if supplied:
            doc[FIRE_IOT_WRITE_ID] = supplied
        else:
            doc[FIRE_IOT_WRITE_ID] = uuid.uuid4().hex

        if _commit_with_retry(
            userDocId, monDocId, doc, tStamp, baseStationDocId=baseStationDocId
        ):
            printDebug(f"Firestore Write: {payload}",cfg.PRINT_DEBUG_FIRESTORE)
            # flush anything that piled up during prior outages.
            _iot_queue_flush()
        else:
            # Capture-time tStamp is preserved so flushed writes keep their original time.
            _iot_queue_append((userDocId, monDocId, doc, tStamp, baseStationDocId))
            printDebug("Queued IoT write for later retry", cfg.PRINT_DEBUG_ERROR)

    except Exception as e:
        printDebug(f"ERROR: fire_write_iot_data: {type(e).__name__}: {e}", cfg.PRINT_DEBUG_ERROR)
def fire_sync_ip_address(ipLocal):
    global settings 
    
    # Write IP Address to Firestore
    # Compare to last local IP address (settings)
    # Update firestore when IP changed
    # Android will get IP from firestore

    ipLocal = (ipLocal or "").strip()
    if not ipLocal or ipLocal == "0.0.0.0":
        printDebug(
            "Skip Firestore IP sync: no valid IP (0.0.0.0)",
            cfg.PRINT_DEBUG_ERROR,
        )
        return False
    
    read_settings()
    printDebug(f"IP Address (settings): {settings['ipadr']}", cfg.PRINT_DEBUG_IP_INFO)
    printDebug(f"IP Address (Unit): {ipLocal}", cfg.PRINT_DEBUG_IP_INFO)
    
    # Update Settings file
    if(ipLocal != settings["ipadr"]):
        printDebug(f"Local IP Address Changed: {ipLocal} -> {settings['ipadr']}", cfg.PRINT_DEBUG_IP_INFO)
        settings["ipadr"] = ipLocal
        write_local_settings()
   
    # Update Firestore
    ipFire = fire_read_ip_adr(BT_NAME)

    if(ipFire != ipLocal):
        printDebug(f"Update IP Address Firestore: {ipFire} -> {ipLocal}", cfg.PRINT_DEBUG_IP_INFO)
        fire_write_ip_adr(BT_NAME, ipLocal)
        return True

    # IP already matches Firestore (and settings) — skip MQTT creds push too
    printDebug("IP unchanged — skip Firestore IP/creds write", cfg.PRINT_DEBUG_IP_INFO)
    return False
def fire_write_ip_adr(bt_name="",ip_address=""):
    
    if bt_name == "":
        printDebug("ERROR: fire_write_ip_adr(), Unknown Bluetooth Name, cannot write to Firestore.",cfg.PRINT_DEBUG_ERROR)
        return
    
    ip_address = (ip_address or "").strip()
    if not ip_address or ip_address == "0.0.0.0":
        printDebug(
            "ERROR: fire_write_ip_adr(), No valid IP Address. Cannot write 0.0.0.0 to Firestore.",
            cfg.PRINT_DEBUG_ERROR,
        )
        return
    
    try:
        doc_ref = dbFire.collection(FIRE_COLLECT_CLIENTS).document(bt_name)
        fields = {
            FIRE_SET_IP_ADR: ip_address,
            FIRE_SET_IP_LAST_CON: datetime.now().strftime("%d:%m:%Y %H:%M:%S"),
        }
        fields.update(MqttCredentials.get_firestore_mqtt_fields())
        doc_ref.set(fields, merge=True)
        
        printDebug(f"Firestore Write: {bt_name}@{ip_address}",cfg.PRINT_DEBUG_FIRESTORE)
    except Exception as e:
        printDebug(f"ERROR: fire_write_ip_adr(), writing to Firestore: {e}",cfg.PRINT_DEBUG_ERROR)
def fire_write_mqtt_creds(bt_name=""):
    """Push mqttUser/mqttPw to clients/{bt_name} (merge). Same doc as IP."""
    if bt_name == "":
        printDebug("ERROR: fire_write_mqtt_creds(), Unknown Bluetooth Name.", cfg.PRINT_DEBUG_ERROR)
        return False
    if MqttCredentials.push_credentials_to_firestore(bt_name):
        printDebug(f"Firestore MQTT creds: clients/{bt_name}", cfg.PRINT_DEBUG_FIRESTORE)
        return True
    return False
def fire_read_ip_adr(bt_name=""):
    if bt_name == "":
        printDebug("ERROR: fire_read_ip_adr(), Unknown Bluetooth Name, cannot read from Firestore.",cfg.PRINT_DEBUG_ERROR)
        return "0.0.0.0"
     
    try:
        doc_ref = dbFire.collection(FIRE_COLLECT_CLIENTS).document(bt_name)
        doc = doc_ref.get()

        if doc.exists:
            firestore_ip = doc.to_dict().get(FIRE_SET_IP_ADR, "0.0.0.0")
            printDebug(f"Firestore IP: {firestore_ip}", cfg.PRINT_DEBUG_IP_INFO)
            return firestore_ip
        else:
            printDebug(f"Firestore Failed to read document: {bt_name}",cfg.PRINT_DEBUG_ERROR)
    
    except Exception as e:
        printDebug(f"ERROR: fire_read_ip_adr(), reading from Firestore: {e}",cfg.PRINT_DEBUG_ERROR) 

    return "0.0.0.0"
def firestore_iot_unpair_targets() -> list:
    """IoTs currently in Firestore — used to MQTT/BLE unpair."""
    out = []
    for m in list(MONITOR_DATA_LIST or []):
        name = (m.mon_device_id or m.mon_name or "").strip()
        if name:
            out.append({"ble_name": name, "ble_address": ""})
    return out
def _normalize_access_level_for_fire(level):
    """Map IoT accessLevel strings to app Firestore values."""
    s = str(level or "").strip().lower()
    if s in ("supervisor", "Supervisor".lower()):
        return "Supervisor"
    if s in ("employee", "operator"):
        return "Employee"
    # Already app-style or unknown — title-case common values
    raw = str(level or "").strip()
    if raw.lower() == "supervisor":
        return "Supervisor"
    if raw in ("Supervisor", "Employee"):
        return raw
    return "Employee"
def fire_read_operators_version():
    try:
        uid = read_user_id_from_file()

        if(len(uid) < 28):  # Firestore User Doc IDs are 28 chars long
            printDebug("Cant sync operator list. No User ID found. Connect Android app to Base Station",cfg.PRINT_DEBUG_ERROR)
            return "0"
            
        version_doc = dbFire.collection(FIRE_COLLECT_USERS).document(uid)
        user_snapshot = version_doc.get()
        
        version = "0"
        if user_snapshot.exists:
            user_data = user_snapshot.to_dict()
            version = user_data.get(FIRE_OPERATOR_VERSION, 0)
        else:
            dbFire.collection(FIRE_COLLECT_USERS).document(uid).set({FIRE_OPERATOR_VERSION: version})
        
        return version
    
    except Exception as e:
        printDebug(f"fire_read_operators_version(): {e}",cfg.PRINT_DEBUG_ERROR)
        return "0"
def fire_read_operators(userId=""): 
    try:
        if not userId:
            printDebug("ERROR: fire_read_operators(), Missing userDocId",cfg.PRINT_DEBUG_ERROR)
            return []
            
        operators_ref = dbFire.collection(FIRE_COLLECT_USERS).document(userId)\
            .collection(FIRE_COLLECT_OPERATORS)
        
        docs = operators_ref.stream()
        
        operators = []
        for doc in docs:
            operators.append(doc.to_dict())
            
        printDebug(f"Firestore Read Operators: {len(operators)} operators found",cfg.PRINT_DEBUG_OPERATOR)
        return operators
        
    except Exception as e:
        printDebug(f"ERROR: fire_read_operators(): {e}",cfg.PRINT_DEBUG_ERROR)
        return []
def fire_apply_iot_operators(operators_list, iot_operators_version, from_device_id=""):
    """Upsert operators reported by IoT (BLE push) into Firestore + local cache."""
    global operators_version_file
    global operators_data_file
    global operators_version

    try:
        uid = read_user_id_from_file()
        if len(uid) < 28:
            printDebug(
                "Cant apply IoT operators. No User ID found. Connect Android app to Base Station",
                cfg.PRINT_DEBUG_ERROR,
            )
            return False

        if not isinstance(operators_list, list) or not operators_list:
            printDebug("IoT operators list empty — ignore", cfg.PRINT_DEBUG_OPERATOR)
            return False

        iot_v = _operators_ver_int(iot_operators_version)
        fire_v = _operators_ver_int(fire_read_operators_version())
        if iot_v <= fire_v:
            printDebug(
                f"Ignore IoT operators (stale): iot={iot_v} fire={fire_v} from={from_device_id!r}",
                cfg.PRINT_DEBUG_OPERATOR,
            )
            return False

        printDebug(
            f"Applying {len(operators_list)} operators from IoT {from_device_id!r} "
            f"(ver {fire_v} → {iot_v})",
            cfg.PRINT_DEBUG_OPERATOR,
        )

        ops_col = (
            dbFire.collection(FIRE_COLLECT_USERS)
            .document(uid)
            .collection(FIRE_COLLECT_OPERATORS)
        )

        operator_data = []
        batch = dbFire.batch()
        batch_count = 0

        for op in operators_list:
            if not isinstance(op, dict):
                continue
            doc_id = str(op.get(FIRE_DOC_ID, "") or "").strip()
            tag_id = str(op.get(FIRE_OPERATOR_TAG_ID, "") or "").strip()
            if not tag_id or tag_id.lower() == "none":
                continue

            fields = {
                FIRE_OPERATOR_NAME: str(op.get(FIRE_OPERATOR_NAME, "") or ""),
                FIRE_OPERATOR_SURNAME: str(op.get(FIRE_OPERATOR_SURNAME, "") or ""),
                FIRE_OPERATOR_ACCESS_LEVEL: _normalize_access_level_for_fire(
                    op.get(FIRE_OPERATOR_ACCESS_LEVEL, "")
                ),
                FIRE_OPERATOR_TAG_ID: tag_id,
            }
            if doc_id:
                fields[FIRE_DOC_ID] = doc_id
                ref = ops_col.document(doc_id)
            else:
                ref = ops_col.document()
                doc_id = ref.id
                fields[FIRE_DOC_ID] = doc_id

            batch.set(ref, fields, merge=True)
            batch_count += 1
            operator_data.append(dict(fields))

            # Firestore batch limit 500
            if batch_count >= 400:
                batch.commit()
                batch = dbFire.batch()
                batch_count = 0

        if batch_count > 0:
            batch.commit()

        ver_str = (
            str(iot_operators_version).strip()
            if iot_operators_version is not None
            else str(iot_v)
        )
        dbFire.collection(FIRE_COLLECT_USERS).document(uid).set(
            {FIRE_OPERATOR_VERSION: ver_str},
            merge=True,
        )

        with open(operators_data_file, "wb") as f:
            pickle.dump(operator_data, f)
        with open(operators_version_file, "wb") as f:
            pickle.dump(ver_str, f)

        operators_version = ver_str
        # Notify other wheels (source IoT already has this ver — SYNC will be equal).
        # Debounced with Firestore listener so we don't double-broadcast.
        _mark_new_operator_data_available(f"iot-apply:{from_device_id}")
        printDebug(
            f"Saved {len(operator_data)} IoT operators to cloud (ver={ver_str})",
            cfg.PRINT_DEBUG_OPERATOR,
        )
        return True

    except Exception as e:
        printDebug(f"ERROR: fire_apply_iot_operators: {e}", cfg.PRINT_DEBUG_ERROR)
        return False
def fire_sync_operator_list(iot_operators_version = "0"):
    global operators_version_file
    global operators_data_file

    try:
        uid = read_user_id_from_file()
        if(len(uid) < 28):  # Firestore User Doc IDs are 28 chars long
            printDebug("Cant sync operator list. No User ID found. Connect Android app to Base Station",cfg.PRINT_DEBUG_ERROR)
            return SYNC_OPS_EQUAL
        
        printDebug(f"Syncing operators for UID: {uid}...",cfg.PRINT_DEBUG_GENERAL)
        
        fire_operator_ver = fire_read_operators_version()
        fire_v = _operators_ver_int(fire_operator_ver)
        iot_v = _operators_ver_int(iot_operators_version)
        printDebug(f"fire_operator_ver: {fire_operator_ver} ({fire_v})...",cfg.PRINT_DEBUG_OPERATOR)
        printDebug(f"iot_operator_ver: {iot_operators_version} ({iot_v})...",cfg.PRINT_DEBUG_OPERATOR)
        
        if fire_v == iot_v:
            printDebug("Operators Up to Date.",cfg.PRINT_DEBUG_OPERATOR)
            return SYNC_OPS_EQUAL

        # Wheel has newer tags (e.g. Android BLE sync while offline)
        if iot_v > fire_v:
            printDebug(
                "IoT operators newer than cloud — request pull from wheel",
                cfg.PRINT_DEBUG_OPERATOR,
            )
            return SYNC_OPS_PULL
        
        # Cloud newer — prepare local cache then push to IoT
        operators = fire_read_operators(uid)
    
        if operators:
            operator_data = []
            for op in operators:
                operator_data.append({
                    FIRE_OPERATOR_NAME: op.get(FIRE_OPERATOR_NAME, ""),
                    FIRE_OPERATOR_SURNAME: op.get(FIRE_OPERATOR_SURNAME, ""),
                    FIRE_OPERATOR_ACCESS_LEVEL: op.get(FIRE_OPERATOR_ACCESS_LEVEL, 0),
                    FIRE_OPERATOR_TAG_ID: op.get(FIRE_OPERATOR_TAG_ID, ""),
                    FIRE_DOC_ID: op.get(FIRE_DOC_ID, "")
                })
            
            # Save Local Operators List
            with open(operators_data_file, 'wb') as f:
                pickle.dump(operator_data, f)
            
            printDebug(f"Saved {len(operator_data)} operators to {operators_data_file}",cfg.PRINT_DEBUG_OPERATOR)
        
        # Save Local operators version
        with open(operators_version_file, 'wb') as f:
            pickle.dump(fire_operator_ver, f)
        
        return SYNC_OPS_PUSH
    
    except Exception as e:
        printDebug(f"ERROR: sync_operator_list: {e}",cfg.PRINT_DEBUG_ERROR)
        return SYNC_OPS_EQUAL
def _firestore_iot_ids() -> set[str]:
    return {
        (m.mon_device_id or "").strip()
        for m in (MONITOR_DATA_LIST or [])
        if (m.mon_device_id or "").strip()
    }
def is_iot_in_firestore(ble_name: str = "") -> bool:
    """True if the app already created a Firestore monitor for this device id."""
    return cfg.is_iot_paired(ble_name=ble_name)

#  Operators / Tag
def read_local_operators_ver_from_file():
    global operators_version_file
    opVer = "0"
    
    if os.path.exists(operators_version_file):
        try:
            with open(operators_version_file, 'rb') as f:
                opVer = pickle.load(f)
    
        except Exception as e:
            printDebug(f"fire_read_operators_version(): {e}",cfg.PRINT_DEBUG_ERROR)
    
    return opVer
def read_local_operators_from_file():
    global operators_data_file
    operators = []
    if os.path.exists(operators_data_file):
        try:
            with open(operators_data_file, 'rb') as f:
                operators = pickle.load(f)
    
        except Exception as e:
            printDebug(f"read_local_operators_list(): {e}",cfg.PRINT_DEBUG_ERROR)
            operators = []
    
    return operators
def _operators_ver_int(v):
    """Epoch-ms operatorsVer as int (string or number). Non-numeric → 0."""
    if v is None:
        return 0
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip()
    if not s:
        return 0
    try:
        return int(s)
    except Exception:
        return 0

# Bluetooth 
async def bt_disconnect_device(device=None, ble_address: str = "", ble_name: str = "") -> None:
    """Drop Base→IoT GATT. BLE is only for short wificred / pair:ok bursts."""
    global BT_CLIENTS
    addr = (ble_address or getattr(device, "address", "") or "").strip()
    name = (ble_name or getattr(device, "name", "") or "").strip()
    client = _bt_client_by_addr(addr) if addr else None
    if client is None and name:
        for a, c in list(BT_CLIENTS.items()):
            for entry in lstBtConnectedDevices:
                if (entry.get(CONNECT_ADR) or "").upper() != (a or "").upper():
                    continue
                if (entry.get(CONNECT_NAME) or "").strip().upper() == name.upper():
                    client = c
                    addr = a
                    break
            if client is not None:
                break
    if client is None and not addr:
        return
    printDebug(
        f"BLE: disconnect {name or addr} (creds done — stay off air)",
        cfg.PRINT_DEBUG_BT,
    )
    try:
        if client is not None and client.is_connected:
            await client.disconnect()
    except Exception:
        pass
    for k in list(BT_CLIENTS.keys()):
        if addr and (k or "").upper() == addr.upper():
            BT_CLIENTS.pop(k, None)
    for entry in lstBtConnectedDevices:
        ea = (entry.get(CONNECT_ADR) or "").upper()
        en = (entry.get(CONNECT_NAME) or "").strip().upper()
        if (addr and ea == addr.upper()) or (name and en == name.upper()):
            entry[CONNECT_STATUS] = False
async def bt_release_idle_ble_links() -> None:
    """Drop all Base→IoT BLE links (MQTT is the live path once paired)."""
    global BT_CLIENTS
    for addr, client in list(BT_CLIENTS.items()):
        name = ""
        for entry in lstBtConnectedDevices:
            if (entry.get(CONNECT_ADR) or "").upper() == (addr or "").upper():
                name = (entry.get(CONNECT_NAME) or "").strip()
                break
        printDebug(
            f"BLE: drop idle link {name or addr}",
            cfg.PRINT_DEBUG_BT,
        )
        try:
            if client is not None:
                await client.disconnect()
        except Exception:
            pass
        BT_CLIENTS.pop(addr, None)
        for entry in lstBtConnectedDevices:
            if (entry.get(CONNECT_ADR) or "").upper() == (addr or "").upper():
                entry[CONNECT_STATUS] = False
async def bt_discover():
    global lstBtConnectedDevices
    reported_no_devices = False
    known_scan_addresses = set()
    
    printDebug("\nStarting Bluetooth Discovery... ",cfg.PRINT_DEBUG_GENERAL)
    
    while True:
        if _ble_discover_paused:
            await asyncio.sleep(1)
            continue
        # Discover + connect under one adapter lock so BlueZ still has the
        # device from this scan when we call connect() (stale BLEDevice → fail).
        scan_retry_s = 0
        try:
            async with _get_ble_adapter_lock():
                if _ble_discover_paused:
                    continue
                try:
                    # Longer scan so BlueZ can pick up scan-response name;
                    # match by service UUID if name still missing (see helper).
                    targets = await _ble_scan_iot_devices(timeout=5.0)
                except BleakDBusError as e:
                    err = str(e)
                    if "InProgress" in err:
                        printDebug(
                            "BLE scan busy (InProgress) — retrying...",
                            cfg.PRINT_DEBUG_BT,
                        )
                        scan_retry_s = 3
                        targets = None
                    else:
                        printDebug(
                            f"ERROR: BLE scan DBus: {e}", cfg.PRINT_DEBUG_ERROR
                        )
                        scan_retry_s = 5
                        targets = None
                except Exception as e:
                    printDebug(f"ERROR: BLE scan: {e}", cfg.PRINT_DEBUG_ERROR)
                    scan_retry_s = 5
                    targets = None

                if targets is None:
                    pass
                else:
                    seen_addresses = {
                        (d.address or "").upper() for d in targets
                    }

                    if not targets:
                        if not reported_no_devices:
                            reported_no_devices = True
                            for dev in lstBtConnectedDevices:
                                dev[CONNECT_STATUS] = False
                            printDebug(
                                "BLE: No iOT devices in range.\n",
                                cfg.PRINT_DEBUG_BT,
                            )
                        await bt_release_idle_ble_links()
                    else:
                        reported_no_devices = False

                        new_targets = [
                            d for d in targets
                            if (d.address or "").upper()
                            not in known_scan_addresses
                        ]
                        if new_targets:
                            printDebug(
                                f"BLE: {len(new_targets)} new iOT device(s)",
                                cfg.PRINT_DEBUG_BT,
                            )
                            for dev in new_targets:
                                printDebug(f"  {dev.name}", cfg.PRINT_DEBUG_BT)
                                known_scan_addresses.add(
                                    (dev.address or "").upper()
                                )

                        for dev in lstBtConnectedDevices:
                            if (
                                (dev.get(CONNECT_ADR) or "").upper()
                                not in seen_addresses
                            ):
                                dev[CONNECT_STATUS] = False

                        # Scan only — never hold GATT from the discover loop.
                        # BLE connect is only for explicit wificred / pair:ok jobs
                        # (#FOUND_MONITOR, #DISCOVER, #SEND_WIFI), then disconnect.
                        await bt_release_idle_ble_links()

                        await asyncio.sleep(1)
        except Exception as e:
            printDebug(f"ERROR: BLE discover loop: {e}", cfg.PRINT_DEBUG_ERROR)
            await asyncio.sleep(5)
            continue

        if scan_retry_s:
            await asyncio.sleep(scan_retry_s)
            continue

        await asyncio.sleep(10)   # yield 10s
async def bt_connect(
    device,
    *,
    peer_is_advertising: bool = False,
    find_timeout: float = 6.0,
    connect_timeout: float | None = None,
    connect_gap: float | None = None,
):
    """Connect (or reuse) a Bleak client for this IoT.

    After a wheel power-cycle BlueZ/Bleak often still reports is_connected until
    supervision timeout. If the peer is advertising again, drop the stale link
    and reconnect so PAIRING → wificred can run.
    """
    global BT_CLIENTS
    address = getattr(device, "address", "") or ""
    name = getattr(device, "name", "") or address or "?"
    gap_s = _BT_CONNECT_GAP_S if connect_gap is None else connect_gap
    conn_timeout_s = (
        _BT_CONNECT_TIMEOUT_S if connect_timeout is None else connect_timeout
    )

    existing = _bt_client_by_addr(address)
    if existing is not None and existing.is_connected and not peer_is_advertising:
        # Normalize key for later lookups
        BT_CLIENTS[address] = existing
        return True

    if existing is not None and existing.is_connected and peer_is_advertising:
        printDebug(
            f"BLE: {name} advertising while cached connected — "
            f"dropping stale link and reconnecting",
            cfg.PRINT_DEBUG_BT,
        )
        try:
            await existing.disconnect()
        except Exception:
            pass
        for k in list(BT_CLIENTS.keys()):
            if (k or "").upper() == (address or "").upper():
                BT_CLIENTS.pop(k, None)
        await asyncio.sleep(gap_s)
    elif existing is not None and not existing.is_connected:
        for k in list(BT_CLIENTS.keys()):
            if (k or "").upper() == (address or "").upper():
                BT_CLIENTS.pop(k, None)

    last_err = ""
    for attempt in range(1, _BT_CONNECT_RETRIES + 1):
        printDebug(
            f"Connecting BT : {name} ({address}) try {attempt}/{_BT_CONNECT_RETRIES} ... ",
            True,
        )
        client = None
        try:
            # Prefer the BLEDevice from the caller's scan. A nested
            # find_device_by_address() starts another BlueZ scan and often
            # races the discover loop → connect fails even though we saw the advert.
            ble_dev = device
            if attempt > 1 or not hasattr(device, "details"):
                # PAIR_SCAN / FOUND_MONITOR already supply MAC — connect directly first.
                if attempt == 1 and address and not hasattr(device, "details"):
                    ble_dev = address
                elif address:
                    found = await BleakScanner.find_device_by_address(
                        address, timeout=find_timeout
                    )
                    if found is not None:
                        ble_dev = found
                    elif not hasattr(device, "details"):
                        ble_dev = address
            if ble_dev is None:
                last_err = "device not found in scan"
                printDebug(
                    f"ERROR bt_connect(), {name}: {last_err}",
                    cfg.PRINT_DEBUG_ERROR,
                )
                await asyncio.sleep(gap_s)
                continue

            client = BleakClient(ble_dev)
            await asyncio.wait_for(client.connect(), timeout=conn_timeout_s)
            if not client.is_connected:
                last_err = "not connected after connect()"
                printDebug(
                    f"ERROR bt_connect(), FAILED {name}: {last_err}",
                    cfg.PRINT_DEBUG_ERROR,
                )
                try:
                    await client.disconnect()
                except Exception:
                    pass
                await asyncio.sleep(gap_s)
                continue

            async def _on_notify(sender, data, _device=device):
                await bt_on_iot_notify(_device, data)

            await client.start_notify(CHAR_UUID, _on_notify)
            BT_CLIENTS[address] = client
            printDebug(f"SUCCESSFUL ({name})", True)
            return True

        except Exception as e:
            last_err = str(e)
            printDebug(
                f"ERROR: bt_connect(), {name} try {attempt}: {e}",
                cfg.PRINT_DEBUG_ERROR,
            )
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
            await asyncio.sleep(gap_s)

    printDebug(
        f"ERROR: bt_connect(), {name}: gave up ({last_err})",
        True,
    )
    return False
async def bt_update_connection_status(device):
    global lstBtConnectedDevices

    try:
        addr = device.address
        name = device.name if device.name else "Unknown"
        date_time = datetime.now().strftime("%d:%m:%Y %H:%M:%S")
        addr_key = (addr or "").upper()

        # Check if device is already in list (case-insensitive address)
        existing = next(
            (x for x in lstBtConnectedDevices if (x.get(CONNECT_ADR) or "").upper() == addr_key),
            None,
        )

        # Add new device if not found
        if existing is None:
            existing = {
                CONNECT_ADR: addr,
                CONNECT_NAME: name,
                CONNECT_STATUS: False,
                CONNECT_TIME: date_time
            }
            lstBtConnectedDevices.append(existing)
            #printDebug(f"BLE: New Device Found ({name})", cfg.PRINT_DEBUG_BT)

        client = bt_get_client(device)

        if client and client.is_connected:
            existing[CONNECT_STATUS] = True
            existing[CONNECT_TIME] = date_time
        else:
            existing[CONNECT_STATUS] = False

    except Exception as e:
        printDebug(f"ERROR: bt_update_connection_status() {device.name}: {e}", cfg.PRINT_DEBUG_ERROR)
        return False
    
    return True
async def bt_send_shoesh(device) -> bool:
    """Tell IoT to stop MQTT to this base (not paired / wrong base)."""
    try:
        client = bt_get_client(device)
        name = getattr(device, "name", "") or "?"
        if client is None or not client.is_connected:
            printDebug(f"ERROR: bt_send_shoesh(), no client for {name}", cfg.PRINT_DEBUG_ERROR)
            return False
        await client.write_gatt_char(CHAR_UUID, cfg.CMD_BLE_SHOESH.encode(), response=True)
        printDebug(f"BLE ({name}): sent {cfg.CMD_BLE_SHOESH}", cfg.PRINT_DEBUG_BT)
        return True
    except Exception as e:
        printDebug(f"ERROR: bt_send_shoesh() {getattr(device, 'name', '?')}: {e}", cfg.PRINT_DEBUG_BT)
        return False
def _bt_client_by_addr(addr: str):
    """Lookup Bleak client; address keys may differ in case."""
    if not addr:
        return None
    client = BT_CLIENTS.get(addr)
    if client is not None:
        return client
    key = addr.upper()
    for k, v in BT_CLIENTS.items():
        if (k or "").upper() == key:
            return v
    return None
async def bt_send_shoesh_to_iot(ble_name: str, ble_address: str = "") -> bool:
    """Send SHOESH over BLE if that IoT is currently connected; else soft-skip.

    MQTT #UNPAIR_MONITOR already stops the wheel when reachable; BLE SHOESH is
    only a backup when a live GATT link exists.
    """
    name = (ble_name or "").strip()
    if not name and not (ble_address or "").strip():
        return False

    cooldown_key = name or (ble_address or "").strip().upper()
    now = time.monotonic()
    last = _shoesh_last_sent.get(cooldown_key, 0.0)
    if now - last < _SHOESH_COOLDOWN_S:
        return False

    addr = (ble_address or "").strip() or None
    if not addr and name:
        addr = find_paired_iot_address(ble_name=name) or None
    if not addr and name:
        for entry in lstBtConnectedDevices:
            en = (entry.get(CONNECT_NAME) or "").strip()
            if en == name or en.upper() == name.upper():
                addr = entry.get(CONNECT_ADR)
                break
    # Also match connected list by stored address when name differs / Unknown
    if addr:
        addr_u = addr.upper()
        for entry in lstBtConnectedDevices:
            ea = (entry.get(CONNECT_ADR) or "").strip()
            if ea.upper() == addr_u:
                addr = ea
                if not name:
                    name = (entry.get(CONNECT_NAME) or "").strip() or name
                break

    if not addr:
        printDebug(
            f"SHOESH skipped for {name or '?'!r}: no BLE link "
            f"(MQTT unpair already applied if reachable)",
            cfg.PRINT_DEBUG_BT,
        )
        return False

    client = _bt_client_by_addr(addr)
    if client is None or not client.is_connected:
        printDebug(
            f"SHOESH skipped for {name or addr!r}: BLE not connected "
            f"(MQTT unpair already applied if reachable)",
            cfg.PRINT_DEBUG_BT,
        )
        return False

    class _Dev:
        pass

    dev = _Dev()
    # Prefer the key Bleak actually used so bt_get_client hits BT_CLIENTS
    for k in BT_CLIENTS:
        if (k or "").upper() == addr.upper():
            addr = k
            break
    dev.address = addr
    dev.name = name or addr
    if await bt_send_shoesh(dev):
        _shoesh_last_sent[cooldown_key] = now
        return True
    return False
async def bt_send_credentials(device, force: bool = False):
    try:
        if not force and not should_send_ble_credentials(device):
            return False

        printDebug("Sending Credentials... ", cfg.PRINT_DEBUG_GENERAL)
    
        cred = f"{CMD_SHARED_WIFI_CREDENTIALS}:{WIFI_SSID}>{WIFI_PASSWORD}>{IP_ADDRESS}"
        mqtt_user, mqtt_pass = MqttCredentials.get_role_credentials("iot")
        if mqtt_user and mqtt_pass:
            cred = f"{cred}>{mqtt_user}>{mqtt_pass}"
        client = bt_get_client(device)
    
        if client is None:
            printDebug(f"ERROR: bt_send_credentials(), no client for {device.name}", cfg.PRINT_DEBUG_ERROR)
            return False

        printDebug(f"BT Name: {getattr(client, 'name', device.name)}", cfg.PRINT_DEBUG_GENERAL)
    
        if client and client.is_connected:
            await client.write_gatt_char(CHAR_UUID, cred.encode(), response=True)
            printDebug("Done", cfg.PRINT_DEBUG_GENERAL)
            return True

    except Exception as e:
        printDebug(f"ERROR: bt_send_credentials() {device.name}: {e}", cfg.PRINT_DEBUG_BT)
        return False
    return False
def _get_ble_adapter_lock() -> asyncio.Lock:
    global _ble_adapter_lock
    if _ble_adapter_lock is None:
        _ble_adapter_lock = asyncio.Lock()
    return _ble_adapter_lock
def _ble_adv_name(dev, adv=None) -> str:
    """Best-effort BLE local name (device cache or scan-response local_name)."""
    name = (getattr(dev, "name", None) or "") or ""
    if name:
        return name
    if adv is not None:
        name = (getattr(adv, "local_name", None) or "") or ""
    return name
def _ble_parse_geofence_mfg(adv):
    """Return (unpaired: bool|None, type_code: int|None) from GeoFence mfg data."""
    if adv is None:
        return None, None
    for _cid, raw in (getattr(adv, "manufacturer_data", None) or {}).items():
        if not raw:
            continue
        data = bytes(raw)
        offset = 0
        # Some stacks include company ID 0xFFFF in the payload.
        if len(data) >= 6 and data[0] == 0xFF and data[1] == 0xFF:
            offset = 2
        if len(data) < offset + 4:
            continue
        if data[offset] != ord("G") or data[offset + 1] != ord("F"):
            continue
        unpaired = data[offset + 2] == 1
        type_code = data[offset + 3] & 0xFF
        return unpaired, type_code
    return None, None
def _ble_iot_type_from_code(type_code) -> str:
    if type_code == 1:
        return IOT_TYPE_WHEEL
    if type_code == 2:
        return IOT_TYPE_VEHICLE
    if type_code == 3:
        return IOT_TYPE_MOBILE_MACHINE
    if type_code == 4:
        return IOT_TYPE_STATIONARY_MACHINE
    return IOT_TYPE_WHEEL
def _ble_adv_has_geofence_service(adv) -> bool:
    if adv is None:
        return False
    svc = SERVICE_UUID.lower()
    for u in getattr(adv, "service_uuids", None) or []:
        if str(u).lower() == svc:
            return True
    unpaired, _type = _ble_parse_geofence_mfg(adv)
    return unpaired is not None
async def _ble_scan_iot_devices(timeout: float = 5.0):
    """Scan for advertising GeoFence IoTs.

    IoT puts the device name in the *scan response*, not the primary advert
    (primary carries the service UUID). Android merges that into the BT list;
    BlueZ/Bleak often returns name=None. Matching only ``name.startswith(iOT)``
    then reports 'no devices' even while the wheel is advertising.
    """
    try:
        found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    except TypeError:
        devices = await BleakScanner.discover(timeout=timeout)
        return [
            d for d in devices
            if (getattr(d, "name", None) or "").startswith(TARGET_PREFIX)
        ]

    # bleak>=0.21: dict[address] -> (BLEDevice, AdvertisementData)
    if not isinstance(found, dict):
        return [
            d for d in found
            if (getattr(d, "name", None) or "").startswith(TARGET_PREFIX)
        ]

    targets = []
    for _addr, pair in found.items():
        if not isinstance(pair, (tuple, list)) or len(pair) < 2:
            continue
        dev, adv = pair[0], pair[1]
        name = _ble_adv_name(dev, adv)
        by_name = bool(name) and name.startswith(TARGET_PREFIX)
        by_svc = _ble_adv_has_geofence_service(adv)
        if not (by_name or by_svc):
            continue
        if name and not (getattr(dev, "name", None) or ""):
            try:
                setattr(dev, "name", name)
            except Exception:
                pass
        if not (getattr(dev, "name", None) or "") and by_svc:
            # Keep connectable BLEDevice; invent a label for logs / pair allow
            label = name or f"{TARGET_PREFIX}_uuid"
            try:
                setattr(dev, "name", label)
            except Exception:
                pass
            printDebug(
                f"BLE: GeoFence advert {dev.address} (no local name yet)",
                cfg.PRINT_DEBUG_BT,
            )
        targets.append(dev)
    return targets
async def _ble_scan_iot_adverts(timeout: float = 8.0) -> list[dict]:
    """Scan and return [{name, address, unpaired, iotType}] for app Pair picker."""
    entries: list[dict] = []
    seen: set[str] = set()

    def _add(name: str, addr: str, unpaired, type_code):
        name = (name or "").strip()
        addr = (addr or "").strip()
        key = (name or addr).upper()
        if not key or key in seen:
            return
        # Prefer a real iOT* name; skip uuid-only placeholders when possible.
        if name.startswith(f"{TARGET_PREFIX}_uuid") and not addr:
            return
        seen.add(key)
        entries.append({
            "name": name,
            "address": addr,
            "unpaired": True if unpaired is None else bool(unpaired),
            "iotType": _ble_iot_type_from_code(type_code),
        })

    try:
        found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    except TypeError:
        devices = await BleakScanner.discover(timeout=timeout)
        for d in devices:
            name = (getattr(d, "name", None) or "").strip()
            if not name.startswith(TARGET_PREFIX):
                continue
            _add(name, getattr(d, "address", "") or "", True, 1)
        return entries

    if isinstance(found, dict):
        for _addr, pair in found.items():
            if not isinstance(pair, (tuple, list)) or len(pair) < 2:
                continue
            dev, adv = pair[0], pair[1]
            name = _ble_adv_name(dev, adv)
            by_name = bool(name) and name.startswith(TARGET_PREFIX)
            by_svc = _ble_adv_has_geofence_service(adv)
            if not (by_name or by_svc):
                continue
            unpaired, type_code = _ble_parse_geofence_mfg(adv)
            if not name:
                name = f"{TARGET_PREFIX}_{getattr(dev, 'address', '')}"
            _add(name, getattr(dev, "address", "") or "", unpaired, type_code)

    # Also include BLE-connected wheels currently notifying PAIRING.
    for info in list(lstBtConnectedDevices or []):
        if not isinstance(info, dict):
            continue
        if not info.get(CONNECT_STATUS):
            continue
        name = (info.get(CONNECT_NAME) or "").strip()
        addr = (info.get(CONNECT_ADR) or "").strip()
        state = None
        if addr:
            state = _ble_last_state.get(addr.strip().upper())
        if state is None and name:
            state = _ble_last_state.get(name)
        if state != cfg.CMD_BLE_PAIRING:
            continue
        _add(name, addr, True, 1)

    # Prefer unpaired / pairing first, then name.
    entries.sort(key=lambda e: (0 if e.get("unpaired") else 1, e.get("name") or ""))
    return entries
async def bt_pair_scan_for_android(android_from_id: str) -> int:
    """BLE-scan Pairing/advertising IoTs and publish #PAIR_SCAN list to the app."""
    global _ble_discover_paused

    from_id = (android_from_id or "").strip()
    enter_pair_mode(cfg.PAIR_MODE_SECONDS)
    printDebug("PAIR_SCAN: scanning for advertising / pairing IoTs…", True)
    _ble_discover_paused = True
    devices: list[dict] = []
    try:
        await asyncio.sleep(0.25)
        try:
            async with _get_ble_adapter_lock():
                devices = await _ble_scan_iot_adverts(timeout=5.0)
        except Exception as e:
            printDebug(f"PAIR_SCAN: BLE failed: {e}", cfg.PRINT_DEBUG_ERROR)
            devices = []
    finally:
        _ble_discover_paused = False

    # App Scan dialog: only unpaired / Pairing… IoTs (no already-paired clutter).
    out = [d for d in devices if d.get("unpaired")]

    printDebug(f"PAIR_SCAN: {len(out)} unpaired IoT(s) → app {from_id!r}", True)
    try:
        broker = globals().get("mqtt_broker")
        client = getattr(broker, "client", None) if broker is not None else None
        my_id = BT_NAME or getattr(broker, "client_id", "") or "base"
        topic = (
            f"{MqttService.MQTT_TOPIC_TO_ANDROID}/{from_id}"
            if from_id
            else MqttService.MQTT_TOPIC_TO_ANDROID
        )
        tx = {
            MqttService.MQTT_SETTING_FROM_DEVICE_ID: my_id,
            MqttService.MQTT_SETTING_TO_DEVICE_ID: from_id,
            MqttService.MQTT_SETTING_TOPIC: topic,
            MqttService.MQTT_SETTING_PAYLOAD: {"devices": out, "count": len(out)},
            MqttService.MQTT_SETTING_CMD: MqttService.MQTT_CMD_PAIR_SCAN,
        }
        if client is not None:
            client.publish(topic, json.dumps(tx))
            printDebug(f"MQTT TX: {tx}", cfg.PRINT_MQTT_COMMS)
        else:
            printDebug("PAIR_SCAN: no MQTT client to publish reply", cfg.PRINT_DEBUG_ERROR)
    except Exception as e:
        printDebug(f"PAIR_SCAN publish failed: {e}", cfg.PRINT_DEBUG_ERROR)
    return len(out)
async def bt_send_pair_ok(
    device,
    mon_doc_id: str,
    user_doc_id: str,
    iot_type: str = IOT_TYPE_WHEEL,
) -> bool:
    """Write pair:ok>monDocId>userDocId>iotType so the IoT leaves CASE_PAIR."""
    mon = (mon_doc_id or "").strip()
    user = (user_doc_id or "").strip()
    itype = (iot_type or IOT_TYPE_WHEEL).strip() or IOT_TYPE_WHEEL
    name = getattr(device, "name", "") or getattr(device, "address", "") or "?"
    if not mon:
        printDebug(f"ERROR: bt_send_pair_ok {name}: missing monDocId", cfg.PRINT_DEBUG_ERROR)
        return False
    client = bt_get_client(device)
    if client is None or not client.is_connected:
        printDebug(f"ERROR: bt_send_pair_ok {name}: not connected", cfg.PRINT_DEBUG_ERROR)
        return False
    cmd = f"pair:ok>{mon}>{user}>{itype}"
    try:
        await client.write_gatt_char(CHAR_UUID, cmd.encode(), response=True)
        printDebug(f"BLE ({name}): sent pair:ok mon={mon!r}", True)
        return True
    except Exception as e:
        printDebug(f"ERROR: bt_send_pair_ok {name}: {e}", cfg.PRINT_DEBUG_ERROR)
        return False
async def bt_finish_pair_from_found_monitor(message: dict) -> bool:
    """
    After Android #FOUND_MONITOR: connect over BLE, push wificred, send pair:ok.
    App Scan no longer uses phone BLE for pair:ok.
    """
    global WIFI_SSID, WIFI_PASSWORD, _ble_discover_paused

    to_id = (message.get(MqttService.MQTT_SETTING_TO_DEVICE_ID) or "").strip()
    payload = message.get(MqttService.MQTT_SETTING_PAYLOAD) or {}
    if not isinstance(payload, dict):
        payload = {}

    mon_doc = str(payload.get("monDocId") or "").strip()
    user_doc = str(payload.get("userDocId") or "").strip()
    iot_type = str(payload.get("iotType") or IOT_TYPE_WHEEL).strip() or IOT_TYPE_WHEEL
    ble_addr = str(payload.get("bleAddress") or "").strip()
    ble_name = to_id or str(payload.get("iotName") or payload.get("monitorId") or "").strip()

    if not mon_doc:
        printDebug("FOUND_MONITOR BLE finish: missing monDocId — skip", cfg.PRINT_DEBUG_ERROR)
        return False
    if not ble_name and not ble_addr:
        printDebug("FOUND_MONITOR BLE finish: no IoT name/address — skip", cfg.PRINT_DEBUG_ERROR)
        return False

    enter_pair_mode(cfg.PAIR_MODE_SECONDS)
    if ble_name:
        cfg.allow_iot_pair(ble_name, cfg.PAIR_MODE_SECONDS)
        add_paired_iot(ble_name=ble_name, ble_address=ble_addr)
    if ble_addr:
        cfg.allow_iot_pair(ble_addr, cfg.PAIR_MODE_SECONDS)

    if not WIFI_SSID:
        WIFI_SSID, WIFI_PASSWORD = WifiCredentials.load_saved_credentials()

    printDebug(
        f"FOUND_MONITOR BLE finish → {ble_name or ble_addr} mon={mon_doc!r}",
        True,
    )

    _ble_discover_paused = True
    _pair_connect_kw = dict(
        peer_is_advertising=True,
        find_timeout=2.5,
        connect_timeout=15.0,
        connect_gap=0.6,
    )
    try:
        async with _get_ble_adapter_lock():
            device = None
            already = _bt_client_by_addr(ble_addr) if ble_addr else None
            if already is not None and already.is_connected:
                class _Dev:
                    pass

                device = _Dev()
                device.address = ble_addr
                device.name = ble_name or ble_addr
                ok = True
            else:
                want_n = (ble_name or "").strip().upper()
                want_a = (ble_addr or "").strip().upper()
                if want_a:
                    class _Dev:
                        pass

                    device = _Dev()
                    device.address = ble_addr
                    device.name = ble_name or ble_addr
                else:
                    targets = await _ble_scan_iot_devices(timeout=3.0)
                    for d in targets:
                        dn = (getattr(d, "name", "") or "").strip().upper()
                        da = (getattr(d, "address", "") or "").strip().upper()
                        if want_n and dn == want_n:
                            device = d
                            break
                        if want_a and da == want_a:
                            device = d
                            break

                if device is None:
                    printDebug(
                        f"FOUND_MONITOR BLE finish: {ble_name or ble_addr} not found",
                        cfg.PRINT_DEBUG_ERROR,
                    )
                    return False

                ok = await bt_connect(device, **_pair_connect_kw)

            if not ok:
                printDebug(
                    f"FOUND_MONITOR BLE finish: connect failed {ble_name or ble_addr}",
                    cfg.PRINT_DEBUG_ERROR,
                )
                return False

            await bt_update_connection_status(device)
            try:
                if WIFI_SSID:
                    await bt_send_credentials(device, force=True)
                    await asyncio.sleep(0.12)
                sent = await bt_send_pair_ok(device, mon_doc, user_doc, iot_type)
                if sent:
                    name_out = getattr(device, "name", "") or ble_name
                    addr_out = getattr(device, "address", "") or ble_addr
                    add_paired_iot(ble_name=name_out, ble_address=addr_out)
                    # MQTT #PING can arrive before Firestore snapshot — accept until then
                    if name_out:
                        cfg.mark_iot_mqtt_pending(name_out)
                    if addr_out:
                        cfg.mark_iot_mqtt_pending(addr_out)
                    if ble_name and ble_name != name_out:
                        cfg.mark_iot_mqtt_pending(ble_name)
                return sent
            finally:
                # Pairing burst done — stay disconnected (MQTT is the live link)
                await bt_disconnect_device(device)
    except Exception as e:
        printDebug(f"FOUND_MONITOR BLE finish failed: {e}", cfg.PRINT_DEBUG_ERROR)
        return False
    finally:
        _ble_discover_paused = False
async def bt_force_send_wifi(to_id: str = "") -> int:
    """
    Force WiFi/MQTT creds over BLE to IoT(s).
    If to_id is set, only that BLE name; otherwise all currently BLE-connected IoTs.
    Opens the pair window so a late PAIRING notify can still receive creds.
    """
    target = (to_id or "").strip()
    enter_pair_mode(cfg.PAIR_MODE_SECONDS)
    sent = 0

    candidates = []
    for entry in list(lstBtConnectedDevices):
        name = (entry.get(CONNECT_NAME) or "").strip()
        addr = entry.get(CONNECT_ADR) or ""
        if not name or not addr:
            continue
        if target and name != target and name.upper() != target.upper():
            continue
        client = BT_CLIENTS.get(addr)
        if client is None or not client.is_connected:
            continue
        candidates.append((name, addr))

    if not candidates:
        print(
            f"SEND_WIFI: no BLE-connected IoT"
            + (f" matching {target!r}" if target else ""),
            flush=True,
        )
        return 0

    for name, addr in candidates:
        cfg.allow_iot_pair(addr, cfg.PAIR_MODE_SECONDS)
        cfg.allow_iot_pair(name, cfg.PAIR_MODE_SECONDS)

        class _Dev:
            pass

        dev = _Dev()
        dev.address = addr
        dev.name = name
        print(f"SEND_WIFI: forcing BLE creds → {name} ({addr})", flush=True)
        try:
            if await bt_send_credentials(dev, force=True):
                add_paired_iot(ble_address=addr, ble_name=name)
                sent += 1
        finally:
            await bt_disconnect_device(dev)

    print(f"SEND_WIFI: sent to {sent}/{len(candidates)} device(s)", flush=True)
    return sent
async def bt_broadcast_wifi_on_discover() -> int:
    """
    Android #DISCOVER: open pair window, scan for advertising iOT* devices,
    connect, and push WiFi/MQTT creds to each (no wait for PAIRING notify).

    Pauses the background bt_discover loop so BlueZ is not scanning while we
    connect — that race is the usual cause of "saw advert, connect failed".
    """
    global WIFI_SSID, WIFI_PASSWORD, _ble_discover_paused

    enter_pair_mode(cfg.PAIR_MODE_SECONDS)

    if not WIFI_SSID:
        WIFI_SSID, WIFI_PASSWORD = WifiCredentials.load_saved_credentials()
    if not WIFI_SSID:
        printDebug("DISCOVER: no saved WiFi SSID — cannot broadcast creds", True)
        return 0

    printDebug("DISCOVER: scanning for advertising IoTs to send WiFi creds…", True)
    _ble_discover_paused = True
    sent = 0
    try:
        # Let an in-flight BleakScanner.discover() finish and release the adapter
        await asyncio.sleep(1.0)
        try:
            async with _get_ble_adapter_lock():
                targets = await _ble_scan_iot_devices(timeout=8.0)
                if not targets:
                    printDebug(
                        "DISCOVER: no advertising IoTs found "
                        "(name or GeoFence service UUID)",
                        True,
                    )
                    return 0

                printDebug(f"DISCOVER: {len(targets)} advertising IoT(s)", True)
                for device in targets:
                    name = getattr(device, "name", "") or ""
                    addr = getattr(device, "address", "") or ""
                    cfg.allow_iot_pair(addr, cfg.PAIR_MODE_SECONDS)
                    cfg.allow_iot_pair(name, cfg.PAIR_MODE_SECONDS)
                    printDebug(
                        f"DISCOVER: connect + WiFi creds → {name} ({addr})",
                        True,
                    )

                    already = _bt_client_by_addr(addr)
                    if already is not None and already.is_connected:
                        ok = True
                        printDebug(
                            f"DISCOVER: reusing BLE link to {name}",
                            cfg.PRINT_DEBUG_BT,
                        )
                    else:
                        # Connect under same lock, using this scan's BLEDevice
                        ok = await bt_connect(
                            device, peer_is_advertising=False
                        )
                    await bt_update_connection_status(device)
                    if not ok:
                        printDebug(
                            f"DISCOVER: could not connect to {name}",
                            cfg.PRINT_DEBUG_ERROR,
                        )
                        continue
                    try:
                        if await bt_send_credentials(device, force=True):
                            add_paired_iot(ble_address=addr, ble_name=name)
                            sent += 1
                            printDebug(f"DISCOVER: sent WiFi creds to {name}", True)
                        else:
                            printDebug(
                                f"DISCOVER: failed to send creds to {name}",
                                cfg.PRINT_DEBUG_ERROR,
                            )
                    finally:
                        await bt_disconnect_device(device)
                    await asyncio.sleep(_BT_CONNECT_GAP_S)
        except Exception as e:
            printDebug(f"DISCOVER: BLE failed: {e}", cfg.PRINT_DEBUG_ERROR)
            return sent
    finally:
        _ble_discover_paused = False

    printDebug(f"DISCOVER: WiFi creds sent to {sent} IoT(s)", True)
    return sent
def bt_get_name():
    printDebug("Getting Bluetooth Name... ",cfg.PRINT_DEBUG_GENERAL)
    try:
        result = subprocess.run(
            ["bluetoothctl", "show"],
            capture_output=True,
            text=True,
            check=True
        )

        for line in result.stdout.splitlines():
            if "Alias:" in line:
                # Extract the name after 'Alias:'
                name = line.split("Alias:")[1].strip()
                printDebug(f"My Name: {name}",cfg.PRINT_DEBUG_GENERAL)
                return name
        printDebug("Bluetooth name not found",cfg.PRINT_DEBUG_GENERAL)
        return ""

    except Exception as e:
        printDebug(f"Error: bt_get_name(), {e}",cfg.PRINT_DEBUG_ERROR)
        return ""
def bt_get_client(device):
    """Return live BleakClient for device (address match is case-insensitive)."""
    addr = getattr(device, "address", "") or ""
    return _bt_client_by_addr(addr)
async def bt_notification_handler(sender, data):
    """Legacy unused; prefer per-device handler from bt_connect."""
    printDebug(f"[notify] {sender}: {data}", cfg.PRINT_DEBUG_GENERAL)
async def bt_on_iot_notify(device, data):
    """
    IoT → Base over BLE:
      PAIRING  — if paired or Android pair window open: send WiFi/MQTT creds;
                 else send SHOESH (IoT must stop MQTT to this base)
      WIFI_OK  — IoT accepted creds; stop BLE resends (frees RF for MQTT ping)
      IDLE     — IoT left pair mode; stop allowing creds for this device
    """
    try:
        text = data.decode("utf-8", errors="ignore").strip()
    except Exception:
        printDebug(f"BLE RX decode error from {getattr(device, 'name', '?')}", cfg.PRINT_DEBUG_BT)
        return

    if not text:
        return

    name = getattr(device, "name", "") or ""
    addr = getattr(device, "address", "") or ""
    cmd = text.split(":", 1)[0].strip().upper()

    #printDebug(f"BLE RX ({name}): {text}", cfg.PRINT_DEBUG_BT)

    state_cmds = {cfg.CMD_BLE_PAIRING, cfg.CMD_BLE_WIFI_OK, cfg.CMD_BLE_IDLE}
    state_changed = True
    if cmd in state_cmds:
        keys = []
        if addr:
            keys.append(addr.strip().upper())
        if name:
            keys.append(name.strip())
        if not keys:
            keys = ["?"]
        prev = None
        for k in keys:
            if k in _ble_last_state:
                prev = _ble_last_state[k]
                break
        state_changed = prev != cmd
        for k in keys:
            _ble_last_state[k] = cmd
        if not state_changed:
            if cmd == cfg.CMD_BLE_IDLE:
                return
            if cmd == cfg.CMD_BLE_WIFI_OK:
                return

    if cmd == cfg.CMD_BLE_PAIRING:
        enter_pair_mode(cfg.PAIR_MODE_SECONDS)

        # Remaining time in the Android pair window
        remaining = max(1, int(cfg.pair_mode_until - time.monotonic()))
        cfg.allow_iot_pair(addr, remaining)
        cfg.allow_iot_pair(name, remaining)
        if state_changed:
            printDebug(f"BLE ({name}): PAIRING", True)

        if await bt_send_credentials(device):
            add_paired_iot(ble_address=addr, ble_name=name)
            if state_changed:
                printDebug(f"BLE ({name}): Sent Credentials (Waiting for WIFI_OK)", True)
        return

    if cmd == cfg.CMD_BLE_WIFI_OK:
        # Stop BLE credential writes; keep MQTT accepted until Firestore snapshot
        cfg.clear_iot_pair(ble_address=addr, ble_name=name)
        cfg.mark_iot_mqtt_pending(name)
        cfg.mark_iot_mqtt_pending(addr)
        printDebug(f"BLE ({name}): WIFI_OK — disconnecting", True)
        await bt_disconnect_device(ble_address=addr, ble_name=name)
        return

    if cmd == cfg.CMD_BLE_IDLE:
        cfg.clear_iot_pair(ble_address=addr, ble_name=name)
        printDebug(f"BLE ({name}): IDLE — disconnecting", True)
        await bt_disconnect_device(ble_address=addr, ble_name=name)
        return

async def main():
    global WIFI_SSID, WIFI_PASSWORD, BT_NAME, IP_ADDRESS
    global mqtt_broker, new_operator_data_available, _new_operator_data_since
    global _pair_busy, _pair_from_device_id, _pair_to_device_id

    casePtr = 0

    while True:
        match casePtr:

            # Get Unit Name
            case 0:
                printDebug(f"Starting Service ...", True)

                BT_NAME = bt_get_name()
                printDebug(f"Bluetooth name: {BT_NAME}", True)
                printDebug(f"\nBLE ID: {BT_NAME}", cfg.PRINT_DEBUG_BT)
                _load_paired_iots()
                casePtr+=1
            
            # Connect LAN / Wifi
            case 1:
                if(args.wifi):
                    if args.newcreds:
                        # Interactive one-shot only (exits process if verify fails)
                        WIFI_SSID, WIFI_PASSWORD = WifiCredentials.get_credentials(
                            new_creds=True,
                        )
                    else:
                        WIFI_SSID, WIFI_PASSWORD = WifiCredentials.load_saved_credentials()

                    if not WIFI_SSID:
                        printDebug(
                            "No saved WiFi SSID — use Set Wifi Credentials, then restart.",
                            True,
                        )
                        await asyncio.sleep(10)
                        # Stay on case 1
                    else:
                        printDebug(f"Saved WiFi SSID: {_normalize_ssid(WIFI_SSID)}", True)
                        current_ssid = checkWifiConnection(quiet=True)
                        if current_ssid:
                            printDebug(
                                f"Raspberry Pi connected WiFi SSID: {_normalize_ssid(current_ssid)}",
                                True,
                            )
                            if not wifi_ssids_match(WIFI_SSID, current_ssid):
                                printDebug(
                                    f"WiFi SSID MISMATCH: saved '{_normalize_ssid(WIFI_SSID)}' "
                                    f"but Pi is on '{_normalize_ssid(current_ssid)}' "
                                    "— reconnecting to saved network...",
                                    True,
                                )
                        else:
                            printDebug(
                                "Raspberry Pi connected WiFi SSID: (none) — "
                                "could not read association (will test saved credentials)",
                                True,
                            )

                        printDebug(
                            f"Testing WiFi credentials for WiFi SSID '{_normalize_ssid(WIFI_SSID)}'...",
                            True,
                        )
                        ok = await asyncio.to_thread(
                            WifiCredentials.verify_wifi_credentials,
                            WIFI_SSID,
                            WIFI_PASSWORD,
                            20,
                            INTERFACE_WIFI,
                            False,
                        )
                        if not ok:
                            printDebug(
                                f"WiFi credentials WRONG for WiFi SSID '{_normalize_ssid(WIFI_SSID)}' "
                                "(or network out of range). "
                                "Fix with Set Wifi Credentials, then restart.",
                                True,
                            )
                            await asyncio.sleep(15)
                            # Stay on case 1 — keep retrying / keep message visible
                        else:
                            IP_ADDRESS = get_local_ip_address(INTERFACE_WIFI)
                            wifiname = checkWifiConnection(quiet=True)
                            if not wifiname or not IP_ADDRESS or IP_ADDRESS == "0.0.0.0":
                                printDebug(
                                    f"WiFi joined '{_normalize_ssid(WIFI_SSID)}' but no IP yet — retrying...",
                                    True,
                                )
                                await asyncio.sleep(5)
                            elif not wifi_ssids_match(WIFI_SSID, wifiname):
                                printDebug(
                                    f"WiFi SSID MISMATCH after connect: "
                                    f"saved '{_normalize_ssid(WIFI_SSID)}' "
                                    f"but Pi is on '{_normalize_ssid(wifiname)}' — retrying...",
                                    True,
                                )
                                await asyncio.sleep(5)
                            else:
                                casePtr += 1
                                printDebug(
                                    f"WiFi SSID match OK — saved and connected "
                                    f"'{_normalize_ssid(WIFI_SSID)}'",
                                    True,
                                )
                                printDebug(
                                    f"WiFi OK — WiFi SSID '{_normalize_ssid(WIFI_SSID)}' "
                                    f"IP {IP_ADDRESS}",
                                    True,
                                )
                                printDebug(f"Connected IP: {IP_ADDRESS}", True)
                else:
                   IP_ADDRESS = get_local_ip_address(INTERFACE_ETH)
                   if not IP_ADDRESS or IP_ADDRESS == "0.0.0.0":
                       printDebug(
                           "LAN not available — will not continue until connected",
                           cfg.PRINT_DEBUG_ERROR,
                       )
                       await asyncio.sleep(5)
                       # Stay on case 1
                   else:
                       printDebug(f"Service Running on LAN: {IP_ADDRESS}", True)
                       printDebug(f"Connected IP: {IP_ADDRESS}", True)
                       casePtr+=1
            
            # Save IP to Firestore + start cloud listeners (needs network)
            case 2:
                printDebug("case 2: sync IP + start cloud listeners", cfg.PRINT_DEBUG_GENERAL)
                try:
                    if(fire_sync_ip_address(IP_ADDRESS)):
                        printDebug(f"Update Firestore IP: {IP_ADDRESS}",cfg.PRINT_DEBUG_GENERAL)
                except Exception as e:
                    printDebug(f"fire_sync_ip_address failed: {e}", cfg.PRINT_DEBUG_ERROR)

                # Start listeners after network is up (UID from prior CONNECT_BASE, if any)
                user_id = read_user_id_from_file()
                printDebug(f"calling start_monitors_listener with user_id={user_id!r}", cfg.PRINT_DEBUG_GENERAL)
                start_operators_version_listener(user_id)
                if start_monitors_listener(user_id):
                    printDebug(f"Monitors listener started (uid len={len(str(user_id))})", True)
                elif not user_id:
                    printDebug(
                        "Monitors listener not started: no saved UID — connect Android app to BASE",
                        True,
                    )
                casePtr+=1
            
            # Get Wifi Credentials (for BLE share to IoTs; already done in case 1 if --wifi)
            case 3:
                if not WIFI_SSID:
                    WIFI_SSID, WIFI_PASSWORD = WifiCredentials.load_saved_credentials()

                saved = _normalize_ssid(WIFI_SSID)
                connected = _normalize_ssid(get_connected_wifi_ssid(INTERFACE_WIFI))
                printDebug(f"Saved SSID: {saved or '(none)'}", True)
                printDebug(f"My SSID: {connected or '(none)'}", True)
                if not connected:
                    printDebug(
                        "My SSID lookup returned none — check nmcli on wlan0 "
                        "(active connection / wifi radio)",
                        True,
                    )
                if saved and connected and not wifi_ssids_match(WIFI_SSID, connected):
                    printDebug("WiFi SSID MISMATCH", True)
                    printDebug(
                        f"SSID compare detail: saved={_ssid_debug(WIFI_SSID)} "
                        f"connected={_ssid_debug(connected)}",
                        True,
                    )
                elif saved and connected:
                    printDebug(f"WiFi SSID OK: '{saved}'", True)
                #print(f"Password: {WIFI_PASSWORD}") 
                casePtr+=1

            # Discover Bluetooth iOT Devices
            # Send Wifi Credentials
            case 4:
                asyncio.create_task(bt_discover())
                casePtr+=1

            # Start MQTT Service
            case 5:
                mqtt_user, mqtt_pass = MqttCredentials.get_role_credentials("base")
                mqtt_broker = MqttService.MqttServer(
                     client_id = BT_NAME,
                     broker_ip = IP_ADDRESS,
                     mqtt_username = mqtt_user,
                     mqtt_password = mqtt_pass,
                )
                
                await mqtt_broker.connectMqtt()
                casePtr+=1
            
            # Idle
            case 6:
                global _wifi_watchdog_next
                await asyncio.sleep(0.1)

                # Periodic WiFi watchdog (wifi mode only)
                if args.wifi:
                    now = time.monotonic()
                    if now >= _wifi_watchdog_next:
                        _wifi_watchdog_next = now + WIFI_WATCHDOG_INTERVAL_S
                        #await ensure_wifi_connected()

                # New Operator Data Available (debounce burst of version bumps)
                if new_operator_data_available:
                    age = time.monotonic() - float(_new_operator_data_since or 0.0)
                    if age >= _NEW_DATA_DEBOUNCE_S:
                        new_operator_data_available = False
                        _new_operator_data_since = 0.0
                        mqtt_broker.broadcastNewDataAvailable(IOT_TYPE_WHEEL)
                        printDebug("New data available", cfg.PRINT_DEBUG_GENERAL)

                try:
                    if not mqtt_broker.queue.empty():
                        message = mqtt_broker.queue.get_nowait()

                        command = message.get(MqttService.MQTT_SETTING_CMD, "")
                        payload = message.get(MqttService.MQTT_SETTING_PAYLOAD, {})
                        
                        # IOT Data
                        if command == MqttService.MQTT_CMD_IOT_DATA:
                            iot_device_id = message.get(MqttService.MQTT_SETTING_FROM_DEVICE_ID, "")
                            asyncio.create_task(
                                asyncio.to_thread(fire_write_iot_data, payload, iot_device_id)
                            )

                        # Unpaired IoT #PING → SHOESH over BLE (stop MQTT to this base)
                        elif command == cfg.CMD_BLE_SHOESH:
                            iot_id = message.get(MqttService.MQTT_SETTING_FROM_DEVICE_ID, "")
                            sent = await bt_send_shoesh_to_iot(iot_id)
                            if sent:
                                printDebug(
                                    f"IoT {iot_id!r} is not registered — sent BLE {cfg.CMD_BLE_SHOESH}",
                                    True,
                                )

                        # PAIR — open pair window + push WiFi creds to all advertising IoTs
                        elif command == MqttService.MQTT_CMD_DISCOVERY:
                            asyncio.create_task(bt_broadcast_wifi_on_discover())

                        # FOUND_MONITOR — BLE wificred + pair:ok (Scan dialog path)
                        elif command == MqttService.MQTT_CMD_FOUND_MONITOR:
                            _pair_busy = True
                            _pair_from_device_id = message.get(MqttService.MQTT_SETTING_FROM_DEVICE_ID, "")
                            _pair_to_device_id = message.get(MqttService.MQTT_SETTING_TO_DEVICE_ID, "")
                            
                            asyncio.create_task(
                                bt_finish_pair_from_found_monitor(message)
                            )

                        # PING — End of PAIR (Send PAIR_RESULT to Android)
                        elif command == MqttService.MQTT_CMD_PING:     
                            if _pair_busy:
                                _pair_busy = False
                                asyncio.create_task(
                                    _send_pair_result_to_android(_pair_from_device_id, _pair_to_device_id, "OK")
                                )

                        # Pair Scan — BLE list of advertising / Pairing IoTs for app picker
                        elif command == MqttService.MQTT_CMD_PAIR_SCAN:
                            android_id = message.get(
                                MqttService.MQTT_SETTING_FROM_DEVICE_ID, ""
                            ) or ""
                            asyncio.create_task(bt_pair_scan_for_android(android_id))

                        # Force BLE WiFi/MQTT credentials to IoT(s)
                        elif command == MqttService.MQTT_CMD_SEND_WIFI:
                            to_id = message.get(MqttService.MQTT_SETTING_TO_DEVICE_ID, "") or ""
                            asyncio.create_task(bt_force_send_wifi(to_id))

                        # Unpair — remove IoT from local paired list; SHOESH over BLE if connected
                        elif command == MqttService.MQTT_CMD_UNPAIR_MONITOR:
                            to_id = (
                                message.get("_unpair_name")
                                or message.get(MqttService.MQTT_SETTING_TO_DEVICE_ID, "")
                                or ""
                            )
                            paired_addr = message.get("_unpair_addr") or ""
                            if not paired_addr:
                                paired_addr = find_paired_iot_address(
                                    ble_name=to_id, ble_address=to_id
                                )
                            # MQTT callback already removed when possible; retry if needed.
                            removed = remove_paired_iot_by_any_id(to_id)
                            printDebug(
                                f"UNPAIR_MONITOR: ble_name={to_id!r} addr={paired_addr!r} "
                                f"removed={removed}",
                                True,
                            )
                            if to_id or paired_addr:
                                asyncio.create_task(
                                    bt_send_shoesh_to_iot(to_id, ble_address=paired_addr)
                                )

                        # Unpair All — clear paired list; SHOESH each over BLE if connected
                        elif command == MqttService.MQTT_CMD_UNPAIR_ALL:
                            removed = message.get("_unpaired_entries")
                            if not isinstance(removed, list):
                                removed = clear_all_paired_iots()
                            else:
                                # List already cleared in MQTT callback
                                pass
                            printDebug(
                                f"UNPAIR_ALL: removed={len(removed)}",
                                True,
                            )
                            for entry in removed:
                                name = (entry.get("ble_name") or "").strip()
                                addr = (entry.get("ble_address") or "").strip()
                                if name or addr:
                                    asyncio.create_task(
                                        bt_send_shoesh_to_iot(name, ble_address=addr)
                                    )

                        # Connect Base
                        elif command == MqttService.MQTT_CMD_CONNECT_BASE:
                            iot_type = payload.get(MqttService.MQTT_SETTING_IOT_TYPE, "")
                            uid = _resolve_uid_from_payload(payload)
                            printDebug(f"CONNECT_BASE: iotType={iot_type!r} uid={uid!r} (len={len(uid)})", cfg.PRINT_DEBUG_GENERAL)

                            if len(uid) >= 28:
                                write_user_id_to_file(uid)
                                start_operators_version_listener(uid)
                                start_monitors_listener(uid)
                            else:
                                printDebug(
                                    "CONNECT_BASE: no valid userId/userDocId in payload — "
                                    "monitors listener not started",
                                    cfg.PRINT_DEBUG_ERROR,
                                )
                     
                        # Sync IOT
                        elif command == MqttService.MQTT_CMD_SYNC:
                            from_id = message.get(MqttService.MQTT_SETTING_FROM_DEVICE_ID, "")
                            iot_type = payload.get(MqttService.MQTT_SETTING_IOT_TYPE, "")
                            iot_operator_version = payload.get(MqttService.MQTT_SETTING_OPERATORS_VERSION, "")
                            
                            # Sync Operators — push cloud→IoT or pull IoT→cloud when wheel is newer
                            if iot_type == IOT_TYPE_WHEEL and from_id:
                                sync_result = fire_sync_operator_list(iot_operator_version)
                                if sync_result == SYNC_OPS_PUSH:
                                    operators = read_local_operators_from_file()
                                    if operators:
                                        ver = read_local_operators_ver_from_file()
                                        if ver is None:
                                            ver = operators_version
                                        if _should_push_operators_to_device(from_id, ver):
                                            mqtt_broker.sendOperators(
                                                operators, ver, to_device_id=from_id
                                            )
                                            _record_operators_pushed(from_id, ver)
                                elif sync_result == SYNC_OPS_PULL:
                                    printDebug(
                                        f"Requesting operators from IoT {from_id!r}",
                                        cfg.PRINT_DEBUG_OPERATOR,
                                    )
                                    mqtt_broker.requestOperators(from_id)

                        # Operators from IoT (after #REQ_OPERATORS / BLE-updated tags)
                        elif command == MqttService.MQTT_CMD_OPERATOR_DATA:
                            from_id = message.get(MqttService.MQTT_SETTING_FROM_DEVICE_ID, "")
                            if not isinstance(payload, dict):
                                payload = {}
                            ops_list = payload.get(MqttService.MQTT_SETTING_OPERATORS_LIST, [])
                            ops_ver = payload.get(MqttService.MQTT_SETTING_OPERATORS_VERSION, "")
                            asyncio.create_task(
                                asyncio.to_thread(
                                    fire_apply_iot_operators, ops_list, ops_ver, from_id
                                )
                            )
                     
                except Empty:
                    pass
    
            case _:
                await asyncio.sleep(10)

if __name__ == "__main__":
    asyncio.run(main())


