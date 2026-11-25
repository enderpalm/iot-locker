"""Keeps the ESP32 node honest against the two things it has to agree with:
`protocol.md` §3 and the Pi's `Gateway/node.py`.

Two kinds of check live here:

1. **Codec.** A Python mirror of `crc16Ccitt()` and `cobsEncode()/cobsDecode()`
   from `node_firmware.ino`, run against the frame examples parsed out of
   `protocol.md` §3.2 and against `binascii.crc_hqx`, which is the CRC the Pi
   actually uses. This proves the *algorithm*, not the C. The C is checked by
   `selfTest()` on the node at boot, which runs the same vectors.
2. **Source cross-check.** The frame table, payload lengths, R/U split, result
   codes, alert codes and timings are read straight out of the `.ino` text and
   compared with `Gateway/node.py`. This is the one that catches real drift: if
   either side edits a constant alone, this fails.

Stdlib only, no hardware, no board:

    uv run --with pytest pytest Node/tests -q
"""
import binascii, random, re, struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INO = (ROOT / "Node/node_firmware/node_firmware.ino").read_text(encoding="utf-8")
NODE_PY = (ROOT / "Gateway/node.py").read_text(encoding="utf-8")
PROTOCOL = (ROOT / "protocol.md").read_text(encoding="utf-8")


# ---- the mirror of the C codec ----------------------------------------------
def crc16_ccitt(data: bytes) -> int:
    """Mirrors crc16Ccitt(): poly 0x1021, init 0xFFFF, no reflection, no final XOR."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def cobs_encode(src: bytes) -> bytes:
    """Mirrors cobsEncode()."""
    dst = bytearray(len(src) + 2)
    code_idx, write, code = 0, 1, 1
    for byte in src:
        if byte == 0:
            dst[code_idx] = code
            code_idx, write, code = write, write + 1, 1
        else:
            dst[write] = byte
            write += 1
            code += 1
            if code == 0xFF:
                dst[code_idx] = code
                code_idx, write, code = write, write + 1, 1
    dst[code_idx] = code
    return bytes(dst[:write])


def cobs_decode(src: bytes) -> bytes:
    """Mirrors cobsDecode(). Returns b"" on a malformed frame, as the C does."""
    dst, read, end = bytearray(), 0, len(src)
    while read < end:
        code = src[read]
        read += 1
        if code == 0:
            return b""
        for _ in range(1, code):
            if read >= end:
                return b""
            dst.append(src[read])
            read += 1
        if code != 0xFF and read < end:
            dst.append(0)
    return bytes(dst)


def encode_frame(ftype: int, seq: int, payload: bytes = b"") -> bytes:
    body = bytes([ftype, seq]) + payload
    return cobs_encode(body + struct.pack("<H", crc16_ccitt(body))) + b"\x00"


# ---- parsing the two sources -------------------------------------------------
def ino_frame_types() -> dict[str, int]:
    return {m[1]: int(m[2], 16)
            for m in re.finditer(r"static const uint8_t T_(\w+) = (0x[0-9A-Fa-f]+);", INO)}


def ino_payload_lens() -> dict[str, int]:
    block = re.search(r"payloadLenFor\(uint8_t t\) \{(.+?)\n\}", INO, re.S).group(1)
    return {m[1]: int(m[2]) for m in re.finditer(r"case T_(\w+):\s*return (-?\d+);", block)}


def ino_r_types() -> set[str]:
    block = re.search(r"isRType\(uint8_t t\) \{(.+?)\n\}", INO, re.S).group(1)
    return set(re.findall(r"t == T_(\w+)", block))


def ino_codes(prefix: str) -> dict[str, int]:
    """Pulls RC_* or AL_* out of their comma-run declarations."""
    found = {}
    for decl in re.finditer(
        rf"static const uint8_t ((?:{prefix}_\w+\s*=\s*\w+\s*,?\s*)+);", INO
    ):
        for name, value in re.findall(rf"{prefix}_(\w+)\s*=\s*(\w+)", decl[1]):
            found[name] = int(value, 0)
    return found


def py_frame_types() -> dict[str, int]:
    found = {}
    for names, values in re.findall(r"^((?:T_\w+,?\s*)+)=\s*((?:0x[0-9A-Fa-f]+,?\s*)+)$",
                                    NODE_PY, re.M):
        ns = re.findall(r"T_(\w+)", names)
        vs = [int(v, 16) for v in re.findall(r"0x[0-9A-Fa-f]+", values)]
        assert len(ns) == len(vs)
        found.update(dict(zip(ns, vs)))
    return found


def py_dict(name: str) -> dict[str, int]:
    body = re.search(rf"^{name} = \{{(.+?)\}}", NODE_PY, re.S | re.M).group(1)
    return {m[1]: int(m[2]) for m in re.finditer(r"T_(\w+):\s*(\d+)", body)}


def py_set(name: str) -> set[str]:
    body = re.search(rf"^{name} = \{{(.+?)\}}", NODE_PY, re.S | re.M).group(1)
    return set(re.findall(r"T_(\w+)", body))


def protocol_examples() -> list[tuple[str, bytes, bytes]]:
    """The three rows of the §3.2 examples table: (label, decoded, on the wire)."""
    rows = []
    for line in PROTOCOL.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 3:
            continue
        hexes = [re.fullmatch(r"`((?:[0-9a-f]{2} )+[0-9a-f]{2})`", c) for c in cells[1:]]
        if all(hexes):
            rows.append((cells[0],
                         bytes.fromhex(hexes[0][1]),
                         bytes.fromhex(hexes[1][1])))
    return rows


# ---- 1. the codec ------------------------------------------------------------
def test_crc_check_value_and_agrees_with_the_pi():
    assert crc16_ccitt(b"123456789") == 0x29B1          # protocol.md §3.2
    assert crc16_ccitt(b"123456789") == binascii.crc_hqx(b"123456789", 0xFFFF)
    for _ in range(500):
        data = bytes(random.randrange(256) for _ in range(random.randint(0, 20)))
        assert crc16_ccitt(data) == binascii.crc_hqx(data, 0xFFFF)


def test_protocol_md_still_publishes_three_examples():
    """If this fails, §3.2's table changed shape and the next test proves nothing."""
    assert len(protocol_examples()) == 3


