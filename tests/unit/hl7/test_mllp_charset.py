"""
Bytes on the MLLP socket: character sets and framing (DEF-019).

Every test talks to the real TCP server and checks what was stored and what
the sender receives.
"""
import asyncio

import pytest

VT, FS, CR = b"\x0b", b"\x1c", b"\x0d"


def oru(name: str = "DOE^Jane", charset: str = "", ctrl: str = "C1") -> str:
    msh = f"MSH|^~\\&|LAB|H|OPENHIS|H|20260101||ORU^R01|{ctrl}|P|2.5"
    if charset:
        msh += "||||||" + charset
    return f"{msh}\rPID|1||MRN1||{name}||19800101|F\rOBR|1|O1\rOBX|1|NM|K||7.9|mmol/L|||||F\r"


def exchange(*chunks: bytes, acks: int = 1) -> list[bytes]:
    """Write each chunk separately; return the raw ACK contents, in order."""
    async def scenario():
        from handlers import dispatch
        from mllp import start_server
        server = await start_server("127.0.0.1", 0, dispatch)
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.get_extra_info("socket").setsockopt(6, 1, 1)   # TCP_NODELAY
        for chunk in chunks:
            writer.write(chunk)
            await writer.drain()
            await asyncio.sleep(0.02)
        received = [
            (await asyncio.wait_for(reader.readuntil(FS + CR), 3))[1:-2] for _ in range(acks)]
        writer.close()
        server.close()
        return received
    return asyncio.run(scenario())


def frame(message: bytes) -> bytes:
    return VT + message + FS + CR


def rows() -> list[dict]:
    from database import get_db
    with get_db() as db:
        return [dict(r) for r in db.execute("SELECT * FROM messages ORDER BY id")]


class TestCharset:
    @pytest.mark.parametrize("name,charset,codec", [
        ("BENAÏSSA^Zoé", "8859/1", "latin-1"),
        ("LEBŒUF^Zoé",   "8859/15", "iso8859-15"),
        ("BENAÏSSA^Zoé", "UNICODE UTF-8", "utf-8"),
        ("BENAÏSSA^Zoé", "8859/1~UNICODE UTF-8", "latin-1"),
        ("BENAÏSSA^Zoé", "", "utf-8"),
        ("BENAÏSSA^Zoé", "", "latin-1"),
        ("LEBŒUF^Zoé",   "", "cp1252"),
        ("BENAÏSSA^Zoé", "ASCII", "latin-1"),
        ("BENAÏSSA^Zoé", "ISO-8859-1", "latin-1"),
    ])
    def test_name_is_kept(self, bus, name, charset, codec):
        message = oru(name, charset)
        (ack,) = exchange(frame(message.encode(codec)))
        assert b"MSA|AA|C1" in ack
        (row,) = rows()
        assert row["raw"] == message
        ((_, payload),) = bus()
        assert f"{payload['lastname']}^{payload['firstname']}" == name

    def test_ack_uses_the_charset_of_the_message(self, bus):
        (ack,) = exchange(frame(oru(charset="8859/1", ctrl="N°1").encode("latin-1")))
        msh, msa = ack.decode("latin-1").split("\r")[:2]
        assert msa.startswith("MSA|AA|N°1|")
        assert msh.split("|")[17] == "8859/1"

    @pytest.mark.parametrize("charset", ["UNICODE UTF-8", "ISO IR87"])
    def test_unreadable_content_is_refused_not_guessed(self, bus, charset):
        """MSH-18 contradicts the bytes, or names a character set we do not read."""
        message = oru("BENAÏSSA^Zoé", charset).encode("latin-1")
        (ack,) = exchange(frame(message))
        assert b"MSA|AR|C1" in ack
        (row,) = rows()
        assert row["status"] == "error"
        assert "MSH-18" in row["error_msg"]
        assert row["raw"].encode("latin-1") == message    # nothing lost
        assert bus() == []

    def test_reason_can_always_be_encoded(self):
        from builder import build_ack
        assert build_ack("C1", "AE", "détail — €").isascii()

    def test_unwrap_reads_an_ack_in_latin1(self):
        from mllp import unwrap
        assert unwrap(frame("MSA|AA|1|reçu".encode("latin-1"))) == "MSA|AA|1|reçu"


class TestFraming:
    def test_two_messages_in_one_read(self, bus):
        acks = exchange(frame(oru(ctrl="C1").encode()) + frame(oru(ctrl="C2").encode()), acks=2)
        assert [b"MSA|AA|C1" in acks[0], b"MSA|AA|C2" in acks[1]] == [True, True]

    def test_message_cut_inside_a_character(self, bus):
        data = frame(oru("BENAÏSSA^Zoé").encode())
        cut = data.index("Ï".encode()) + 1
        exchange(data[:cut], data[cut:])
        assert "BENAÏSSA^Zoé" in rows()[0]["raw"]

    def test_message_and_a_half(self, bus):
        first, second = frame(oru(ctrl="C1").encode()), frame(oru(ctrl="C2").encode())
        acks = exchange(first + second[:40], second[40:], acks=2)
        assert b"MSA|AA|C2" in acks[1]

    def test_frame_end_cut_between_fs_and_cr(self, bus):
        first, second = frame(oru(ctrl="C1").encode()), frame(oru(ctrl="C2").encode())
        assert len(exchange(first[:-1], CR + second, acks=2)) == 2

    def test_sender_without_final_cr(self, bus):
        """VT directly after FS: the second message used to be lost."""
        first, second = VT + oru(ctrl="C1").encode() + FS, VT + oru(ctrl="C2").encode() + FS
        acks = exchange(first + second, acks=2)
        assert b"MSA|AA|C2" in acks[1]

    def test_interrupted_message_does_not_spoil_the_next(self, bus):
        half, full = VT + oru(ctrl="C1").encode()[:60], frame(oru(ctrl="C2").encode())
        (ack,) = exchange(half + full)
        assert b"MSA|AA|C2" in ack
        (row,) = rows()
        assert row["raw"] == oru(ctrl="C2")
