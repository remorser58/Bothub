"""Select the local release build without searching site-packages or the user's PATH."""
import os
import sys
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent
RELEASE = ROOT / "target" / "release"


def _load() -> ModuleType | None:
    if sys.implementation.name != "cpython" or os.getenv("BOTHUB_NATIVE") == "0":
        return None
    path = RELEASE / ("lib_bothub.dylib" if sys.platform == "darwin" else "lib_bothub.so")
    if not path.is_file():
        if os.getenv("BOTHUB_NATIVE") == "1":
            raise ImportError("Build the Bothub runtime with cargo build --release --locked")
        return None
    loader = ExtensionFileLoader("_bothub", str(path))
    spec = spec_from_loader(loader.name, loader)
    if spec is None:
        raise ImportError("Cannot load Bothub runtime")
    module = module_from_spec(spec)
    loader.exec_module(module)
    if module.API_VERSION != 1:
        raise ImportError("Rebuild the Bothub runtime for this source version")
    return module


native = _load()
