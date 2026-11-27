"""Minimal starter template for the Day 3 PyQt5 Cognitive NPP Operator Console."""

from __future__ import annotations

from pathlib import Path
from npp_models import compute_engineered_features, load_pretrained_model
from npp_api_client import NPPAutomationClient, NPP_API_BASE_URL


def inspect_available_models(models_dir: str | Path = "models") -> dict:
    """Load all 7 pre-trained models from `models/` so you can benchmark and route them."""
    loaded = {}
    for p in sorted(Path(models_dir).glob("*.joblib")):
        model = load_pretrained_model(p)
        loaded[p.stem] = model
        print(f"Loaded {p.name}: id={getattr(model, 'model_id', p.stem)} — {getattr(model, 'description', '')}")
    return loaded


if __name__ == "__main__":
    print(f"NPP Automation API endpoint: {NPP_API_BASE_URL}")
    inspect_available_models(Path(__file__).resolve().parent / "models")
