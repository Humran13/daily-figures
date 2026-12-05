"""
Parsers for the first supported time-clock export format (ZKTeco-style
device, serial prefix "CKO…"). Kept free of Flask/DB so another device
format can be added later as one more parser returning the same shapes.

USER FILE (``user.dat``) — fixed-size BINARY records, 72 bytes each,
little-endian, reverse-engineered from the supplied sample (96 records):

    offset  size  field
    0       2     internal device index ("uid", uint16)
    2       1     privilege (0 = normal user, 14 = device admin)
    3       8     password (unused here, never read)
    11      24    employee name, NUL-padded
    35      4     card number (uint32, unused)
    39      1     group
    40      2     timezone mask (unused)
    42      6     reserved
    48      24    USER ID / PIN as ASCII, NUL-padded  <- the stable key that
                  the attendance log refers to

ATTENDANCE LOG (``*_attlog.dat``) — plain text, CRLF, one TAB-separated
record per line, six fields:

    USER_ID (space padded)  TIMESTAMP  verify_mode  STATUS  field5  field6

Device status 0 = check-in, 1 = check-out. That reading is inferred from
the supplied device logs and the reference report, not guaranteed for
every device, so every other status value is kept and flagged as
unsupported instead of being given an invented meaning.

BIOMETRIC TEMPLATE files (``biotemplate.dat``) hold fingerprint data. They
are never needed for attendance, so nothing here decodes, stores or logs
their content — they are recognised by name only.
"""
import re
import struct
from dataclasses import dataclass, field
from datetime import datetime

USER_RECORD_SIZE = 72
USER_NAME_OFFSET, USER_NAME_LENGTH = 11, 24
USER_ID_OFFSET, USER_ID_LENGTH = 48, 24
USER_PRIVILEGE_OFFSET = 2

STATUS_CHECK_IN = 0
STATUS_CHECK_OUT = 1
SUPPORTED_STATUSES = (STATUS_CHECK_IN, STATUS_CHECK_OUT)

KIND_USERS = "users"
KIND_ATTENDANCE = "attendance"
KIND_TEMPLATE = "biometric_template"
KIND_UNKNOWN = "unknown"

MAX_USER_FILE_BYTES = 2 * 1024 * 1024
MAX_ATTENDANCE_FILE_BYTES = 20 * 1024 * 1024

_TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
_USER_ID_RE = re.compile(r"^[0-9A-Za-z._-]{1,24}$")


class AttendanceFileError(ValueError):
    pass


@dataclass
class DeviceUser:
    user_id: str
    name: str
    privilege: int = 0
    record_no: int = 0


@dataclass
class UserFileResult:
    users: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


@dataclass
class RawPunch:
    user_id: str
    punched_at: datetime  # naive device-local time (Africa/Kampala); never converted
    verify_mode: int
    status: int
    field5: int
    field6: int
    line_no: int
    raw_line: str

    @property
    def identity(self):
        return (self.user_id, self.punched_at, self.status, self.verify_mode, self.field5, self.field6)


@dataclass
class AttendanceFileResult:
    punches: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    unsupported_status_counts: dict = field(default_factory=dict)


def normalize_name(raw):
    """Collapse NUL padding and runs of whitespace; never changes capitalisation."""
    return " ".join(raw.replace("\x00", " ").split())


def parse_user_file(data):
    result = UserFileResult()
    if not data:
        result.errors.append("The employee file is empty.")
        return result
    if len(data) % USER_RECORD_SIZE:
        result.errors.append(
            f"Not a recognised employee file: size {len(data)} bytes is not a multiple of "
            f"{USER_RECORD_SIZE}-byte records."
        )
        return result
    seen = {}
    for index in range(len(data) // USER_RECORD_SIZE):
        record = data[index * USER_RECORD_SIZE:(index + 1) * USER_RECORD_SIZE]
        number = index + 1
        raw_id = record[USER_ID_OFFSET:USER_ID_OFFSET + USER_ID_LENGTH].split(b"\x00")[0]
        try:
            user_id = raw_id.decode("ascii").strip()
        except UnicodeDecodeError:
            result.errors.append(f"Record {number}: User ID is not plain text.")
            continue
        if not user_id:
            continue  # an unused slot on the device
        if not _USER_ID_RE.match(user_id):
            result.errors.append(f"Record {number}: invalid User ID {user_id!r}.")
            continue
        raw_name = record[USER_NAME_OFFSET:USER_NAME_OFFSET + USER_NAME_LENGTH].split(b"\x00")[0]
        name = normalize_name(raw_name.decode("utf-8", errors="replace"))
        if not name:
            result.warnings.append(f"Record {number}: User ID {user_id} has no name on the device.")
        privilege = struct.unpack_from("<B", record, USER_PRIVILEGE_OFFSET)[0]
        if user_id in seen:
            result.warnings.append(f"Record {number}: User ID {user_id} appears twice; the later record is used.")
        seen[user_id] = DeviceUser(user_id=user_id, name=name, privilege=privilege, record_no=number)
    if not seen and not result.errors:
        result.errors.append("The employee file contains no employees.")
    result.users = list(seen.values())
    return result


def parse_attendance_file(data):
    result = AttendanceFileResult()
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        result.errors.append("Not a recognised attendance log: the file is not plain text.")
        return result
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 6:
            result.errors.append(f"Line {line_no}: expected 6 tab-separated fields, found {len(fields)}.")
            continue
        user_id = fields[0].strip()
        if not _USER_ID_RE.match(user_id):
            result.errors.append(f"Line {line_no}: invalid User ID {fields[0]!r}.")
            continue
        try:
            punched_at = datetime.strptime(fields[1].strip(), _TIMESTAMP_FORMAT)
            verify_mode, status, field5, field6 = (int(f.strip()) for f in fields[2:6])
        except ValueError:
            result.errors.append(f"Line {line_no}: invalid timestamp or number.")
            continue
        if status not in SUPPORTED_STATUSES:
            result.unsupported_status_counts[status] = result.unsupported_status_counts.get(status, 0) + 1
        result.punches.append(RawPunch(user_id, punched_at, verify_mode, status, field5, field6, line_no, line))
    for status, count in sorted(result.unsupported_status_counts.items()):
        result.warnings.append(
            f"{count} punch(es) have device status {status}, which is not a known check-in/check-out value. "
            "They are kept and flagged, not interpreted."
        )
    if not result.punches and not result.errors:
        result.errors.append("The attendance log contains no punches.")
    return result


def classify_file(filename, data):
    """Decide what an uploaded file is — by content for users/attendance, and by
    name only for biometric templates (whose bytes are never inspected)."""
    name = (filename or "").lower()
    if "template" in name or name.startswith("bio"):
        return KIND_TEMPLATE
    if not name.endswith((".dat", ".txt", ".log")):
        return KIND_UNKNOWN
    head = data[:4096]
    if b"\t" in head and re.match(rb"^\s*[0-9A-Za-z._-]+\t\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\t", head):
        return KIND_ATTENDANCE
    if data and len(data) % USER_RECORD_SIZE == 0 and b"\x00" in head:
        return KIND_USERS
    return KIND_UNKNOWN
