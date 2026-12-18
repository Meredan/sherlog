"""Load ``samples/scenarios.json``. Phase 6 adds replay on top of this."""

import json
from pathlib import Path

from sherlog.models import Scenario


def load_scenarios(samples_dir: Path) -> list[Scenario]:
    """Read the scenario file. A missing file means there are no scenarios."""
    path = Path(samples_dir) / "scenarios.json"
    if not path.is_file():
        return []
    return [Scenario.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]
