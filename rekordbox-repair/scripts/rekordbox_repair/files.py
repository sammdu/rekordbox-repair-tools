import hashlib
import json
from pathlib import Path


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def json_text(payload) -> str:
    def encode(value):
        if isinstance(value, bytes):
            return {"$blob": value.hex()}
        raise TypeError(f"Cannot encode {type(value).__name__} as JSON")

    return json.dumps(payload, indent=2, ensure_ascii=False, default=encode)


def read_json(path: Path):
    def decode(value):
        if value.keys() == {"$blob"}:
            if not isinstance(value["$blob"], str):
                raise ValueError("A $blob value must be a hexadecimal string")
            return bytes.fromhex(value["$blob"])
        return value

    return json.loads(path.read_text(encoding="utf-8-sig"), object_hook=decode)
