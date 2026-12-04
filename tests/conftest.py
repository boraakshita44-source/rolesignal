"""Tests run offline: the keyless live boards are disabled unless a test stubs HTTP.

``tests/test_public.py`` replaces the transport itself, so the live feeds are still
covered there; the API tests use the deterministic bundled feed instead of the network.
"""

import os

os.environ["USE_PUBLIC_FEED"] = "0"
