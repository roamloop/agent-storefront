"""ACP quote preview and the teaching till must stay separate."""

import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from agent_storefront.acp import PREFIX
from agent_storefront.server import create_server

ITEMS = [{"id": "so101-12v-us"}]
CART = {"line_items": ITEMS, "currency": "usd", "capabilities": {}}
CHANGE = {"line_items": [{"id": "cam-110-usb"}]}


class TestPreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.opener = build_opener(ProxyHandler({}))
        cls.origin = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(timeout=2)
        cls.server.server_close()

    def send(self, path, body=None, status=200, key=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        data = json.dumps(body).encode() if body is not None else None
        req = Request(self.origin + path, data, headers)
        try:
            response = self.opener.open(req, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            parsed = json.load(response)
            self.assertEqual(response.status, status, parsed)
            return parsed

    def test_same_request_id_returns_original_estimate(self):
        def submit(data, status=201):
            return self.send(PREFIX, data, status, "example-request")

        first = submit(CART)
        self.assertEqual(first, submit(CART))
        self.assertEqual(first["totals"][-1]["amount"], 27854)
        self.assertEqual(first["status"], "not_ready_for_payment")
        submit({**CART, **CHANGE}, 400)

    def test_replace_and_cancel(self):
        first = self.send(PREFIX, CART, 201)
        ref = PREFIX + "/" + first["id"]
        updated = self.send(ref, CHANGE)
        self.assertEqual(updated, self.send(ref))
        self.assertEqual(updated["totals"][-1]["amount"], 10534)
        self.assertEqual(self.send(ref + "/cancel", {})["status"], "canceled")
        self.send(ref, CHANGE, 400)
        self.assertEqual(self.send(ref)["status"], "canceled")

    def test_preview_cannot_be_completed_or_imported_into_till(self):
        first = self.send(PREFIX, CART, 201)
        self.send(PREFIX + "/" + first["id"] + "/complete", {}, 404)
        ref = "/acp/checkout_sessions/" + first["id"]
        self.send(ref, None, 404)
        self.send(ref + "/test-grants", {"amount_cents": 27854, "currency": "USD"}, 400)

    def test_unconfirmed_currency_or_extra_inputs_do_not_enter_preview(self):
        for change in (
            {"currency": "eur"},
            {"line_items": [{"id": "so101-12v-us", "quantity": 5}]},
            {"line_items": ITEMS * 2},
            {"buyer": {"payment_method": {"number": "42" * 8}}},
            {"capabilities": {"payment": {"handlers": []}}},
        ):
            with self.subTest(override=list(change)):
                rejected = self.send(PREFIX, {**CART, **change}, 400)
                self.assertNotIn("42" * 8, str(rejected))
