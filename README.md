# Agent Storefront

<!-- mcp-name: io.github.roamloop/agent-storefront -->

[**Try Agent Storefront in your browser →**](https://roamloop.github.io/storefront/) · [**中文交互试算台 →**](https://roamloop.github.io/storefront/#zh) · [Six-shop field study](BENCHMARK_2026_12.md)

Can a shopping agent quote the right variant, including delivery and tax? Give it a product table, change one option, and compare the receipt with what your shop would charge.

The included shop is fictional. **Two EU power supplies at USD 254 each**, 10% off, express delivery and 8.25% test tax come to **USD 518.92**. The six shops on the second tab are a separate [read-only field study](BENCHMARK_2026_12.md).

## Open the studio

Install from this checkout with Python 3.11 or later. The shop has no third-party runtime dependencies.

```sh
python -m pip install .
agent-storefront export-ui --out Studio.html
```

Open `Studio.html` in a browser, even offline. Select the arm, EU plug, quantity 2, Express and 10% off. **Get test receipt** opens the calculation. Download the JSON from the receipt. Switch to **Six shops** for the source of each public status. **Export** writes the catalog and four interface documents as a ZIP. The file includes the loaded product data. Share only catalogs you are allowed to share.

For the local service run `agent-storefront serve` and open [the studio](http://127.0.0.1:7430). The original catalog runs against a local checkout simulator. Opening or editing a catalog in the tab switches its calculations to the browser. Download the revised `catalog.json` and start `agent-storefront serve --source catalog.json` to give the same data to an agent. Nothing is sent to the six shops.

## Try your own SKUs

Use **Open catalog** for a CSV, a catalog JSON or a full scan result. A CSV uses one row per variant. Try these three in order.

```csv
title,variant,sku,price,currency,in_stock,requires_shipping
Rail,Short,rail-s,10.00,EUR,true,true
Rail,Long,rail-l,15.00,EUR,false,true
Rail,Extended,rail-x,19.00,,,true
```

Only the short rail can be quoted from this file. The long rail is out of stock. Confirm the missing currency and availability on the extended rail from a trusted price list. Those changes apply to that SKU alone. For a browser import use up to 5,000 variants and 4 MB. Quote supported currencies with two decimal places. Use either `price` in major units or integer `price_cents`. Shipping is 9 or 24 in that currency on physical items. The test tax applies to discounted merchandise. Discounts and tax each round half up. Override these examples before comparing to a real store.

```sh
agent-storefront compile catalog.json --out shop-files
agent-storefront mcp --source catalog.json
```

The second command listens on stdio. A client can instead use the service's `http://127.0.0.1:7430/mcp` endpoint. Use one session throughout a transaction. No card data, external payment tokens, customer details or live credentials are needed or accepted as payment.

## Read a public catalog

Replace the example domain with a shop you have permission to read. Use the local CSV if access is limited.

```sh
agent-storefront scan https://shop.example.com --timeout 10 > shop.json
```

The CLI honors robots rules, stops at refusal and does not follow redirects. It reads a small public sample. A status applies only to the URL checked. `--summary` omits the products. On 29 December 2026 three shops returned 404 for `/.well-known/mcp.json` while declaring an MCP transport in UCP. [See all six with timestamps and response hashes.](BENCHMARK_2026_12.md)

## What runs here

| Interface | Exercise it | Boundary |
|---|---|---|
| [UCP](https://ucp.dev/2026-08-25/specification/overview/) | `GET /.well-known/ucp` and `POST /ucp/catalog/search` with `{"query":"USB-C"}` | Local REST profile, free-text search and priced variants. No payment handler. |
| [ACP](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol/tree/main/spec/2026-04-17) | `POST /acp/2026-04-17/checkout_sessions` with `{"line_items":[{"id":"so101-12v-us"}],"currency":"usd","capabilities":{}}` | A limited checkout message preview with one unit per distinct ID, standard delivery, read, replace and cancel. It stays ineligible for payment. |
| Local checkout | `GET /acp/openapi.json` for the versioned preview and separate unversioned `/acp/checkout_sessions` teaching routes | Test grants start with `spt_test_`. Only the issuing runtime can redeem them, once, for the same session, revision, amount and currency before expiry. They have no value outside the simulator. |
| [MCP](https://modelcontextprotocol.io/specification/2025-11-25) | Use `tools/list` and `tools/call` for search, profile, create, read, edit, test approval, simulated purchase and cancel | Eight local tools. `/.well-known/mcp.json` is a convenience index. An agent can obtain its own simulated approval here. Never use this flow as a payment authorization system. |

The app does not register a merchant, expose a public server, reserve stock, charge a card or contact a carrier. A real payment integration needs the merchant's own checkout, buyer consent and a provider such as [Stripe](https://docs.stripe.com/agentic-commerce/concepts/shared-payment-tokens). Published protocol documents alone cannot guarantee listings or sales.

## Reproduce

```sh
python -IB -m unittest discover -s tests -v
python measure.py
```

Both checks work offline after installation. For the optional interoperability checks install test dependencies in a separate environment. Supply Chrome locally. Only the official specifications need downloading.

```sh
python -m pip install "mcp==2.2.0" playwright jsonschema pyyaml openapi-spec-validator
python -IB tests/mcp_roundtrip.py
python -IB tests/chrome_local.py
python -IB tests/merchant_handoff.py
python -IB tests/chrome_review.py Studio.html screenshots
python -IB tests/official_schema.py --cache .cache/ucp
curl -fL https://raw.githubusercontent.com/agentic-commerce-protocol/agentic-commerce-protocol/main/spec/2026-04-17/openapi/openapi.agentic_checkout.yaml -o acpcheckout.yaml
python -IB tests/official_acp.py acpcheckout.yaml
```

Compare [UCP schemas and checks](tests/ucp-2026-08-25.json) and [ACP exchanges](tests/acp-2026-04-17.json). Subsequent UCP runs accept `--offline`. The ACP check stops if the upstream file differs. Payload validation covers the listed messages only.

## Glama MCP Listing

[![Agent Storefront MCP server](https://glama.ai/mcp/servers/roamloop/agent-storefront/badges/score.svg)](https://glama.ai/mcp/servers/roamloop/agent-storefront)

Browse tool definitions, view maintenance metadata, or test the server using [MCP Inspector](https://glama.ai/mcp/inspector) via the [Glama listing](https://glama.ai/mcp/servers/roamloop/agent-storefront). Also available via PyPI (`uvx agent-storefront mcp`) and the Official MCP Registry (`io.github.roamloop/agent-storefront`).

## 中文上手

在源码目录运行上方安装和导出命令，双击 `Studio.html`，点「中文」。选机械臂、欧英规、两件、加急配送和九折，模拟收据的总额应为 **518.92 美元**。用「打开商品表」载入自有商品，先试在售、缺货和币种待确认三种情况。修改只留在当前标签页。下载商品表后，可用 `agent-storefront serve --source catalog.json` 把同一批商品交给本机助手。

「六站实测」只读公开文档。三个商家把工具入口写进了 UCP，单查独立文件会漏掉它们。「接入文件」会包含当前商品，请先确认分享范围。所有收据都是模拟结果，未接通真实支付或店铺后台。

[Apache License 2.0](LICENSE)

