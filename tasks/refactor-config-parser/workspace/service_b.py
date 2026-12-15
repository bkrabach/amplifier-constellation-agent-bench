from errors import ConfigParseError


def load_b(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" not in s:
            raise ConfigParseError("bad line")
        k, v = s.split("=", 1)
        out[k] = v
    return out
