"""The README names the live transaction rules registry; it must match rules_changelog.md."""

import re
from pathlib import Path

from app.registry_version import label_for, version_id

README = Path(__file__).resolve().parents[2] / "README.md"


def test_readme_registry_label_matches_the_changelog():
    named = re.findall(r"Rules registry: \*\*(v\d+\.\d+)\*\*", README.read_text(encoding="utf-8"))
    assert named, 'README.md must name the registry as "Rules registry: **vX.Y**"'
    assert set(named) == {label_for(version_id())}
