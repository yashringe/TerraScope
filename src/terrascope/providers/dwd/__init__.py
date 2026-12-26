"""Daily station observations from the German weather service (DWD)."""

from terrascope.providers.dwd.merge import merge_releases
from terrascope.providers.dwd.provider import HOST, DwdDailyProvider

__all__ = ["HOST", "DwdDailyProvider", "merge_releases"]
