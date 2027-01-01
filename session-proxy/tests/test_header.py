import asyncio

import pytest
from acex_session_proxy import header


class TestParse:
    def should_take_the_exact_form(self):
        assert header.parse(b"SESSION-RELAY/1 abc-123_X.y\n") == "abc-123_X.y"

    @pytest.mark.parametrize(
        "line",
        [
            b"SESSION-RELAY/1 abc\r\n",
            b"SESSION-RELAY/1  abc\n",
            b"SESSION-RELAY/2 abc\n",
            b"session-relay/1 abc\n",
            b"SESSION-RELAY/1 \n",
            b"SESSION-RELAY/1 a b\n",
            b"SESSION-RELAY/1 a\tb\n",
            b"SESSION-RELAY/1 a/b\n",
            b"SESSION-RELAY/1 \xc3\xa5\n",
            b"SESSION-RELAY/1 abc",
            b"SSH-2.0-OpenSSH_9.9\n",
            b"\n",
            b"",
        ],
    )
    def should_refuse_anything_else(self, line):
        with pytest.raises(header.HeaderError):
            header.parse(line)

    def should_refuse_an_id_of_129_characters_and_take_one_of_128(self):
        assert header.parse(b"SESSION-RELAY/1 " + b"a" * 128 + b"\n") == "a" * 128
        with pytest.raises(header.HeaderError):
            header.parse(b"SESSION-RELAY/1 " + b"a" * 129 + b"\n")

    def should_refuse_a_line_of_more_than_256_bytes(self):
        with pytest.raises(header.HeaderError):
            header.parse(b"SESSION-RELAY/1 " + b"a" * 300 + b"\n")


class TestEncode:
    def should_make_what_parse_takes(self):
        assert header.parse(header.encode("sess-1")) == "sess-1"

    def should_refuse_an_id_that_parse_would_refuse(self):
        with pytest.raises(header.HeaderError):
            header.encode("a b")


class TestReadLine:
    async def should_read_one_line_and_leave_the_rest(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"SESSION-RELAY/1 abc\nSSH-2.0-next\r\n")
        assert await header.read_line(reader, 1) == b"SESSION-RELAY/1 abc\n"
        assert await reader.read(100) == b"SSH-2.0-next\r\n"

    async def should_give_up_on_silence(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"SESSION-RELAY/1 ab")
        with pytest.raises(header.HeaderError):
            await header.read_line(reader, 0.1)

    async def should_give_up_when_the_stream_ends(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"SESSION")
        reader.feed_eof()
        with pytest.raises(header.HeaderError):
            await header.read_line(reader, 1)

    async def should_give_up_on_a_line_with_no_end(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"a" * 1000)
        with pytest.raises(header.HeaderError):
            await header.read_line(reader, 1)
