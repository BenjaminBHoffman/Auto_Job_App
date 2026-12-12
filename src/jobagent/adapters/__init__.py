"""ATS adapters, picked by the ATS a job's URL points at."""
from __future__ import annotations

from .ashby import AshbyAdapter
from .base import AdapterError, BaseAdapter, NeedsHuman, Stuck
from .greenhouse import GreenhouseAdapter
from .lever import LeverAdapter
from .workday import WorkdayAdapter

ADAPTERS: dict[str, type[BaseAdapter]] = {
    "greenhouse": GreenhouseAdapter,
    "lever": LeverAdapter,
    "ashby": AshbyAdapter,
    "workday": WorkdayAdapter,
}


def adapter_for(job, profile: dict, settings: dict) -> BaseAdapter | None:
    cls = ADAPTERS.get(job.ats)
    return cls(profile, settings) if cls else None


__all__ = ["ADAPTERS", "AdapterError", "BaseAdapter", "NeedsHuman", "Stuck", "adapter_for"]
