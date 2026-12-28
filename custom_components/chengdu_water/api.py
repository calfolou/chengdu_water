"""API client and response parser for Chengdu Water (cdwater.com.cn).

The website protects its bill query with a two-character Chinese CAPTCHA.
This module fetches the CAPTCHA, cleans it up locally (Pillow) and recognises
it with Baidu AI's free online OCR service (通用文字识别标准版), then queries
the bill endpoint. No heavy local OCR dependency is required, so the
integration runs cleanly inside the official Home Assistant Docker image.
"""
from __future__ import annotations

import base64
from collections import deque
import io
import logging
import random
import re
import time
from typing import Any

import requests
from bs4 import BeautifulSoup
from PIL import Image

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://www.cdwater.com.cn"
PAGE_URL = f"{BASE_URL}/htm/waterbill.html"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

DEFAULT_MAX_ATTEMPTS = 10
RETRY_DELAY_SECONDS = 5
DETAIL_TITLE = "客户近一年水费缴费及欠费明细"

# Baidu AI OCR (free tier: 通用文字识别标准版, 1000 calls / month for
# verified personal accounts).
BAIDU_TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
BAIDU_OCR_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/general_basic"
BAIDU_TOKEN_SAFETY_SECONDS = 300
# Error codes that mean the OCR service itself is unusable (bad key, no
# permission, quota exhausted, ...). Retrying will not help.
BAIDU_FATAL_CODES = {4, 6, 14, 17, 18, 19, 100}
# Error codes that mean the token expired / is invalid -> refresh once.
BAIDU_TOKEN_ERROR_CODES = {110, 111}
# Error codes that mean the image could not be read -> treat as OCR miss.
BAIDU_IMAGE_ERROR_CODES = {216200, 216201, 216202, 216203, 216630, 282000}


class WaterBillError(Exception):
    """Base error for the water bill client."""


class WaterBillCaptchaError(WaterBillError):
    """CAPTCHA recognition failed after all retries."""


class WaterBillOcrError(WaterBillError):
    """The online OCR service is misconfigured, unreachable or out of quota."""


class WaterBillQueryError(WaterBillError):
    """The remote endpoint returned an error message."""


def _is_valid_code(code: str) -> bool:
    """CAPTCHA codes are exactly two CJK characters."""
    return len(code) == 2 and all("\u4e00" <= c <= "\u9fff" for c in code)


