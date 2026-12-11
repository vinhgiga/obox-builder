from importlib import import_module


def import_object(path: str) -> object:
    module, separator, name = path.rpartition(".")
    if not separator or not module or not name:
        raise ValueError(f"Expected a dotted object path, got {path!r}")
    return getattr(import_module(module), name)
