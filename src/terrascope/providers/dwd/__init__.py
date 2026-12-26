"""Daily station observations from the German weather service (DWD)."""

from terrascope.providers.dwd.merge import MergeResult, merge_releases
from terrascope.providers.dwd.provider import HOST, DwdDailyProvider

__all__ = ["HOST", "DwdDailyProvider", "MergeResult", "merge_releases"]
