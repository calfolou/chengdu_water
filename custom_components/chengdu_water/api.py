"""API client for the Chengdu Water cloud query platform."""
from __future__ import annotations

import base64
import json
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse
from uuid import uuid4

import requests
from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad

BASE_URL = "https://weixin.cdwater.com.cn"
API_BASE_URL = f"{BASE_URL}/gw/"
SSO_BASE_URL = "https://tfsmy.chengdu.gov.cn"
SSO_LOGIN_URL = f"{SSO_BASE_URL}/sso/login"
SSO_AUTHORIZE_URL = (
    f"{SSO_BASE_URL}/api/oauth/authorize"
    "?client_id=4f10817f-0312-4dad-a866-88b7d94a8d56"
    "&response_type=code"
    "&redirect_uri=https%3a%2f%2fweixin.cdwater.com.cn%2fcloud%2fcustomer-service-web-wx%2findex.html"
    "&scope=read"
)
SSO_PUBLIC_KEY_URL = f"{SSO_BASE_URL}/hang/generate"
SSO_SIGN = "fa9uuyhuh7q98h9h"
AES_KEY = "CD3AA0970EE44260A3157FABCE92AD77"
CHANNEL = "tfy"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0 Safari/537.36"
)


class WaterBillError(Exception):
    """Base error for the water bill client."""


class WaterBillAuthError(WaterBillError):
    """SSO authorization is missing, expired or incomplete."""


class WaterBillSessionExpiredError(WaterBillAuthError):
    """The water platform rejected the current authorization token."""


class WaterBillInvalidCredentialsError(WaterBillAuthError):
    """The city SSO rejected the supplied credentials."""


class WaterBillCaptchaError(WaterBillAuthError):
    """The city SSO requires an interactive captcha."""


class WaterBillQueryError(WaterBillError):
    """The remote endpoint returned an error message."""


class _SsoLoginPageParser(HTMLParser):
    """Read the SSO login form's action and hidden form values."""

    def __init__(self) -> None:
        super().__init__()
        self.action = ""
        self.fields: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form" and attributes.get("id") == "oauth_form":
            self.action = attributes.get("action") or ""
        if tag == "input" and attributes.get("name"):
            self.fields[attributes["name"]] = attributes.get("value") or ""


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
    """Client for Chengdu Water, authenticated through the city SSO."""

    def __init__(
        self,
        openid: str,
        utoken: str,
        username: str = "",
        password: str = "",
    ) -> None:
        self.openid = openid
        self.utoken = utoken
        self.username = username
        self.password = password
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})

    def _post(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        include_auth: bool = True,
    ) -> Any:
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "Channel": CHANNEL,
            "TraceId": str(uuid4()),
        }
        if include_auth:
            headers.update({"Utoken": self.utoken, "OpenId": self.openid})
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
            raise WaterBillSessionExpiredError(
                message or "水务平台授权已失效"
            )

        response.raise_for_status()

        if isinstance(parsed, (dict, list)):
            result = parsed
        else:
            if isinstance(parsed, str):
                text = parsed.strip()
            if not text:
                raise WaterBillQueryError("水费接口返回空响应")
            result = _aes_decrypt(text)

        if isinstance(result, dict):
            status = result.get("status")
            if status is not None and str(status) != "0":
                message = result.get("msg") or result.get("message")
                if str(status) in ("100", "101"):
                    raise WaterBillSessionExpiredError(
                        message or "水务平台授权已失效"
                    )
                raise WaterBillQueryError(
                    message or f"水费接口返回错误状态: {status}"
                )
        return result

    def login(self) -> None:
        """Exchange city SSO credentials for a water-platform authorization."""
        if not self.username or not self.password:
            raise WaterBillInvalidCredentialsError("缺少市民云用户名或密码")

        login_page = self.session.get(
            SSO_LOGIN_URL,
            params={"service": SSO_AUTHORIZE_URL},
            timeout=20,
        )
        login_page.raise_for_status()
        form = _SsoLoginPageParser()
        form.feed(login_page.text)
        service = form.fields.get("service")
        if not service or not form.action:
            raise WaterBillAuthError("无法读取市民云登录表单")

        login_count = re.search(
            r"\bloginCount\s*=\s*(\d+)", login_page.text
        )
        if login_count and int(login_count.group(1)) >= 3:
            raise WaterBillCaptchaError("市民云登录需要验证码")

        key_response = self.session.get(
            SSO_PUBLIC_KEY_URL,
            headers={"sign": SSO_SIGN, "Referer": login_page.url},
            timeout=20,
        )
        key_response.raise_for_status()
        key_payload = key_response.json()
        public_key_text = (
            key_payload.get("data", {}).get("public_key")
            if isinstance(key_payload, dict)
            and isinstance(key_payload.get("data"), dict)
            else None
        )
        if not public_key_text:
            raise WaterBillAuthError("无法获取市民云登录公钥")

        public_key = RSA.import_key(
            base64.b64decode(public_key_text, validate=True)
        )
        encrypted_credentials = PKCS1_v1_5.new(public_key).encrypt(
            json.dumps(
                {
                    "username": self.username,
                    "password": self.password,
                    "code": "",
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        form.fields["data"] = base64.b64encode(encrypted_credentials).decode(
            "ascii"
        )
        login_response = self.session.post(
            urljoin(login_page.url, form.action),
            data=form.fields,
            headers={"Referer": login_page.url},
            timeout=20,
        )
        login_response.raise_for_status()

        urls = [login_response.url]
        urls.extend(
            urljoin(previous.url, previous.headers["Location"])
            for previous in login_response.history
            if previous.headers.get("Location")
        )
        oauth_code = next(
            (
                values[0]
                for url in urls
                if (values := parse_qs(urlparse(url).query).get("code"))
            ),
            None,
        )
        if not oauth_code:
            login_count = re.search(
                r"\bloginCount\s*=\s*(\d+)", login_response.text
            )
            if login_count and int(login_count.group(1)) >= 3:
                raise WaterBillCaptchaError("市民云登录需要验证码")
            raise WaterBillInvalidCredentialsError(
                "市民云用户名或密码错误，或登录需要验证码"
            )
        # The PC app appends /#/tfyhome; the slash remains in its code query.
        if not oauth_code.endswith("/"):
            oauth_code += "/"

        token_data = _unwrap(
            self._post(
                "ww/system/0/wxInfo/getOpenidV2",
                {"id": oauth_code},
                include_auth=False,
            )
        )
        if not isinstance(token_data, dict):
            raise WaterBillAuthError("市民云登录未返回水务平台授权")
        openid = str(token_data.get("openId") or token_data.get("openid") or "")
        utoken = str(token_data.get("token") or token_data.get("utoken") or "")
        if not openid or not utoken:
            fields = ", ".join(sorted(token_data))
            raise WaterBillAuthError(
                f"市民云登录未返回完整水务平台授权（响应字段: {fields or '无'}）"
            )
        self.openid = openid
        self.utoken = utoken

    def get_bound_customers(self) -> list[dict[str, Any]]:
        payload = self._post("ww/system/0/wxCustomer/selectBindCusByOpenid", {"id": self.openid})
        return _items(payload)

    def query(self) -> dict[str, Any]:
        try:
            return self._query_once()
        except WaterBillSessionExpiredError:
            self.login()
            return self._query_once()

    def _query_once(self) -> dict[str, Any]:
        customers = self.get_bound_customers()
        if not customers:
            raise WaterBillAuthError("当前账号未绑定用水户号，请先在成水查询交费页面绑定")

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
