from errors import ConfigParseError


def load_a(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        if "=" not in line:
            raise ConfigParseError("missing =")
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out
