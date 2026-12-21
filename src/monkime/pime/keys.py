"""Windows virtual key codes and PIME key events."""

from __future__ import annotations

from dataclasses import dataclass

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_CAPITAL = 0x14
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21  # PageUp
VK_NEXT = 0x22  # PageDown
VK_END = 0x23
VK_HOME = 0x24
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_DELETE = 0x2E
VK_NUMPAD0 = 0x60
VK_DIVIDE = 0x6F
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LMENU = 0xA4
VK_RMENU = 0xA5

# TSF modifier flags (msctf.h), for addPreservedKey
TF_MOD_ALT = 0x0001
TF_MOD_CONTROL = 0x0002
TF_MOD_SHIFT = 0x0004


@dataclass
class KeyEvent:
    char_code: int
    key_code: int
    repeat_count: int = 1
    key_states: list[int] | None = None
    fresh: bool = False  # certainly not an auto-repeat (the macOS shell tells; it sends no release of ordinary keys)

    @classmethod
    def from_msg(cls, msg: dict) -> KeyEvent:
        return cls(
            msg.get("charCode", 0), msg.get("keyCode", 0), msg.get("repeatCount", 1), msg.get("keyStates"),
            msg.get("fresh", False),
        )

    def down(self, vk: int) -> bool:
        return bool(self.key_states) and (self.key_states[vk] & 0x80) != 0

    def toggled(self, vk: int) -> bool:
        return bool(self.key_states) and (self.key_states[vk] & 0x01) != 0

    @property
    def ctrl(self) -> bool:
        return self.down(VK_CONTROL)

    @property
    def shift(self) -> bool:
        return self.down(VK_SHIFT)

    @property
    def alt(self) -> bool:
        return self.down(VK_MENU)

    @property
    def char(self) -> str:
        """Printable character (including space); empty string if there is none."""
        c = self.char_code
        return chr(c) if 0x20 <= c < 0x7F or c > 0xA0 else ""

    @property
    def is_numpad(self) -> bool:
        return VK_NUMPAD0 <= self.key_code <= VK_DIVIDE


def key_states(*down: int, toggled: tuple[int, ...] = ()) -> list[int]:
    """Test helper: builds a 256-entry key-state array."""
    s = [0] * 256
    for vk in down:
        s[vk] |= 0x80
    for vk in toggled:
        s[vk] |= 0x01
    return s
