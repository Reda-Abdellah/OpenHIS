"""
MLLP (Minimal Lower Layer Protocol) — RFC / HL7 Appendix C transport.
Frame: \x0B  <HL7 message>  \x1C\x0D
"""
import asyncio
import logging
import os
import re

log = logging.getLogger('hl7.mllp')

MLLP_VT = b'\x0b'   # Vertical Tab — start of block
MLLP_FS = b'\x1c'   # File Separator — end of block
MLLP_CR = b'\x0d'   # Carriage Return — end of transmission

# Maximum raw bytes buffered per connection before the connection is dropped.
# Prevents memory exhaustion from malformed or malicious messages.
MLLP_MAX_MSG_BYTES: int = int(os.environ.get("MLLP_MAX_MSG_BYTES", str(1 * 1024 * 1024)))


# MSH-18 without punctuation (HL7 table 0211 and usual variants) → Python codec
_CHARSETS = {
    "UNICODEUTF8": "utf-8", "UTF8": "utf-8", "UNICODE": "utf-8",
    "WINDOWS1252": "cp1252",
    **{f"{prefix}8859{n}": f"iso8859-{n}" for prefix in ("", "ISO") for n in (*range(1, 10), 15)},
}
# ASCII is the HL7 default: it says no more than an empty MSH-18.
_UNDECLARED = ("", "ASCII", "USASCII")


class CharsetError(ValueError):
    """The bytes cannot be read as the character set given in MSH-18."""


def decode(data: bytes) -> tuple[str, str]:
    """Decode a message → (text, codec to answer with). Never drops a character.

    MSH-18 decides. Without it: UTF-8, which other encodings practically never
    satisfy by accident, then Windows-1252 / Latin-1.
    """
    msh = re.split(rb"[\r\n]", data.lstrip(), maxsplit=1)[0].split(b"|")
    declared = msh[17].split(b"~")[0].decode("latin-1") if len(msh) > 17 else ""
    charset = re.sub(r"[^A-Z0-9]", "", declared.upper())
    if charset not in _UNDECLARED:
        codec = _CHARSETS.get(charset)
        if not codec:
            raise CharsetError(f"Unsupported character set in MSH-18: {declared}")
        try:
            return data.decode(codec), codec
        except UnicodeDecodeError as exc:
            raise CharsetError(f"Content is not {declared}, given in MSH-18") from exc
    for codec in ("utf-8", "cp1252"):
        try:
            return data.decode(codec), codec
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1"), "latin-1"     # accepts every byte


def wrap(msg: str, codec: str = 'utf-8') -> bytes:
    """Wrap an HL7 message in MLLP framing."""
    return MLLP_VT + msg.encode(codec) + MLLP_FS + MLLP_CR


def unwrap(data: bytes) -> str | None:
    """
    Extract the HL7 message from MLLP-framed bytes.
    Returns None if framing is incomplete or missing.
    """
    s = data.find(MLLP_VT)
    e = data.find(MLLP_FS, s + 1 if s >= 0 else 0)
    if s == -1 or e == -1 or e <= s:
        return None
    try:
        return decode(data[s + 1:e])[0]
    except CharsetError:
        return data[s + 1:e].decode("latin-1")


async def _handle_client(reader: asyncio.StreamReader,
                          writer: asyncio.StreamWriter,
                          dispatch_fn) -> None:
    addr = writer.get_extra_info('peername')
    log.info(f"MLLP connection from {addr}")
    buf = b''
    try:
        while True:
            chunk = await asyncio.wait_for(reader.read(8192), timeout=120)
            if not chunk:
                break
            buf += chunk
            if len(buf) > MLLP_MAX_MSG_BYTES:
                log.warning(
                    "MLLP buffer exceeded %d bytes from %s — closing connection",
                    MLLP_MAX_MSG_BYTES, addr,
                )
                break
            while (e := buf.find(MLLP_FS)) != -1:
                # Last VT before the FS: an earlier one opened a message that the
                # sender gave up on. A CR after the FS is optional, and is
                # skipped with whatever precedes the next VT.
                block, buf = buf[:e], buf[e + 1:]
                skipped, vt, data = block.rpartition(MLLP_VT)
                if skipped.strip() or not vt:
                    log.warning("MLLP: unframed or interrupted data from %s dropped, "
                                "not acknowledged", addr)
                if not vt:
                    continue
                unreadable = None
                try:
                    raw, codec = decode(data)
                except CharsetError as exc:
                    raw, codec, unreadable = data.decode("latin-1"), "latin-1", str(exc)
                try:
                    ack = await dispatch_fn(raw, unreadable)
                except Exception as exc:
                    from builder import build_ack
                    ack = build_ack('UNKNOWN', 'AE', str(exc)[:80])
                writer.write(wrap(ack, codec))
                await writer.drain()
    except asyncio.TimeoutError:
        log.debug(f"MLLP timeout from {addr}")
    except Exception as exc:
        log.warning(f"MLLP error from {addr}: {exc}")
    finally:
        try:
            writer.close()
        except Exception:
            pass
    log.info(f"MLLP connection closed from {addr}")


async def start_server(host: str, port: int, dispatch_fn):
    """Start the asyncio MLLP TCP server. Returns the server object."""
    server = await asyncio.start_server(
        lambda r, w: _handle_client(r, w, dispatch_fn),
        host, port
    )
    log.info(f"MLLP server listening on {host}:{port}")
    return server
