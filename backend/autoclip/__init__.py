"""AutoClip — open-source, local-first AI video clipper."""

from .msvc import ensure_msvc_runtime

__version__ = "0.1.0.dev0"

__all__ = ["__version__"]

# Here, not in the transcribe stage: OpenCV, MediaPipe and onnxruntime may load
# the outdated system copy first, and then it is too late to replace it.
ensure_msvc_runtime()
