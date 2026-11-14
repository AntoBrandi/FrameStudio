"""The hardware profile a backend reports (plan step M3.1): detected once and
cached, or simulated (``FRAMESTUDIO_FAKE_HW``), with the tier the settings
choose and free disk read fresh each time."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from framestudio.hardware import HardwareProfile, finish, simulated_profiles, with_tier
from framestudio.hardware.detect import detect, disk_free_gb
from framestudio.settings import SettingsStore


class UnknownProfileError(ValueError):
    pass


def load_simulated(value: str) -> HardwareProfile:
    """A simulated profile by name, or from a JSON file (``framestudio hardware
    --json`` output, as a user would send it for support)."""
    if value.endswith(".json"):
        data = json.loads(Path(value).read_text(encoding="utf-8"))
        return finish(HardwareProfile.model_validate({**data, "source": Path(value).name}))
    profiles = simulated_profiles()
    if value not in profiles:
        names = ", ".join(sorted(profiles))
        raise UnknownProfileError(f"Unknown simulated machine '{value}'. Known: {names}.")
    return profiles[value]


class HardwareService:
    def __init__(self, data_dir: Path, settings: SettingsStore, fake: str | None = None) -> None:
        self._data_dir = data_dir
        self._settings = settings
        self._lock = threading.Lock()
        self._simulated = load_simulated(fake) if fake else None
        self._detected: HardwareProfile | None = None

    @property
    def simulated(self) -> bool:
        return self._simulated is not None

    def detected(self, refresh: bool = False) -> HardwareProfile:
        if self._simulated is not None:
            return self._simulated
        with self._lock:
            if self._detected is None or refresh:
                self._detected = detect(self._data_dir)
            return self._detected.model_copy(update={"disk_free_gb": disk_free_gb(self._data_dir)})

    def profile(self, refresh: bool = False) -> HardwareProfile:
        """The profile with the tier in use (the setting's, or the detected one)."""
        return with_tier(self.detected(refresh), self._settings.get().hardware_tier)
