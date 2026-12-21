from typing import Any, TextIO, cast
    """Return a masked dict key string, safely rendering non-string keys."""
    if not isinstance(value, (dict, list, tuple)):
        return _mask_dict(cast(dict[object, object], value), inner)
    sequence = cast(list[object] | tuple[object, ...], value)
    items = [_mask_value(key, item, inner) for item in sequence]