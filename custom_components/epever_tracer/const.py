from __future__ import annotations

DOMAIN = "epever_tracer"

CONF_HOST = "host"
CONF_PORT = "port"
CONF_UNIT_ID = "unit_id"
CONF_LOCATION = "location"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_TIMEOUT = "timeout"
CONF_RETRIES = "retries"
CONF_INTER_DELAY_MS = "inter_request_delay_ms"
CONF_DEVICE_TYPE = "device_type"
# When True each Modbus call opens + closes its own TCP connection.
# Mandatory when multiple HA instances (or other Modbus clients) access
# the same RS-485 gateway — prevents cross-process response contamination.
CONF_CONNECT_PER_TRANSACTION = "connect_per_transaction"

# Safety: runtime gate for ANY Modbus write operations
CONF_WRITE_ENABLED = "write_enabled"

DEFAULT_PORT = 502
DEFAULT_SCAN_INTERVAL = 10  # seconds
DEFAULT_TIMEOUT = 2.0       # seconds
DEFAULT_RETRIES = 2
DEFAULT_INTER_DELAY_MS = 120  # ms (safe for TCP306 gateway)
DEFAULT_CONNECT_PER_TRANSACTION = True  # safe default for shared gateways

# ---------------------------------------------------------------------------
# Device types
# ---------------------------------------------------------------------------
DEVICE_TYPE_CHARGER  = "charger"   # Tracer AN series — MPPT solar charge controller (5420AN, 8420AN)
DEVICE_TYPE_INVERTER = "inverter"  # IPower IP / IP-Plus / NP series — pure-sine inverter (IP5000-42-Plus)

DEVICE_TYPE_OPTIONS = [DEVICE_TYPE_CHARGER, DEVICE_TYPE_INVERTER]

# Default Modbus unit IDs per EPEVER documentation
DEFAULT_UNIT_ID_CHARGER  = 1
DEFAULT_UNIT_ID_INVERTER = 3

PLATFORMS = ["sensor", "binary_sensor", "switch", "number", "select", "button"]

# ---------------------------------------------------------------------------
# Charger RTC registers (B-Series V2.3 spec, FC03/FC16)
# All three registers must be written together as a 3-register block.
# ---------------------------------------------------------------------------
# 0x9013  D15-D8 = minute (0-59)   D7-D0 = second (0-59)
# 0x9014  D15-D8 = day   (1-31)    D7-D0 = hour   (0-23)
# 0x9015  D15-D8 = year  (0-99)    D7-D0 = month  (1-12)
CHARGER_RTC_BASE = 0x9013
CHARGER_RTC_LEN  = 3

# ---------------------------------------------------------------------------
# CHARGER — Tracer AN (5420AN / 8420AN) register blocks
# ---------------------------------------------------------------------------
# All addresses are PDU addresses in hexadecimal (B-Series Modbus Spec V2.3).
# Blocks kept small for TCP306 gateway stability.

CHARGER_INPUT_BLOCKS = [
    # Rated data (read-only) — 0x3000..0x3008 + 0x300E
    (0x3000, 9),   # 3000..3008  PV rated V/I/P(L/H), Bat rated V/I/P(L/H), charging mode
    (0x300E, 1),   # 300E        Rated load output current

    # Real-time data — PV + battery charging
    (0x3100, 8),   # 3100..3107  PV V/I/P(L/H), Battery charging V/I/P(L/H)

    # Real-time data — load + temperatures + SOC
    (0x310C, 6),   # 310C..3111  Load V/I/P(L/H), Battery temp, Device temp
    (0x311A, 2),   # 311A..311B  Battery SOC, Remote battery temp
    (0x311D, 1),   # 311D        Battery real rated voltage (skip reserved 0x311C)

    # Real-time status registers
    (0x3200, 3),   # 3200..3202  Battery status, Charging status, Discharging status

    # Statistical parameters — daily min/max
    (0x3300, 4),   # 3300..3303  PV voltage max/min today, Battery voltage max/min today

    # Statistical parameters — energy counters
    (0x3304, 16),  # 3304..3313  Consumed & generated energy (today/month/year/total)

    # Statistical parameters — battery V/I (live, in stat block)
    (0x331A, 3),   # 331A..331C  Battery voltage, Battery current L/H (signed 32-bit)
]

