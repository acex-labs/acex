"""Values as iBOS writes them."""

from typing import Any

from acex_devkit.drivers.mapper.tokens import Token


class Text(Token):
    """Free text, in quotes when it holds spaces: `uplink`, `"to the core"`."""

    regex = r"\".*\"|[^\"\s]+(?: [^\"\s]+)*"

    def parse(self, text: str) -> str:
        return text[1:-1] if len(text) > 1 and text.startswith('"') and text.endswith('"') else text

    def render(self, value: Any) -> str | None:
        text = str(value)
        if '"' in text or "\n" in text:
            return None
        return f'"{text}"' if not text or " " in text else text


class InterfaceName(Token):
    """The interfaces the model has a type for. `downstream0` and sub-contexts such as `ethernet1/12/vid9` don't
    match, and so are reported as unmatched."""

    regex = r"ethernet\d+/\d+|vlan\d+|loopback\d+"
