"""Load the data contract and translate batch ids to time windows and S3 keys."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import yaml

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@lru_cache(maxsize=1)
def load_contract() -> dict:
    return yaml.safe_load((CONFIG_DIR / "contract.yaml").read_text())


_KEY = re.compile(r"^raw/(?P<dataset>\w+)/dt=(?P<dt>\d{4}-\d{2}-\d{2})/window=(?P<window>\d)/[^/]+\.parquet$")
_ID = re.compile(r"^(?P<dt>\d{4}-\d{2}-\d{2})-w(?P<window>\d)$")


class BadBatchReference(ValueError):
    """The key or id does not follow the agreed layout."""


@dataclass(frozen=True)
class Batch:
    """One micro-batch: a date plus a six-hour window."""

    dt: str
    window: int

    @classmethod
    def from_key(cls, key: str) -> Batch:
        match = _KEY.match(key)
        if not match or match["dataset"] != load_contract()["dataset"]:
            raise BadBatchReference(f"not a raw batch key: {key}")
        return cls._checked(match["dt"], int(match["window"]))

    @classmethod
    def from_id(cls, batch_id: str) -> Batch:
        match = _ID.match(batch_id)
        if not match:
            raise BadBatchReference(f"not a batch id: {batch_id}")
        return cls._checked(match["dt"], int(match["window"]))

    @classmethod
    def _checked(cls, dt: str, window: int) -> Batch:
        try:
            datetime.fromisoformat(dt)
        except ValueError as exc:
            raise BadBatchReference(f"invalid date {dt}") from exc
        if window >= load_contract()["windows_per_day"]:
            raise BadBatchReference(f"window {window} does not exist")
        return cls(dt, window)

    @property
    def id(self) -> str:
        return f"{self.dt}-w{self.window}"

    @property
    def hours(self) -> int:
        return 24 // load_contract()["windows_per_day"]

    @property
    def start(self) -> datetime:
        return datetime.fromisoformat(self.dt) + timedelta(hours=self.window * self.hours)

    @property
    def end(self) -> datetime:
        return self.start + timedelta(hours=self.hours)

    @property
    def is_weekend(self) -> bool:
        return self.start.weekday() >= 5

    def raw_key(self, filename: str = "part-0.parquet") -> str:
        return f"raw/{load_contract()['dataset']}/dt={self.dt}/window={self.window}/{filename}"

    @property
    def validated_key(self) -> str:
        # Fixed per batch: publishing the same batch twice overwrites, never appends.
        return f"validated/{load_contract()['dataset']}/dt={self.dt}/window={self.window}/data.parquet"