CHARGER_HOLDING_BLOCKS = [
    (0x9000, 15),  # 9000..900E  Battery type + all charge/discharge voltage thresholds
    (0x9017, 4),   # 9017..901A  Battery temp upper/lower + device temp upper + recovery
    (0x9063, 1),   # 9063        Backlight time (seconds)
    (0x9067, 1),   # 9067        Battery rated voltage code (0=auto, 1=12V, 2=24V, …)
    (0x906B, 2),   # 906B..906C  Equalize charging duration + Boost charging duration (minutes)
    (0x9070, 1),   # 9070        Battery management mode / Li-ion protect flag
    # Load output control & timing
    (0x903D, 3),   # 903D load mode / 903E working time 1 / 903F working time 2
    (0x9042, 12),  # 9042-9044 turn-on 1 (s/m/h), 9045-9047 turn-off 1 (s/m/h)
                   # 9048-904A turn-on 2 (s/m/h), 904B-904D turn-off 2 (s/m/h)
    (0x9065, 1),   # 9065 length of night (D15-D8=h, D7-D0=m)
    (0x9069, 1),   # 9069 load timing control selection (0=timer1 only, 1=both)
]

# Battery parameter block constants (charger only)
BATTERY_BLOCK_BASE = 0x9000
BATTERY_BLOCK_LEN  = 15   # 0x9000..0x900E inclusive
BATTERY_TYPE_REGISTER          = 0x9000
BATTERY_RATED_VOLTAGE_REGISTER = 0x9067

# Load control register constants
LOAD_CTRL_MODE_REGISTER = 0x903D
LOAD_TIMER_SEL_REGISTER = 0x9069

# Load controlling mode options (register 0x903D)
LOAD_CTRL_MODE_OPTIONS = {
    0: "manual",
    1: "light_on_off",
    2: "light_on_timer",
    3: "time_control",
}

# ---------------------------------------------------------------------------
# Charger coil registers (FC=01 read / FC=05 write)  — B-Series V2.3 spec
# ---------------------------------------------------------------------------
CHARGER_COIL_CHARGING_ON_OFF  = 0x00  # H1:  1=charging device on,   0=off
CHARGER_COIL_OUTPUT_MODE      = 0x01  # H2:  1=manual output control, 0=auto
CHARGER_COIL_LOAD_MANUAL      = 0x02  # H3:  manual mode — 1=load on, 0=off
CHARGER_COIL_RESTORE_DEFAULTS = 0x0D  # H20: 1=restore system defaults (momentary trigger)
CHARGER_COIL_CLEAR_ENERGY     = 0x0E  # H21: 1=clear energy statistics (momentary trigger)

# Coordinator data-dict keys for charger coil state cache
CHARGER_COIL_KEY_CHARGING = "coil_chg_on"
CHARGER_COIL_KEY_OUT_MODE = "coil_out_mode"
CHARGER_COIL_KEY_LOAD_MAN = "coil_load_man"

# ---------------------------------------------------------------------------
# INVERTER — IPower IP / IP-Plus / NP series register blocks
# ---------------------------------------------------------------------------
# Per protocol V1.0: 0x902F..0x9036 MUST be written as one 8-register block.
# IP (non-Plus) units may return 0 for 0x3108..0x310B — safe to read.

INVERTER_INPUT_BLOCKS = [
    (0x3108, 8),   # 3108..310F  Input V/I/P(L/H), Output V/I/P(L/H)
    (0x3111, 2),   # 3111..3112  Device temp, Heat-sink temp
    (0x3202, 1),   # 3202        Status register
]

INVERTER_HOLDING_BLOCKS = [
    (0x902F, 8),   # 902F..9036  Under/over-voltage protection thresholds (write as one block)
    (0x9022, 1),   # 9022        Output AC voltage setting (IP-Plus / NP4000-22 / NP5000-42 only)
    (0x9023, 1),   # 9023        Output AC frequency setting (same models)
]