def test_every_protocol_md_example_round_trips():
    for label, decoded, wire in protocol_examples():
        ftype, seq, payload = decoded[0], decoded[1], decoded[2:-2]
        assert crc16_ccitt(decoded[:-2]) == struct.unpack("<H", decoded[-2:])[0], label
        assert encode_frame(ftype, seq, payload) == wire, label
        assert cobs_decode(wire[:-1]) == decoded, label
        assert 0 not in wire[:-1], label


def test_state_payload_matches_the_pis_struct_unpack():
    _, decoded, _ = next(r for r in protocol_examples() if r[0].startswith("`STATE`"))
    w1, w2, closed, locked, faults = struct.unpack("<hhBBB", decoded[2:-2])
    assert (w1, w2, closed, locked, faults) == (850, 0, 0x0F, 0x0F, 0)


def test_cobs_round_trips_and_never_emits_a_zero():
    random.seed(7)
    for _ in range(20_000):
        data = bytes(random.choice([0, 0, random.randrange(256)])
                     for _ in range(random.randint(0, 12)))
        encoded = cobs_encode(data)
        assert 0 not in encoded
        assert cobs_decode(encoded) == data


def test_largest_frame_fits_the_32_byte_receive_buffer():
    longest = max(ino_payload_lens().values())
    assert longest == 7                                  # STATE
    assert len(encode_frame(0x02, 0, bytes(longest))) == 13   # §3.2: 13 on the wire


# ---- 2. firmware source against the Pi's source -----------------------------
def test_frame_types_agree():
    assert ino_frame_types() == py_frame_types()


def test_payload_lengths_agree():
    assert ino_payload_lens() == py_dict("PAYLOAD_LEN")


def test_r_and_u_split_agrees():
    assert ino_r_types() == py_set("R_TYPES")


def test_state_and_link_ack_are_the_only_u_frames():
    unreliable = set(ino_frame_types()) - ino_r_types()
    assert unreliable == {"STATE", "LINK_ACK"}           # §3.3


def test_result_codes_cover_what_the_pi_translates():
    codes = ino_codes("RC")
    assert codes == {"OK": 0, "INTERLOCK": 1, "DOOR_OPEN": 2, "FAULT": 3, "BAD_REQUEST": 4}
    pi_codes = set(map(int, re.findall(
        r"(\d+):", re.search(r"^RESULT_REASONS = \{(.+?)\}", NODE_PY, re.M).group(1))))
    assert set(codes.values()) == pi_codes


def test_alert_codes_cover_what_the_pi_translates():
    codes = ino_codes("AL")
    assert codes == {"FORCED_DOOR": 1, "DOOR_LEFT_OPEN": 2, "INTERLOCK_FAULT": 3}
    pi_alerts = set(map(int, re.findall(
        r"^\s+(\d+): \(", re.search(r"^ALERT_TYPES = \{(.+?)^\}", NODE_PY, re.M | re.S).group(1),
        re.M)))
    assert set(codes.values()) == pi_alerts


def test_proto_version_agrees():
    ino = int(re.search(r"static const uint8_t PROTO_VERSION = (\d+);", INO).group(1))
    assert ino == int(re.search(r"^PROTO_VERSION = (\d+)", NODE_PY, re.M).group(1)) == 1


def test_shared_timings_agree_with_the_pi_and_the_spec():
    def ino_ms(name):
        return int(re.search(rf"{name} = (\d+)", INO).group(1))

    assert ino_ms("ACK_TIMEOUT_MS") == 100               # §3.3 and §6
    assert ino_ms("ACK_MAX_TRIES") == 5
    assert ino_ms("REED_DEBOUNCE_MS") == 50
    assert ino_ms("STATE_PERIOD_MS") == 100              # 10 Hz
    assert ino_ms("DEFAULT_TTL_S") == 60
    assert ino_ms("DOOR_OPEN_ALERT_MS") == 1000 * int(
        re.search(r'DOOR_OPEN_ALERT_S", "(\d+)"', NODE_PY).group(1))
    assert float(re.search(r"R_ACK_TIMEOUT_S, R_MAX_TRIES.+?= .+?, (0\.\d+), (\d+),",
                           NODE_PY).group(1)) == ino_ms("ACK_TIMEOUT_MS") / 1000


# ---- 3. the stubs are declared ----------------------------------------------
def test_every_known_shortcut_is_marked_for_the_team():
    """CLAUDE.md: every stub or deliberate shortcut carries a `ponytail:` comment.
    Three are open; this fails when one is fixed, so the count stays true."""
    assert INO.count("ponytail:") == 3
