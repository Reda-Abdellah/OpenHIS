"""
HL7 v2 pipe-delimited message parser.
Handles segment separator \r (spec) with \n fallback.
Returns a flat dict of the most-used fields, plus the results of an ORU
grouped by order (``orders``).
"""
import re

# A line break starts a new segment in front of `XXX|` (or, for the standard
# \r, in front of a segment name alone). Anywhere else it belongs to a field
# value: multi-line result text must not be cut.
_SEGMENT_BREAK = re.compile(
    r'[\r\n]+(?=[A-Za-z][A-Za-z0-9]{2}\|)'
    r'|\r\n?(?=[A-Z][A-Z0-9]{2}(?:[\r\n]|$))')

_ESCAPES = {'F': '|', 'S': '^', 'T': '&', 'R': '~', 'E': '\\'}


def _field(seg: list, idx: int, default: str = '') -> str:
    try:
        return seg[idx] if idx < len(seg) else default
    except Exception:
        return default


def _comp(field: str, idx: int, default: str = '') -> str:
    parts = (field or '').split('^')
    try:
        return parts[idx] if idx < len(parts) else default
    except Exception:
        return default


def _rep(field: str, idx: int, default: str = '') -> str:
    """Return repetition idx from a ~ separated field."""
    parts = (field or '').split('~')
    try:
        return parts[idx] if idx < len(parts) else default
    except Exception:
        return default


def _patient_number(identifiers: str) -> str:
    """The hospital number in a list of identifiers (PID-3, MRG-1): the one of type MR, else
    of type PI, else the only one. "" when several could be it: the insurance number of one
    patient may be the hospital number of another. A visit or an account is not a patient."""
    listed: dict[str, set[str]] = {}
    for i in (identifiers or '').split('~'):
        if _comp(i, 0) not in ('', '""'):
            listed.setdefault(_comp(i, 4).upper(), set()).add(_comp(i, 0))
    numbers = listed.get('MR') or listed.get('PI') or {
        n for kind, found in listed.items() if kind not in ('VN', 'AN') for n in found}
    return numbers.pop() if len(numbers) == 1 else ''


def _unescape(text: str) -> str:
    """Resolve HL7 delimiter escapes: 10\\S\\3/uL → 10^3/uL."""
    return re.sub(r'\\([FSTRE])\\', lambda m: _ESCAPES[m.group(1)], text)


def _order(obr: list) -> dict:
    code = _field(obr, 4)
    return {
        "order_id":        _unescape(_comp(_field(obr, 2), 0)),
        "filler_order_id": _unescape(_comp(_field(obr, 3), 0)),
        "code":            _unescape(_comp(code, 0)),
        "name":            _unescape(_comp(code, 1)),
        "system":          _unescape(_comp(code, 2)),
        "observed_at":     _field(obr, 7),
        "status":          _field(obr, 25),
        "observations":    [],
    }


def _observation(obx: list) -> dict:
    code  = _field(obx, 3)
    value = _field(obx, 5)
    return {
        "code":            _unescape(_comp(code, 0)),
        "name":            _unescape(_comp(code, 1)),
        "system":          _unescape(_comp(code, 2)),
        "sub_id":          _field(obx, 4),
        "value_type":      _field(obx, 2),
        # Coded, structured or repeated values stay HL7-encoded: resolving the
        # escapes would mix them up with the ^ and ~ separators.
        "value":           value if re.search(r'[\^~]', value) else _unescape(value),
        "unit":            _unescape(_comp(_field(obx, 6), 0)),
        "reference_range": _unescape(_field(obx, 7)),
        "abnormal_flag":   _field(obx, 8),
        "status":          _field(obx, 11),
        "observed_at":     _field(obx, 14),
    }


def parse(raw: str) -> dict:
    """Parse a raw HL7 v2 message string into a flat dict."""
    lines = [l for l in _SEGMENT_BREAK.split(raw.strip()) if l.strip()]

    segments: dict[str, list] = {}
    names: list[str] = []
    orders: list[dict] = []
    for line in lines:
        name = line[:3].upper()
        if name == 'MSH':
            # MSH is special: field sep IS the 4th char
            fields = ['MSH', line[3]] + line[4:].split('|')
        else:
            fields = line.split('|')
        names.append(name)
        # Keep only first occurrence of each segment type
        if name not in segments:
            segments[name] = fields
        if name == 'OBR':
            orders.append(_order(fields))
        elif name == 'OBX':
            if not orders:          # result without its order segment
                orders.append(_order([]))
            orders[-1]["observations"].append(_observation(fields))

    msh = segments.get('MSH', [])
    pid = segments.get('PID', [])
    pv1 = segments.get('PV1', [])
    msa = segments.get('MSA', [])
    obr = segments.get('OBR', [])
    mrg = segments.get('MRG', [])

    # MSH
    # ADT^A01^ADT_A01 → ADT^A01: the third part only names the structure
    msg_type    = '^'.join(_field(msh, 9).split('^')[:2])
    control_id  = _field(msh, 10)
    sending_app = _field(msh, 3)
    recv_app    = _field(msh, 5)
    msg_dt      = _field(msh, 7)
    charset     = _rep(_field(msh, 18), 0)

    # PID
    mrn         = _patient_number(_field(pid, 3))
    name_raw    = _rep(_field(pid, 5), 0)
    lastname    = _comp(name_raw, 0)
    firstname   = _comp(name_raw, 1)
    birthdate   = _field(pid, 7)
    sex         = _field(pid, 8)
    address     = _field(pid, 11)
    phone       = _field(pid, 13)
    ssn         = _field(pid, 19)

    # PV1
    patient_class = _field(pv1, 2)        # I=inpatient O=outpatient E=emergency
    location      = _field(pv1, 3)
    ward          = _comp(location, 0)
    room          = _comp(location, 1)
    bed           = _comp(location, 2)
    attending_raw = _field(pv1, 7)
    attending     = f"{_comp(attending_raw, 1)} {_comp(attending_raw, 0)}".strip()
    visit_id      = _field(pv1, 19)
    admit_type    = _field(pv1, 4)

    # MSA (ACK)
    ack_code    = _field(msa, 1)
    ack_ctrl_id = _field(msa, 2)
    ack_text    = _field(msa, 3)

    # OBR (ORU)
    order_id    = _field(obr, 2)

    # MRG (A40 patient merge — deprecated/retired patient identifiers)
    mrg_mrn     = _patient_number(_field(mrg, 1))

    patient_name = f"{firstname} {lastname}".strip() or None

    return {
        "msg_type":     msg_type,
        "control_id":   control_id,
        "sending_app":  sending_app,
        "receiving_app": recv_app,
        "msg_datetime": msg_dt,
        "charset":      charset,
        "mrn":          mrn,
        "patient_name": patient_name,
        "firstname":    firstname,
        "lastname":     lastname,
        "birthdate":    birthdate,
        "sex":          sex,
        "address":      address,
        "phone":        phone,
        "ssn":          ssn,
        "patient_class": patient_class,
        "ward":         ward,
        "room":         room,
        "bed":          bed,
        "attending":    attending,
        "visit_id":     visit_id,
        "admit_type":   admit_type,
        "ack_code":     ack_code,
        "ack_ctrl_id":  ack_ctrl_id,
        "ack_text":     ack_text,
        "order_id":     order_id,
        "mrg_mrn":      mrg_mrn,
        "orders":       orders,
        "_segments":    names,
    }
