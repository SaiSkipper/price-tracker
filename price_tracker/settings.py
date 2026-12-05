"""Where things are kept, and the alert settings."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields
from pathlib import Path

DATA_DIR = Path.home() / ".price-tracker"
DATABASE_FILE = DATA_DIR / "prices.db"
SETTINGS_FILE = DATA_DIR / "settings.json"
SMTP_FILE = DATA_DIR / "email.env"


@dataclass
class Settings:
    alert_email: str = ""  # who gets the alerts; empty = the sending address itself
    min_drop_percent: float = 5.0  # smaller drops are not worth an e-mail
    notify_target: bool = True  # the price reached your target price
    notify_drops: bool = True  # the price dropped by at least min_drop_percent, or is the lowest ever
    notify_back_in_stock: bool = True
    check_every_hours: int = 6  # while the app is open
    respect_robots: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        path = path or SETTINGS_FILE
        if not path.is_file():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return cls()
        known = {f.name for f in fields(cls)}
        settings = cls(**{k: v for k, v in data.items() if k in known})
        settings.check()
        return settings

    def check(self) -> None:
        if not 0 <= float(self.min_drop_percent) < 100:
            raise ValueError("The smallest drop must be between 0 and 100 %")
        if not 1 <= int(self.check_every_hours) <= 168:
            raise ValueError("Check every 1 to 168 hours")

    def save(self, path: Path | None = None) -> Path:
        path = path or SETTINGS_FILE
        self.check()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        return path
