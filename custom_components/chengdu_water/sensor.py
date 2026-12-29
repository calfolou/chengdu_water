"""Sensor platform for the Chengdu Water integration."""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ChengduWaterConfigEntry, ChengduWaterCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ChengduWaterConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            ArrearsSensor(coordinator, entry),
            PrepaidBalanceSensor(coordinator, entry),
            MeterReadingDateSensor(coordinator, entry),
            MonthlyUsageSensor(coordinator, entry),
            MonthlyCostSensor(coordinator, entry),
        ]
    )


class ChengduWaterEntity(CoordinatorEntity[ChengduWaterCoordinator], SensorEntity):
    """Base entity with shared device info."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ChengduWaterCoordinator,
        entry: ChengduWaterConfigEntry,
        key: str,
        name: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = name
        self._object_id_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"成都自来水 {coordinator.user_number}",
            manufacturer="成都市自来水有限责任公司",
            model="水费查询",
            configuration_url="https://weixin.cdwater.com.cn/cloud-pc/index.html#/",
        )

    @property
    def suggested_object_id(self) -> str | None:
        """Return the ASCII object id used to build the entity_id.

        HA slugifies entity names and strips non-ASCII characters, so a
        Chinese-only name would collapse into the device number.  Returning an
        explicit English key keeps entity_ids stable and readable.
        """
        return self._object_id_key


class ArrearsSensor(ChengduWaterEntity):
    """Total amount owed (共计欠费)."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:cash-remove"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "arrears", "欠费金额")

    @property
    def native_value(self) -> float:
        return self.coordinator.data["arrears"]["total"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        a = self.coordinator.data["arrears"]
        return {
            "water_fee": a["water_fee"],
            "penalty": a["penalty"],
            "garbage_fee": a["garbage_fee"],
            "unpaid_odd": a["unpaid_odd"],
            "prepaid_balance": a["prepaid_balance"],
        }


class PrepaidBalanceSensor(ChengduWaterEntity):
    """Prepaid balance (预付费余额)."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:wallet"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "prepaid_balance", "预付费余额")

    @property
    def native_value(self) -> float:
        return self.coordinator.data["arrears"]["prepaid_balance"]


class MeterReadingDateSensor(ChengduWaterEntity):
    """Latest meter reading date (抄表时间) and historical bill details."""

    _attr_icon = "mdi:calendar-clock"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "meter_reading_date", "抄表时间")

    @property
    def native_value(self) -> str | None:
        latest = self.coordinator.data.get("latest")
        return latest["date"] if latest else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        latest = data.get("latest")
        attrs: dict[str, Any] = {
            "readings": data.get("readings", []),
        }
        if latest:
            attrs.update(
                {
                    "month": latest["month"],
                    "usage": latest["usage"],
                    "cost": latest["cost"],
                }
            )
        return attrs


def _monthly_summary(monthly: dict[str, Any]) -> dict[str, Any]:
    return {
        month: {"usage": value["usage"], "cost": value["cost"]}
        for month, value in monthly.items()
    }


class MonthlyUsageSensor(ChengduWaterEntity):
    """Latest month's water usage (月度用水量), aggregated by month."""

    _attr_device_class = SensorDeviceClass.WATER
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "m³"
    _attr_icon = "mdi:water"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "monthly_usage", "月度用水量")

    @property
    def native_value(self) -> float | None:
        monthly = self.coordinator.data.get("monthly") or {}
        if not monthly:
            return None
        newest = next(iter(monthly))
        return monthly[newest]["usage"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        monthly = self.coordinator.data.get("monthly") or {}
        newest = next(iter(monthly), None)
        return {
            "month": newest,
            "monthly": _monthly_summary(monthly),
        }


class MonthlyCostSensor(ChengduWaterEntity):
    """Latest month's payable water cost (月度水费), aggregated by month."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:cash"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "monthly_cost", "月度水费")

    @property
    def native_value(self) -> float | None:
        monthly = self.coordinator.data.get("monthly") or {}
        if not monthly:
            return None
        newest = next(iter(monthly))
        return monthly[newest]["cost"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        monthly = self.coordinator.data.get("monthly") or {}
        newest = next(iter(monthly), None)
        return {
            "month": newest,
            "monthly": _monthly_summary(monthly),
        }