def _to_float(value: Any) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def preprocess_captcha(image_bytes: bytes) -> bytes:
    """Remove noise dots from the CAPTCHA and enlarge it for better OCR.

    The CAPTCHA is a small (56x28) BMP with two dark Chinese characters
    surrounded by scattered single-pixel noise dots. Removing tiny connected
    components and upscaling makes general-purpose OCR much more reliable.
    """
    try:
        image = Image.open(io.BytesIO(image_bytes)).convert("L")
    except Exception:  # noqa: BLE001
        return image_bytes

    width, height = image.size
    pixels = image.load()
    dark = {
        (x, y)
        for y in range(height)
        for x in range(width)
        if pixels[x, y] < 128
    }

    # Noise dots are only a few pixels; the characters are far larger.
    min_area = max(12, int(width * height * 0.01))
    keep: set[tuple[int, int]] = set()
    visited: set[tuple[int, int]] = set()
    for start in dark:
        if start in visited:
            continue
        queue = deque([start])
        visited.add(start)
        component: list[tuple[int, int]] = []
        while queue:
            x, y = queue.popleft()
            component.append((x, y))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    neighbour = (x + dx, y + dy)
                    if neighbour in dark and neighbour not in visited:
                        visited.add(neighbour)
                        queue.append(neighbour)
        if len(component) >= min_area:
            keep.update(component)

    clean = Image.new("L", (width, height), 255)
    clean_pixels = clean.load()
    for x, y in keep:
        clean_pixels[x, y] = 0

    scale = max(2, 200 // max(height, 1))
    clean = clean.resize((width * scale, height * scale), Image.LANCZOS)

    padded = Image.new("L", (clean.width + 20, clean.height + 20), 255)
    padded.paste(clean, (10, 10))

    buffer = io.BytesIO()
    padded.save(buffer, format="PNG")
    return buffer.getvalue()


def _extract_captcha_candidates(data: dict[str, Any]) -> list[str]:
    """Extract the two CJK characters from a Baidu OCR response."""
    words = "".join(
        str(item.get("words", ""))
        for item in (data.get("words_result") or [])
    )
    cjk = "".join(ch for ch in words if "\u4e00" <= ch <= "\u9fff")
    if len(cjk) == 2:
        return [cjk]
    if len(cjk) > 2:
        # OCR sometimes reads a noise dot as an extra character.
        return [cjk[:2]]
    return []


class BaiduOcr:
    """Minimal Baidu AI OCR client (free 通用文字识别标准版)."""

    def __init__(self, api_key: str, secret_key: str) -> None:
        self._api_key = api_key
        self._secret_key = secret_key
        self._token: str | None = None
        self._token_expires_at = 0.0

    def _fetch_token(self) -> str:
        try:
            response = requests.post(
                BAIDU_TOKEN_URL,
                params={
                    "grant_type": "client_credentials",
                    "client_id": self._api_key,
                    "client_secret": self._secret_key,
                },
                headers={"User-Agent": USER_AGENT},
                timeout=20,
            )
            data = response.json()
        except (requests.RequestException, ValueError) as err:
            raise WaterBillOcrError(f"无法连接百度 OCR 服务: {err}") from err

        token = data.get("access_token")
        if not token:
            desc = (
                data.get("error_description")
                or data.get("error")
                or str(data)[:200]
            )
            raise WaterBillOcrError(f"获取百度 OCR 访问令牌失败: {desc}")

        self._token = token
        expires_in = int(data.get("expires_in", 2592000))
        self._token_expires_at = (
            time.time() + expires_in - BAIDU_TOKEN_SAFETY_SECONDS
        )
        return token

    def _get_token(self, refresh: bool = False) -> str:
        if refresh or not self._token or time.time() >= self._token_expires_at:
            return self._fetch_token()
        return self._token

    def recognize(self, image_bytes: bytes) -> list[str]:
        """Return candidate CAPTCHA strings recognised by Baidu OCR."""
        image = preprocess_captcha(image_bytes)
        encoded = base64.b64encode(image).decode("ascii")

        for attempt in range(2):
            token = self._get_token(refresh=attempt > 0)
            try:
                response = requests.post(
                    BAIDU_OCR_URL,
                    params={"access_token": token},
                    data={
                        "image": encoded,
                        "detect_direction": "false",
                        "paragraph": "false",
                    },
                    headers={
                        "User-Agent": USER_AGENT,
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    timeout=20,
                )
                data = response.json()
            except (requests.RequestException, ValueError) as err:
                raise WaterBillOcrError(f"百度 OCR 请求失败: {err}") from err

            if "error_code" not in data:
                candidates = _extract_captcha_candidates(data)
                return [code for code in candidates if _is_valid_code(code)]

            code = data.get("error_code")
            message = data.get("error_msg", "")
            if code in BAIDU_TOKEN_ERROR_CODES and attempt == 0:
                continue
            if code in BAIDU_FATAL_CODES:
                raise WaterBillOcrError(
                    f"百度 OCR 调用失败（错误码 {code}：{message}），"
                    "请检查 API Key/Secret Key 或免费额度是否用尽"
                )
            if code in BAIDU_IMAGE_ERROR_CODES:
                _LOGGER.debug(
                    "Baidu OCR could not read captcha: %s %s", code, message
                )
                return []
            raise WaterBillOcrError(
                f"百度 OCR 调用失败（错误码 {code}：{message}）"
            )
        return []


def parse_detail_html(html: str) -> list[dict[str, Any]]:
    """Parse the '近一年水费缴费及欠费明细' table.

    Returns readings sorted by meter-reading date (newest first), each with
    the concrete date and the month it belongs to.
    """
    soup = BeautifulSoup(html or "", "html.parser")

    table = None
    # Locate the target table by its title paragraph: the data table is the
    # next table in document order after the title.
    for p in soup.find_all("p"):
        if DETAIL_TITLE in p.get_text():
            table = p.find_next("table")
            break

    # Fallback: find a table whose own header row contains 查表时间 and 用水量.
    if table is None:
        for candidate in soup.find_all("table"):
            rows = candidate.find_all("tr")
            if not rows:
                continue
            headers = [c.get_text(strip=True) for c in rows[0].find_all("td")]
            if "查表时间" in headers and any("用水量" in h for h in headers):
                table = candidate
                break

    if table is None:
        return []

    rows = table.find_all("tr")
    if len(rows) < 2:
        return []

    headers = [c.get_text(strip=True) for c in rows[0].find_all("td")]
    index: dict[str, int] = {name: i for i, name in enumerate(headers)}

    def _col(*keywords: str) -> int | None:
        for kw in keywords:
            for header, idx in index.items():
                if kw in header:
                    return idx
        return None

    i_date = _col("查表时间")
    i_usage = _col("用水量")
    i_cost = _col("应缴水费")
    if i_date is None or i_usage is None or i_cost is None:
        return []

    readings: list[dict[str, Any]] = []
    for tr in rows[1:]:
        cells = tr.find_all("td")
        if len(cells) <= max(i_date, i_usage, i_cost):
            continue
        date_raw = cells[i_date].get_text(strip=True)
        if not re.fullmatch(r"\d{8}", date_raw):
            continue
        readings.append(
            {
                "date": f"{date_raw[:4]}-{date_raw[4:6]}-{date_raw[6:8]}",
                "month": f"{date_raw[:4]}-{date_raw[4:6]}",
                "usage": _to_float(cells[i_usage].get_text(strip=True)),
                "cost": _to_float(cells[i_cost].get_text(strip=True)),
            }
        )

    readings.sort(key=lambda r: r["date"], reverse=True)
    return readings


def aggregate_monthly(readings: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Aggregate usage and cost per month, newest month first."""
    monthly: dict[str, dict[str, Any]] = {}
    for reading in readings:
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
    return {month: monthly[month] for month in sorted(monthly, reverse=True)}


def parse_response(parts: list[str]) -> dict[str, Any]:
    """Turn the ``w|f``-split response into a structured dict."""
    arrears = {
        "water_fee": _to_float(parts[1]) if len(parts) > 1 else 0.0,
        "penalty": _to_float(parts[2]) if len(parts) > 2 else 0.0,
        "garbage_fee": _to_float(parts[3]) if len(parts) > 3 else 0.0,
        "total": _to_float(parts[4]) if len(parts) > 4 else 0.0,
        "unpaid_odd": _to_float(parts[5]) if len(parts) > 5 else 0.0,
        "prepaid_balance": _to_float(parts[6]) if len(parts) > 6 else 0.0,
    }
    readings = parse_detail_html(parts[7] if len(parts) > 7 else "")
    monthly = aggregate_monthly(readings)
    return {
        "arrears": arrears,
        "readings": readings,
        "monthly": monthly,
        "latest": readings[0] if readings else None,
    }


class WaterBillClient:
    """Query the Chengdu Water bill endpoint with online OCR CAPTCHA solving."""

    def __init__(
        self,
        ocr_api_key: str,
        ocr_secret_key: str,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        self._max_attempts = max_attempts
        self._ocr = BaiduOcr(ocr_api_key, ocr_secret_key)

    def query(self, user_number: str) -> dict[str, Any]:
        """Query the bill, retrying CAPTCHAs until it succeeds."""
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})
        try:
            return self._query_loop(session, user_number)
        except requests.RequestException as err:
            raise WaterBillQueryError(f"网络请求失败: {err}") from err

    def _query_loop(
        self, session: requests.Session, user_number: str
    ) -> dict[str, Any]:
        session.get(PAGE_URL, timeout=20)

        for attempt in range(self._max_attempts):
            resp = session.get(
                f"{BASE_URL}/record_{random.random():.6f}.html", timeout=20
            )
            image = resp.content

            candidates = self._ocr.recognize(image)
            if not candidates:
                _LOGGER.debug(
                    "OCR found no valid CAPTCHA code (attempt %s)", attempt + 1
                )
            else:
                for code in candidates:
                    query_resp = session.get(
                        f"{BASE_URL}/htm/getdbsign_{random.random():.6f}.html",
                        params={
                            "method": "getwaterbillsign",
                            "kh": user_number,
                            "yzm": code,
                        },
                        timeout=40,
                    )
                    parts = query_resp.text.split("w|f")
                    if parts and parts[0] == "1" and len(parts) >= 8:
                        _LOGGER.debug(
                            "Water bill query succeeded on attempt %s", attempt + 1
                        )
                        return parse_response(parts)
                    message = (
                        parts[1] if len(parts) > 1 else query_resp.text[:100]
                    )
                    if "验证码" in message:
                        continue  # wrong CAPTCHA -> try next candidate / image
                    raise WaterBillQueryError(message)

            if attempt < self._max_attempts - 1:
                _LOGGER.debug(
                    "Waiting %s seconds before retry attempt %s",
                    RETRY_DELAY_SECONDS,
                    attempt + 2,
                )
                time.sleep(RETRY_DELAY_SECONDS)

        raise WaterBillCaptchaError("验证码识别失败，请稍后重试")
