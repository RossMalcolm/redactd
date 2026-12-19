"""redactd: a local guard that removes secrets from what an agent sends to its model provider."""
import os

# ONNX Runtime (1.32.0 at least) reports usage to Microsoft the moment it is imported, unless this is set first.
# Every way into redactd imports this package before anything else, so this is the one place it is switched off;
# processes redactd starts inherit it. It is forced, not defaulted: nothing here may leave the machine.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

__version__ = "0.6.0"
