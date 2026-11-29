import subprocess
import sys
from pathlib import Path
from time import monotonic

from agentos import probe


def test_marker_reports_health_until_its_deadline(tmp_path):
    marker = tmp_path / "ready"
    assert not probe.healthy(marker)
    probe.mark(marker, 30)
    assert probe.healthy(marker)
    probe.mark(marker, -1)
    assert not probe.healthy(marker)
    probe.mark(marker, 30)
    probe.clear(marker)
    probe.clear(marker)  # Clearing twice is harmless during shutdown.
    assert not probe.healthy(marker)


def test_corrupt_marker_is_unhealthy(tmp_path):
    marker = tmp_path / "ready"
    marker.write_text("not a deadline")
    assert not probe.healthy(marker)


def test_cli_rejects_unknown_services():
    assert probe.main([]) == probe.main(["api"]) == probe.main(["worker", "extra"]) == 1


def test_probe_starts_without_importing_the_runtime():
    # Docker gives the probe four seconds. Importing the worker takes most of that on a busy host.
    backend = Path(__file__).resolve().parents[1]
    script = "import sys, agentos.probe; print(sorted(m for m in sys.modules if m.startswith(('agentos.', 'sqlalchemy', 'nats', 'httpx'))))"
    start = monotonic()
    output = subprocess.run([sys.executable, "-c", script], cwd=backend, capture_output=True, text=True, check=True)
    assert output.stdout.strip() == "['agentos.probe']"
    assert monotonic() - start < 3
