from pathlib import Path

import pytest

from elf_elysia.config import PROJECT_ROOT, Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        persona_path=PROJECT_ROOT / "config" / "persona.yaml",
        max_agents=2,
        agent_idle_seconds=900,
        daily_budget_usd=1.0,
        monthly_budget_usd=0,
        price_input_per_mtok=1.0,
        price_output_per_mtok=10.0,
    )
