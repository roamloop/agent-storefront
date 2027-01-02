# Agent Storefront

<!-- mcp-name: io.github.roamloop/agent-storefront -->

Choose the exact SKU in your catalog, compare variants and generate an itemized test receipt on your device. Python 3.11 or newer is required. The package has no runtime dependencies outside the Python standard library.

## Try the offline demo

```sh
agent-storefront export-ui --source demo --out demo.html
```

Open `demo.html` in your browser. Choose the EU/UK plug, quantity 2, Express and 10% off. Select **Get test receipt** for a USD 518.92 total. There is no payment or shipment.

For the bilingual Explorer, run `agent-storefront export-ui --out studio-v1.html`. Open the result and select **Use my CSV**. HTML and ZIP exports contain your catalog data. Review them before sharing. The browser accepts 4 MB and 5,000 variants. The CLI accepts 8 MB. Supply one currency per product.

Search with the whole SKU or variant ID, optionally after the complete product title. You can also enter whole option values, such as `Blue Large` for two separate fields. Keep searches within 180 Unicode code points. Copy non-ASCII characters exactly in IDs, titles and options. Choose a row for suggestions, ties and sold-out options.

Use strings for IDs, handles, SKUs, option values and variant names to preserve their spelling. JSON numbers in these fields must be safe integers. Numeric `81.0` becomes `"81"` and the string `"81.0"` stays distinct. Keep byte order marks at the start of the file.

Stock and shipping flags accept booleans, text such as `yes` and `no`, and JSON numbers exactly equal to zero or one. Unknown stock blocks a receipt. Unknown shipping retains the delivery fee.

## Connect an MCP client

- **8 local tools** · `agent-storefront mcp --source demo` or `agent-storefront mcp --source catalog.csv`. Ask `store_search_catalog` for EU/UK in the demo and quote two with Express and AGENT10.
- **6 mounted tools** · `agent-storefront mount https://your-store.example.com`. Replace the example with a public HTTPS store you operate or have permission to connect. `store_search` looks for products and variants. `store_ask_policy` asks about store policies. Search terms and questions may reach the merchant. Checkout links are built locally for a buyer to review.

Both use MCP stdio with `initialize` through `2025-11-25`. The `2026-07-28` discovery lifecycle is unsupported.

[Source and documentation](https://github.com/roamloop/agent-storefront) · [Package releases](https://pypi.org/project/agent-storefront/)

在浏览器中打开导出的文件，选择「试算示例订单」或导入商品表。本地工具仅供试算，不会扣款。连接店铺时请使用自营或获授权的网址。导出的 HTML 和 ZIP 包含商品数据，分享前请先检查。