# Inverter voltage-threshold block constants
INVERTER_VBLOCK_BASE = 0x902F
INVERTER_VBLOCK_LEN  = 8   # 902F..9036 (inclusive)

# Coil registers (FC=01 read / FC=05 write)
INVERTER_COIL_LOCAL_REMOTE = 0x11   # 1=remote control, 0=local
INVERTER_COIL_ON_OFF       = 0x0F   # 1=output on, 0=off (remote mode only)
INVERTER_COIL_CLEAR_FAULTS = 0x13   # 1=clear current + historical faults
INVERTER_COIL_POWER_SAVING = 0x04   # 1=power-saving mode (SHI series only)

# Discrete input (FC=02, read-only)
INVERTER_DISCRETE_OVER_TEMP = 0x2000  # 1=over-temperature, 0=normal

# ---------------------------------------------------------------------------
# Shared lookup maps
# ---------------------------------------------------------------------------

CHARGING_MODE_MAP = {
    0: "none",
    1: "float",
    2: "boost",
    3: "equalize",
}

# ---------------------------------------------------------------------------
# Charger status bit-field maps
# ---------------------------------------------------------------------------

# 0x3200 D3:D0 — battery voltage state
BAT_VOLT_STATUS_MAP = {
    0: "normal",
    1: "over_voltage",
    2: "under_voltage",
    3: "over_discharge",
    4: "fault",
}

# 0x3200 D7:D4 — battery temperature state
BAT_TEMP_STATUS_MAP = {
    0: "normal",
    1: "over_temp",
    2: "low_temp",
}

# 0x3201 D15:D14 — charging equipment input voltage state
INPUT_VOLTAGE_STATUS_MAP = {
    0: "normal",
    1: "no_input_power",
    2: "higher_input_voltage",
    3: "input_voltage_error",
}

# 0x3202 D15:D14 — discharging equipment input voltage state
DISCHARGE_INPUT_VOLTAGE_STATUS_MAP = {
    0: "normal",
    1: "low",
    2: "high",
    3: "no_access",
}

# 0x3202 D13:D12 — output power level (charger discharging / inverter)
OUTPUT_POWER_MAP = {
    0: "light",
    1: "moderate",
    2: "rated",
    3: "overload",
}

# ---------------------------------------------------------------------------
# Inverter status bit-field maps
# ---------------------------------------------------------------------------

# 0x3202 D15:D14 — inverter input voltage state
INVERTER_INPUT_VOLTAGE_STATUS_MAP = {
    0: "normal",
    1: "low_input_voltage",
    2: "high_input_voltage",
    3: "no_input_power",
}

# 0x3202 D13:D12 — inverter output power level
INVERTER_OUTPUT_POWER_MAP = {
    0: "light_load",
    1: "medium_load",
    2: "nominal_load",
    3: "overload",
}

# ---------------------------------------------------------------------------
# Select-entity option maps
# ---------------------------------------------------------------------------

BATTERY_TYPE_OPTIONS = {
    0: "user_defined",
    1: "sealed",
    2: "gel",
    3: "flooded",
}

BATTERY_RATED_VOLTAGE_OPTIONS = {
    0: "auto",
    1: "12v",
    2: "24v",
    3: "36v",
    4: "48v",
}

# Inverter AC voltage options — raw register value = V * 100
INVERTER_AC_VOLTAGE_OPTIONS = {
    11000: "110V",
    12000: "120V",
    22000: "220V",
    23000: "230V",
}

# Inverter AC frequency options — raw register value = Hz * 100
INVERTER_AC_FREQ_OPTIONS = {
    5000: "50Hz",
    6000: "60Hz",
}

# Charger: battery management mode / Li-ion protect (0x9070)
# 0 = voltage compensation mode  (shown as "Li-ion Protect: Disable" in cloud)
# 1 = SOC mode                   (shown as "Li-ion Protect: Enable"  in cloud)
BATTERY_MANAGEMENT_MODE_OPTIONS = {
    0: "voltage_compensation",
    1: "soc",
}
