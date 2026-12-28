"""丢弃重复键会掩盖上游冲突，边界处必须在构造字典前检查。"""

import json
from pathlib import Path


class DataFormatError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _object(pairs):
    output = {}
    for key, value in pairs:
        if key in output:
            raise DataFormatError("DUPLICATE_JSON_KEY")
        output[key] = value
    return output


def _invalid_number(_):
    raise DataFormatError("NON_FINITE_NUMBER")


def parse_json(data: bytes):
    try:
        return json.loads(
            data.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_invalid_number
        )
    except DataFormatError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise DataFormatError("INVALID_JSON") from exc


def load_json(path: Path):
    return parse_json(path.read_bytes())
