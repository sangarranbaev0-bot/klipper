VERSION = "1.35.17"

import sys as _sys
import types as _types

# faster-whisper при импорте тянет PyAV (80 МБ), а звук мы готовим сами (core._samples): в сборку av не кладём
_sys.modules.setdefault("av", _types.ModuleType("av"))
