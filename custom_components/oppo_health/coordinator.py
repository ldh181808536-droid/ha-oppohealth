"""DataUpdateCoordinator for OPPO Health."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import OppoHealthAuthError, OppoHealthClient, OppoHealthError
from .const import (
    CONF_DEVICE_ID,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LOOKBACK_DAYS,
)

_LOGGER = logging.getLogger(__name__)

# 步数记录里 display==1 的行才是各来源（手机/手表等）的展示行，负数 sportMode 是内部合并行
_STEPS_PATHS = (
    "v2/c2s/sport/steps/queryStepsStatVersionList",
    "v1/c2s/sport/steps/pullStatVersionPageData",
)
_SLEEP_VERSION_PATH = "v3/c2s/health/sleep/querySleepDayStatVersion"
_SLEEP_DATA_PATH = "v5/c2s/health/sleep/querySleepDayStatData"
_HEART_RATE_PATHS = (
    "v3/c2s/health/heartRate/queryHeartRateDetailVersionList",
    "v5/c2s/health/heartRate/pullStatVersionPageData",
)
_BLOOD_OXYGEN_PATHS = (
    "v3/c2s/health/bloodOxygen/queryBloodOxygenDetailVersionList",
    "v5/c2s/health/bloodOxygen/pullStatVersionPageData",
)
_STRESS_PATHS = (
    "v2/c2s/health/stress/queryStressDetailVersion",
    "v5/c2s/health/stress/pullStatVersionPageData",
)
_WEIGHT_PATH = "v1/c2s/health/weight/queryUserWeight"


def _today_key() -> int:
    """本地日期 -> YYYYMMDD 整数，与云端 date 字段一致。"""
    lt = time.localtime()
    return lt.tm_year * 10000 + lt.tm_mon * 100 + lt.tm_mday


class OppoHealthDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """轮询 OPPO 健康云端数据。"""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
            config_entry=entry,
        )
        self.client = OppoHealthClient(
            async_get_clientsession(hass),
            entry.data[CONF_TOKEN],
            entry.data.get(CONF_DEVICE_ID, ""),
        )

    # ------------------------------------------------------------------ 更新
    async def _async_update_data(self) -> dict[str, Any]:
        since = int(time.time() * 1000) - LOOKBACK_DAYS * 86400_000
        data: dict[str, Any] = {}
        previous = self.data or {}
        auth_error: OppoHealthAuthError | None = None

        fetchers = (
            ("steps", lambda: self._fetch_steps(since)),
            ("sleep", lambda: self._fetch_sleep(since)),
            ("heart_rate", lambda: self._fetch_heart_rate(since)),
            ("blood_oxygen", lambda: self._fetch_blood_oxygen(since)),
            ("stress", lambda: self._fetch_stress(since)),
            ("weight", self._fetch_weight),
        )
        for key, fetcher in fetchers:
            try:
                result = await fetcher()
            except OppoHealthAuthError as err:
                auth_error = err
                break
            except OppoHealthError as err:
                _LOGGER.warning("拉取 %s 数据失败: %s", key, err)
                result = previous.get(key)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("解析 %s 数据失败", key)
                result = previous.get(key)
            if result is not None:
                data[key] = result

        if auth_error is not None:
            raise ConfigEntryAuthFailed(str(auth_error)) from auth_error
        # 全部失败时保留旧数据，避免实体变 unknown
        return data if data else previous

    # ------------------------------------------------------------ 通用小工具
    @staticmethod
    async def _versions_since(client: OppoHealthClient, path: str, since: int) -> list[int]:
        body = await client.post(path, {"modifiedTimestamp": since, "queryFlag": 0})
        values = (body or {}).get("modifiedTimestampList") or []
        return sorted(int(v) for v in values)

    @staticmethod
    async def _pull_by_version_range(
        client: OppoHealthClient, path: str, versions: list[int]
    ) -> list[dict[str, Any]]:
        body = await client.post(
            path,
            {
                "startModifiedTimestamp": versions[0],
                "endModifiedTimestamp": versions[-1],
            },
        )
        if isinstance(body, dict) and body.get("hasMore"):
            _LOGGER.debug("%s 返回 hasMore=1，只取了首页数据", path)
        return (body or {}).get("dataList") or []

    # ------------------------------------------------------------------ 步数
    async def _fetch_steps(self, since: int) -> dict[str, Any] | None:
        versions = await self._versions_since(self.client, _STEPS_PATHS[0], since)
        if not versions:
            return None
        rows = await self._pull_by_version_range(self.client, _STEPS_PATHS[1], versions)

        totals: dict[int, dict[str, float]] = {}
        goals: dict[int, int] = {}
        for row in rows:
            if row.get("display") not in (1, True):
                continue
            day = row.get("date")
            if not day:
                continue
            bucket = totals.setdefault(
                day, {"steps": 0, "distance_m": 0.0, "calories_kcal": 0.0, "active_ms": 0.0}
            )
            bucket["steps"] += int(row.get("totalSteps") or 0)
            bucket["distance_m"] += float(row.get("totalDistance") or 0)
            # totalCalories 单位 0.001 kcal
            bucket["calories_kcal"] += float(row.get("totalCalories") or 0) / 1000.0
            bucket["active_ms"] += float(row.get("totalDuration") or 0)
            if row.get("currentDayStepsGoal"):
                goals[day] = int(row["currentDayStepsGoal"])

        today = _today_key()
        if not totals:
            return None
        bucket = totals.get(today) or {"steps": 0, "distance_m": 0.0, "calories_kcal": 0.0, "active_ms": 0.0}
        goal = goals.get(today) or (goals[max(goals)] if goals else None)
        return {
            "date": today,
            "steps": int(bucket["steps"]),
            "distance_km": round(bucket["distance_m"] / 1000.0, 2),
            "calories_kcal": round(bucket["calories_kcal"], 1),
            "active_minutes": round(bucket["active_ms"] / 60000.0, 1),
            "goal": goal,
        }

    # ------------------------------------------------------------------ 睡眠
    async def _fetch_sleep(self, since: int) -> dict[str, Any] | None:
        versions = await self._versions_since(self.client, _SLEEP_VERSION_PATH, since)
        if not versions:
            return None
        best: dict[str, Any] | None = None
        for version in versions[-3:]:
            body = await self.client.post(
                _SLEEP_DATA_PATH, {"modifiedTimestamp": version}
            )
            for rec in body or []:
                if best is None or (rec.get("date") or 0) > (best.get("date") or 0):
                    best = rec
        if not best:
            return None
        return {
            "date": best.get("date"),
            "sleep_in": best.get("sleepInTime"),
            "sleep_out": best.get("sleepOutTime"),
            "total_min": best.get("totalSleepTime"),
            "deep_min": best.get("totalDeepSleepTime"),
            "light_min": best.get("totalLightlySleepTime"),
            "rem_min": best.get("totalREMSleepTime"),
            "wake_min": best.get("totalWakeTime"),
            "score": best.get("score") or None,
        }

    # ------------------------------------------------------------------ 心率
    async def _fetch_heart_rate(self, since: int) -> dict[str, Any] | None:
        versions = await self._versions_since(self.client, _HEART_RATE_PATHS[0], since)
        if not versions:
            return None
        rows = await self._pull_by_version_range(self.client, _HEART_RATE_PATHS[1], versions)
        if not rows:
            return None
        rec = max(rows, key=lambda r: r.get("date") or 0)
        return {
            "date": rec.get("date"),
            "avg": rec.get("averageHeartRate"),
            "min": rec.get("minHeartRate"),
            "max": rec.get("maxHeartRate"),
            "rest": rec.get("restHeartRate"),
        }

    # ------------------------------------------------------------------ 血氧
    async def _fetch_blood_oxygen(self, since: int) -> dict[str, Any] | None:
        versions = await self._versions_since(self.client, _BLOOD_OXYGEN_PATHS[0], since)
        if not versions:
            return None
        rows = await self._pull_by_version_range(
            self.client, _BLOOD_OXYGEN_PATHS[1], versions
        )
        if not rows:
            return None
        rec = max(rows, key=lambda r: r.get("date") or 0)
        return {
            "date": rec.get("date"),
            "avg": rec.get("averageBloodOxygenSaturation"),
            "min": rec.get("minBloodOxygenSaturation"),
            "max": rec.get("maxBloodOxygenSaturation"),
        }

    # ------------------------------------------------------------------ 压力
    async def _fetch_stress(self, since: int) -> dict[str, Any] | None:
        versions = await self._versions_since(self.client, _STRESS_PATHS[0], since)
        if not versions:
            return None
        rows = await self._pull_by_version_range(self.client, _STRESS_PATHS[1], versions)
        if not rows:
            return None
        rec = max(rows, key=lambda r: r.get("date") or 0)
        return {
            "date": rec.get("date"),
            "avg": rec.get("averageStress"),
            "min": rec.get("minStress"),
            "max": rec.get("maxStress"),
        }

    # ------------------------------------------------------------------ 体重
    async def _fetch_weight(self) -> dict[str, Any] | None:
        rows = await self.client.post(_WEIGHT_PATH, {})
        if not isinstance(rows, list) or not rows:
            return None
        def _ts(r: dict[str, Any]) -> float:
            return float(r.get("measurementTime") or r.get("modifiedTime") or 0)
        rec = max(rows, key=_ts)
        weight = rec.get("weight")
        bmi = rec.get("bmi")
        return {
            "kg": round(float(weight) / 1000.0, 2) if weight not in (None, "") else None,
            "bmi": round(float(bmi), 1) if bmi not in (None, "") else None,
            "time": int(_ts(rec)) or None,
        }
