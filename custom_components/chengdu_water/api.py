"""API client for the Chengdu Water WeChat cloud query platform."""
from __future__ import annotations

import json
import logging
import time
import base64
from typing import Any
from uuid import uuid4

import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://weixin.cdwater.com.cn"
API_BASE_URL = f"{BASE_URL}/gw/"
AES_KEY = "CD3AA0970EE44260A3157FABCE92AD77"
CHANNEL = "wwt"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0 Safari/537.36"
)


class WaterBillError(Exception):
    """Base error for the water bill client."""


class WaterBillAuthError(WaterBillError):
    """WeChat authorization is missing, expired or incomplete."""


class WaterBillQueryError(WaterBillError):
    """The remote endpoint returned an error message."""


def _unwrap(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    data = value.get("data")
    if isinstance(data, dict):
        return data
    records = value.get("records")
    if isinstance(records, list):
        return records
    return value


def _items(value: Any) -> list[dict[str, Any]]:
    value = _unwrap(value)
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        for key in ("data", "records", "list", "rows"):
            nested = value.get(key)
            if isinstance(nested, list):
                return [item for item in nested if isinstance(item, dict)]
    return []


def _first(*values: Any, default: Any = None) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return default


def _float(value: Any) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def _aes_encrypt(payload: dict[str, Any]) -> str:
    cipher = AES.new(AES_KEY.encode("utf-8"), AES.MODE_ECB)
    encrypted = cipher.encrypt(pad(json.dumps(payload, ensure_ascii=False).encode("utf-8"), AES.block_size))
    return base64.b64encode(encrypted).decode("ascii")


def _aes_decrypt(text: str) -> Any:
    text = text.strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            text = json.loads(text)
        except json.JSONDecodeError:
            pass

    cipher = AES.new(AES_KEY.encode("utf-8"), AES.MODE_ECB)
    candidates = []
    if len(text) >= 20:
        candidates.append(text[:7] + text[20:] + text[7:20])
    candidates.append(text)

    last_error: Exception | None = None
    for candidate in candidates:
        try:
            raw = base64.b64decode(candidate, validate=True)
            decrypted = unpad(cipher.decrypt(raw), AES.block_size)
            return json.loads(decrypted.decode("utf-8"))
        except (ValueError, base64.binascii.Error, json.JSONDecodeError) as err:
            last_error = err

    raise WaterBillQueryError(
        f"无法解析水费接口响应: {last_error or '未知 AES 解密错误'}"
    )


class ChengduWaterClient:
    """Client for the new WeChat-authorized Chengdu Water platform."""

    def __init__(self, openid: str, utoken: str) -> None:
        self.openid = openid
        self.utoken = utoken
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})

    @staticmethod
    def create_qrcode_session() -> dict[str, Any]:
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})
        response = session.post(
            f"{API_BASE_URL}ww/system/0/wxInfo/qrcode/create",
            headers={
                "Content-Type": "application/json;charset=UTF-8",
                "Channel": CHANNEL,
                "TraceId": str(uuid4()),
            },
            data=_aes_encrypt({}),
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        data = _unwrap(payload)
        if payload.get("status") not in (None, "0", 0) or not isinstance(data, dict):
            raise WaterBillAuthError(payload.get("message") or "二维码会话创建失败")
        return data

    @staticmethod
    def poll_qrcode_status(session_id: str, polling_secret: str) -> dict[str, Any]:
        response = requests.get(
            f"{API_BASE_URL}ww/system/0/wxInfo/qrcode/status",
            params={"session_id": session_id, "_t": int(time.time() * 1000)},
            headers={
                "Channel": CHANNEL,
                "TraceId": str(uuid4()),
                "X-Polling-Secret": polling_secret,
                "Cache-Control": "no-cache, no-store, max-age=0, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        data = _unwrap(payload)
        return data if isinstance(data, dict) else payload

    def _post(self, path: str, payload: dict[str, Any]) -> Any:
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "Channel": CHANNEL,
            "TraceId": str(uuid4()),
            "Utoken": self.utoken,
            "OpenId": self.openid,
        }
        response = self.session.post(
            f"{API_BASE_URL}{path}",
            headers=headers,
            data=_aes_encrypt(payload),
            timeout=30,
        )
        text = response.text.strip()
        try:
            parsed = response.json()
        except ValueError:
            parsed = None

        if response.status_code in (401, 403):
            message = None
            if isinstance(parsed, dict):
                message = parsed.get("msg") or parsed.get("message")
            raise WaterBillAuthError(message or "微信登录已失效，请重新扫码授权")

        response.raise_for_status()

        if isinstance(parsed, dict) or isinstance(parsed, list):
            return parsed
        if isinstance(parsed, str):
            text = parsed.strip()

        if isinstance(text, str) and text:
            return _aes_decrypt(text)
        raise WaterBillQueryError("水费接口返回空响应")

    def get_bound_customers(self) -> list[dict[str, Any]]:
        payload = self._post("ww/system/0/wxCustomer/selectBindCusByOpenid", {"id": self.openid})
        return _items(payload)

    def keepalive(self) -> bool:
        """Call a lightweight authenticated endpoint to keep the server session active."""
        payload = self._post(
            "ww/system/0/wxCustomer/selectBindCusByOpenid",
            {"id": self.openid},
        )
        return bool(_items(payload))

    def query(self) -> dict[str, Any]:
        customers = self.get_bound_customers()
        if not customers:
            raise WaterBillAuthError("当前微信未绑定用水户号，请先在成水查询交费页面绑定")

        customer = customers[0]
        customer_code = str(_first(customer.get("cusNo"), customer.get("sCid"), customer.get("customerCode"), default=""))
        if not customer_code:
            raise WaterBillAuthError("无法读取绑定的用水户号")

        payload = {"id": customer_code, "sCid": customer_code}
        summary = self._post(
            "ww/system/0/kgShuifeiCxlingtouTest/getShouldPaymenSummary",
            payload,
        )
        readings = self._post(
            "ww/system/0/kgShuifeiCxlingtouTest/listByNearlyYearV2",
            payload,
        )
        overdue = self._post(
            "ww/system/0/kgShuifeiCxlingtouTest/overdueBillListV2",
            payload,
        )
        return self._normalize(customer_code, summary, readings, overdue)

    def _normalize(
        self,
        customer_code: str,
        summary: Any,
        readings: Any,
        overdue: Any,
    ) -> dict[str, Any]:
        summary = _unwrap(summary)
        if not isinstance(summary, dict):
            summary = {}

        total = _float(_first(
            summary.get("totalMoney"),
            summary.get("shouldPayMoney"),
            summary.get("totalarrearmoney"),
        ))
        water_fee = _float(_first(summary.get("arrearMoney"), summary.get("arrearmoney"), 0))
        prepaid = _float(_first(summary.get("balance"), 0))
        garbage_fee = _float(_first(summary.get("garbageArrearMoney"), summary.get("garbagefee"), 0))
        water_plan_fee = _float(_first(summary.get("waterPlanArrearMoney"), summary.get("waterplanfee"), 0))

        normalized_readings: list[dict[str, Any]] = []
        for item in _items(readings):
            date_raw = str(_first(item.get("readTime"), item.get("dlChaoBiaoRQ"), default="")).split(" ")[0]
            date = date_raw
            if len(date_raw) >= 8 and "-" not in date_raw:
                date = f"{date_raw[:4]}-{date_raw[4:6]}-{date_raw[6:8]}"
            elif len(date_raw) >= 10:
                date = date_raw[:10]
            month = date[:7] if len(date) >= 7 else ""
            if not month:
                continue
            normalized_readings.append(
                {
                    "date": date,
                    "month": month,
                    "usage": _float(_first(item.get("amount"), item.get("iChaoJianSL"), 0)),
                    "cost": _float(_first(
                        item.get("ysMoney"),
                        item.get("nYingShouJE"),
                        item.get("waterFee"),
                        item.get("cost"),
                        item.get("dYingsJSS"),
                        0,
                    )),
                }
            )

        normalized_readings.sort(key=lambda item: item["date"], reverse=True)
        monthly: dict[str, dict[str, Any]] = {}
        for reading in normalized_readings:
            month = reading["month"]
            entry = monthly.setdefault(month, {"usage": 0.0, "cost": 0.0, "readings": []})
            entry["usage"] = round(entry["usage"] + reading["usage"], 3)
            entry["cost"] = round(entry["cost"] + reading["cost"], 2)
            entry["readings"].append(
                {
                    "date": reading["date"],
                    "usage": reading["usage"],
                    "cost": reading["cost"],
                }
            )
        monthly = {month: monthly[month] for month in sorted(monthly, reverse=True)}

        return {
            "customer_code": customer_code,
            "arrears": {
                "water_fee": water_fee,
                "penalty": 0.0,
                "garbage_fee": garbage_fee,
                "total": total,
                "unpaid_odd": water_plan_fee,
                "prepaid_balance": prepaid,
            },
            "readings": normalized_readings,
            "monthly": monthly,
            "latest": normalized_readings[0] if normalized_readings else None,
            "overdue": _items(overdue),
        }
