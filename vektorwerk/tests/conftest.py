"""Projekte der Tests in einen Wegwerf-Ordner, nie in den echten Projektordner."""

import os
import tempfile

os.environ.setdefault("VEKTORWERK_PROJECTS", tempfile.mkdtemp(prefix="vektorwerk-test-"))
