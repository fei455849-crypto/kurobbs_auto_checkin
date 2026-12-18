import os
import sys
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import requests
from loguru import logger

from ext_notification import NotificationService
from logging_utils import configure_logger
from settings import Settings, SettingsError, parse_bool


class ExchangeError(Exception):
    """Raised when a scheduled goods exchange cannot be completed safely."""


class KurobbsGoodsExchange:
    API_BASE = "https://api.kurobbs.com"
    ADDRESS_URL = "https://user-zone-api.kurogame.com/logistics/delivery-address/list.lg"
    GAME_ID = 3
    PHYSICAL_GOODS_TYPE = 2
    BEIJING_TZ = ZoneInfo("Asia/Shanghai")
    POLL_INTERVAL_SECONDS = 1
    ORDER_WINDOW = timedelta(minutes=5)

    def __init__(self, token: str, dry_run: bool = True):
        if not token:
            raise ExchangeError("TOKEN is required to exchange goods.")

        self.token = token
        self.dry_run = dry_run
        self.session = requests.Session()
        self.headers = {
            "osversion": "Android",
            "devcode": "2fba3859fe9bfe9099f2696b8648c2c6",
            "distinct_id": str(uuid.uuid4()),
            "countrycode": "CN",
            "ip": "10.0.2.233",
            "model": "2211133C",
            "source": "android",
            "lang": "zh-Hans",
            "version": "2.2.2",
            "versioncode": "2220",
            "channelid": "2",
            "token": self.token,
            "cookie": f"user_token={self.token}",
            "content-type": "application/x-www-form-urlencoded",
            "accept-encoding": "gzip",
            "user-agent": "okhttp/3.11.0",
        }

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        data: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        try:
            response = self.session.request(
                method,
                url,
                data=data,
                headers=headers or self.headers,
                timeout=12,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise ExchangeError(f"Request to {url} failed: {exc}") from exc
        except ValueError as exc:
            raise ExchangeError(f"Invalid JSON response from {url}") from exc

        if not isinstance(payload, dict):
            raise ExchangeError(f"Invalid response format from {url}")
        if payload.get("code") == 220:
            raise ExchangeError("TOKEN 已失效或过期，请更新仓库 GitHub Actions Secret TOKEN。")
        if payload.get("code") != 200:
            raise ExchangeError(
                f"Request to {url} failed: {payload.get('msg', 'unknown API error')}"
            )
        return payload

    def get_balance(self) -> int:
        payload = self._request_json(
            "POST",
            f"{self.API_BASE}/encourage/gold/getTotalGold",
        )
        try:
            return int(payload["data"]["goldNum"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ExchangeError("Could not read the current Kurol Coin balance.") from exc

    def get_default_address(self) -> Dict[str, Any]:
        before_create = self._request_json(
            "POST",
            f"{self.API_BASE}/encourage/order/beforeCreate",
        )
        permit_token = (before_create.get("data") or {}).get("permitToken")
        if not permit_token:
            raise ExchangeError("Could not obtain the address access token.")

        address_headers = {
            "accesstoken": permit_token,
            "kr-ver": "1.1.0",
            "accept-language": "zh-Hans,zh-CN,en-US",
            "user-agent": (
                "Mozilla/5.0 (Linux; Android 9) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Version/4.0 Chrome/114.0.0.0 "
                "Mobile Safari/537.36 Kuro/2.2.2 KuroGameBox/2.2.2"
            ),
            "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
            "accept": "*/*",
            "origin": "https://web-static.kurobbs.com",
            "x-requested-with": "com.kurogame.kjq",
            "referer": "https://web-static.kurobbs.com/",
        }
        payload = self._request_json(
            "GET",
            self.ADDRESS_URL,
            headers=address_headers,
        )
        addresses = payload.get("data")
        if not isinstance(addresses, list):
            raise ExchangeError("Could not read saved delivery addresses.")

        default_address = next(
            (
                address
                for address in addresses
                if address.get("isDefault") in (True, 1, "true", "True")
            ),
            None,
        )
        required_fields = ("name", "tel", "province", "city", "district", "fullAddress")
        if not default_address or any(not default_address.get(field) for field in required_fields):
            raise ExchangeError(
                "No complete default delivery address is configured in the Kurobbs app."
            )
        logger.info("A complete default delivery address is configured.")
        return default_address

    def get_goods(self) -> List[Dict[str, Any]]:
        payload = self._request_json(
            "POST",
            f"{self.API_BASE}/encourage/commodity/list",
            data={"gameId": self.GAME_ID, "pageIndex": 1, "pageSize": 20},
        )
        goods = (payload.get("data") or {}).get("commodityList")
        if not isinstance(goods, list):
            raise ExchangeError("Could not read the goods list.")
        return goods

    @classmethod
    def select_candidate(
        cls,
        goods: List[Dict[str, Any]],
        target_time: datetime,
        balance: int,
        now: datetime,
    ) -> Optional[Dict[str, Any]]:
        candidates = []
        window_start = target_time - timedelta(minutes=1)
        window_end = target_time + cls.ORDER_WINDOW

        for item in goods:
            try:
                if int(item.get("gameId", 0)) != cls.GAME_ID:
                    continue
                if int(item.get("commodityType", 0)) != cls.PHYSICAL_GOODS_TYPE:
                    continue
                if int(item.get("commodityStatus", -1)) != 0:
                    continue
                if item.get("isSellout") in (True, 1, "1", "true", "True"):
                    continue
                if int(item.get("totalSurplusStock", 0)) < 1:
                    continue
                if int(item.get("currentUserLimitBuy", 1)) < 1:
                    continue
                price = int(item["commodityPrice"])
                if price <= 0:
                    continue
                sale_time = datetime.fromtimestamp(
                    int(item["saleTime"]) / 1000,
                    tz=cls.BEIJING_TZ,
                )
            except (KeyError, TypeError, ValueError, OSError):
                continue

            if price > balance or not window_start <= sale_time <= window_end:
                continue
            if sale_time > now:
                continue
            candidates.append((price, sale_time, item))

        if not candidates:
            return None
        return min(candidates, key=lambda candidate: (candidate[0], candidate[1]))[2]

    def create_order(
        self,
        item: Dict[str, Any],
        address: Dict[str, Any],
    ) -> str:
        payload = self._request_json(
            "POST",
            f"{self.API_BASE}/encourage/order/create",
            data={
                "commodityCode": item["commodityCode"],
                "commodityNum": 1,
                "province": address["province"],
                "city": address["city"],
                "area": address["district"],
                "detail": address["fullAddress"],
                "mobile": address["tel"],
                "receiver": address["name"],
                "gameId": self.GAME_ID,
            },
        )
        order_code = (payload.get("data") or {}).get("orderCode")
        if not order_code:
            raise ExchangeError("Order API returned success without an order number.")
        return str(order_code)

    def run(self, now: Optional[datetime] = None) -> Optional[str]:
        now = now or datetime.now(self.BEIJING_TZ)
        if now.tzinfo is None:
            now = now.replace(tzinfo=self.BEIJING_TZ)
        if now.day != 30 and not self.dry_run:
            raise ExchangeError("Live exchange is only allowed on the 30th day of the month.")

        target_time = now.replace(day=30, hour=12, minute=0, second=0, microsecond=0)
        balance = self.get_balance()
        address = self.get_default_address()
        logger.info("Current Kurol Coin balance: {}", balance)

        if self.dry_run:
            logger.info("DRY_RUN enabled; no order will be submitted.")
            return None

        while datetime.now(self.BEIJING_TZ) < target_time:
            remaining = (target_time - datetime.now(self.BEIJING_TZ)).total_seconds()
            time.sleep(min(1, max(0, remaining)))

        deadline = target_time + self.ORDER_WINDOW
        while datetime.now(self.BEIJING_TZ) <= deadline:
            now = datetime.now(self.BEIJING_TZ)
            goods = self.get_goods()
            item = self.select_candidate(goods, target_time, balance, now)
            if item:
                current_balance = self.get_balance()
                price = int(item["commodityPrice"])
                if price > current_balance:
                    raise ExchangeError(
                        f"Selected item costs {price} Kurol Coins; balance is {current_balance}."
                    )
                if self.dry_run:
                    logger.info(
                        "DRY_RUN selected {} for {} Kurol Coins; no order submitted.",
                        item["commodityName"],
                        price,
                    )
                    return None
                order_code = self.create_order(item, address)
                logger.info(
                    "Order accepted for {}; order number: {}",
                    item.get("commodityName", "Wuthering Waves goods"),
                    order_code,
                )
                return order_code
            time.sleep(self.POLL_INTERVAL_SECONDS)

        raise ExchangeError(
            "No affordable, in-stock Wuthering Waves physical item appeared in the release window."
        )


def main() -> None:
    configure_logger(
        debug=parse_bool(os.getenv("DEBUG", "")),
        secrets=[
            os.getenv("TOKEN", ""),
            os.getenv("SERVER3_SEND_KEY", ""),
            os.getenv("BARK_DEVICE_KEY", ""),
            os.getenv("BARK_SERVER_URL", ""),
        ],
    )

    try:
        settings = Settings.load()
    except SettingsError as exc:
        logger.error(str(exc))
        sys.exit(1)

    notifier = NotificationService(settings)
    dry_run = parse_bool(os.getenv("DRY_RUN", "true"))
    try:
        order_code = KurobbsGoodsExchange(settings.token, dry_run=dry_run).run()
        if order_code:
            notifier.send(f"鸣潮实物兑换下单成功，订单号：{order_code}")
    except ExchangeError as exc:
        logger.error(str(exc))
        notifier.send(f"鸣潮实物自动兑换失败：{exc}")
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected exchange error: {}", exc)
        notifier.send("鸣潮实物自动兑换发生未预期错误，请查看 GitHub Actions 日志。")
        sys.exit(1)


if __name__ == "__main__":
    main()
