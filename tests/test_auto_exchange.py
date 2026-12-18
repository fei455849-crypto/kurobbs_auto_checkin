import unittest
from datetime import datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from auto_exchange import ExchangeError, KurobbsGoodsExchange


BEIJING = ZoneInfo("Asia/Shanghai")
TARGET = datetime(2026, 12, 30, 12, 0, tzinfo=BEIJING)


def product(
    *,
    code="sku-1",
    game_id=3,
    item_type=2,
    status=0,
    sold_out=False,
    stock=1,
    user_limit=1,
    price=100,
    sale_time=TARGET,
):
    return {
        "commodityCode": code,
        "commodityName": "Wuthering Waves goods",
        "gameId": game_id,
        "commodityType": item_type,
        "commodityStatus": status,
        "isSellout": sold_out,
        "totalSurplusStock": stock,
        "currentUserLimitBuy": user_limit,
        "commodityPrice": price,
        "saleTime": int(sale_time.timestamp() * 1000),
    }


class GoodsExchangeTests(unittest.TestCase):
    def test_selects_cheapest_affordable_new_physical_wuwa_item(self):
        goods = [
            product(code="virtual", item_type=1, price=1),
            product(code="sold-out", sold_out=True, price=2),
            product(code="sold-out-string", sold_out="1", price=3),
            product(code="too-expensive", price=101),
            product(code="invalid-price", price=0),
            product(code="older", sale_time=datetime(2026, 12, 29, 12, 0, tzinfo=BEIJING)),
            product(code="sku-expensive", price=80),
            product(code="sku-cheapest", price=50),
        ]

        selected = KurobbsGoodsExchange.select_candidate(
            goods,
            target_time=TARGET,
            balance=100,
            now=TARGET,
        )

        self.assertEqual(selected["commodityCode"], "sku-cheapest")

    def test_selects_nothing_outside_the_release_window(self):
        selected = KurobbsGoodsExchange.select_candidate(
            [product(sale_time=datetime(2026, 12, 30, 12, 6, tzinfo=BEIJING))],
            target_time=TARGET,
            balance=100,
            now=datetime(2026, 12, 30, 12, 1, tzinfo=BEIJING),
        )

        self.assertIsNone(selected)

    def test_order_is_single_unit_and_does_not_attempt_captcha_bypass(self):
        client = KurobbsGoodsExchange("test-token", dry_run=False)
        client._request_json = Mock(return_value={"data": {"orderCode": "order-1"}})
        item = product()
        address = {
            "province": "province",
            "city": "city",
            "district": "district",
            "fullAddress": "address",
            "tel": "123",
            "name": "recipient",
        }

        order_code = client.create_order(item, address)

        self.assertEqual(order_code, "order-1")
        payload = client._request_json.call_args.kwargs["data"]
        self.assertEqual(payload["commodityNum"], 1)
        self.assertNotIn("geeTestData", payload)

    def test_live_exchange_is_restricted_to_the_30th(self):
        client = KurobbsGoodsExchange("test-token", dry_run=False)
        client.get_balance = Mock()

        with self.assertRaisesRegex(ExchangeError, "only allowed on the 30th"):
            client.run(now=datetime(2026, 12, 29, 12, 0, tzinfo=BEIJING))

        client.get_balance.assert_not_called()

    def test_dry_run_never_submits_an_order(self):
        client = KurobbsGoodsExchange("test-token", dry_run=True)
        client.get_balance = Mock(return_value=100)
        client.get_default_address = Mock(return_value={})
        client.create_order = Mock()

        result = client.run(now=datetime(2026, 12, 29, 12, 0, tzinfo=BEIJING))

        self.assertIsNone(result)
        client.create_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
