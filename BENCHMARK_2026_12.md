# Where a shopping agent can find the catalog

**3 shops advertised MCP in UCP even though the separate MCP index returned 404.** [www.allbirds.com](https://www.allbirds.com/.well-known/ucp), [www.brooklinen.com](https://www.brooklinen.com/.well-known/ucp), [www.glossier.com](https://www.glossier.com/.well-known/ucp). Reading just the index would have missed these transport declarations. We did not invoke the services.

6 named storefronts, 5 UCP responses, 3 matching UCP profiles, 3 matching text guides. The first five product rows per available feed exposed 76 variant records. 0 carried all three of an explicit supported currency, a usable price and an affirmative stock flag in that same feed. A storefront may disclose currency elsewhere.

| Store | Robots | UCP | ACP draft | MCP file | Text | Products | Home | UCP binding | Variants | Price + stock | Signals /100 | Wall s |
|---|---:|---:|---:|---:|---:|---:|---:|:---|---:|---:|---:|---:|
| [www.allbirds.com](https://www.allbirds.com/) | 200 | 200 | 404 | 404 | 200 | 200 | — | mcp | 59 | 59 | 75 | 18.01 |
| [www.gymshark.com](https://www.gymshark.com/) | 200 | 404 | 404 | 404 | 404 | 403 | — | — | — | — | 0 | 18.43 |
| [www.brooklinen.com](https://www.brooklinen.com/) | 200 | 200 | 404 | 404 | 200 | 200 | — | mcp | 11 | 11 | 75 | 16.67 |
| [www.glossier.com](https://www.glossier.com/) | 200 | 200 | 404 | 404 | 200 | 200 | — | mcp | 6 | 6 | 75 | 14.02 |
| [ruggable.com](https://ruggable.com/) | 200 | 404 | 404 | 404 | 404 | 404 | 200 | — | — | — | 0 | 18.11 |
| [bombas.com](https://bombas.com/) | 429 | — | — | — | — | — | — | — | — | — | — | 1.50 |

## What the rows mean

Read on 2026-12-29 UTC. 6 robots responses and 26 other HTTP responses. The [receipts](src/agent_storefront/field.json) preserve paths, timestamps, status, media type, match result, successful response size and SHA-256. They omit product copy, cookies, query logs and response bodies. Web data change. The saved arithmetic is reproducible offline. Rechecking a body needs a new request.

- The [UCP profile](https://ucp.dev/2026-08-25/specification/overview/) lives at `/.well-known/ucp`. A positive read requires a dated UCP object with a recognizable shopping transport and HTTPS endpoint. The profile can itself declare MCP. [Shopify documents that route](https://shopify.dev/docs/agents/catalog/storefront-catalog).
- `/.well-known/acp.json` is a [discovery proposal](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol/blob/main/rfcs/rfc.discovery.md). `/.well-known/mcp.json` is an optional local convention. An HTTP status applies to that exact document. A 404 does not establish that the merchant lacks checkout, MCP or an agent partnership.
- Text checks `/llms.txt` for a text or Markdown response with a title. Products requests `/products.json?limit=5`, falling back to the homepage for JSON-LD Product offers with an ID, unless stopped. Variant counts cover this small sample only. A catalog read is no guarantee of a shippable item.
- Signal weights retained for comparison are UCP 30, ACP draft 25, MCP binding or tool index 20, structured products 15, text guide 5 and any explicit stock plus price 5. The same document can contribute to two signals. This is a lower bound on observed document signals. It cannot rank merchants, estimate conversion, or establish compliance. A dash means unmeasured or inapplicable. No score is shown when all discovery reads were skipped.

## Reproduce

From an installed checkout, `python measure.py` verifies the saved report offline. `agent-storefront scan https://www.allbirds.com --timeout 10 --summary` reads one shop. `python measure.py --live next.json` queries the fixed set once and writes a new summary. It never overwrites this snapshot. A maximum of three different shops are read in parallel. Within a shop, requests are sequential with at least one second in between. Robots restrictions are honored. No redirects, logins, payment attempts, merchant tool calls or retries after a refusal. Use your own authorized catalog for a transaction rehearsal.

## 给商家

先看 UCP 里的工具入口，再看商品条目能否给出币种和明确库存。本次 3 家店的独立文件返回 404，UCP 却已列出 MCP。Gymshark 的商品请求返回 403 后停止。Bombas 的 robots 请求返回 429，后续文档均未请求。Ruggable 首页虽返回 200，解析器未取到符合条件的报价。以上情况都不能据此判断商家有没有订单。

最有用的下一步是拿自家一条在售、一条缺货和一条状态缺失的真实 SKU，检查同一代理能否选对规格、报出完整总额并在库存无依据时保留待确认。样本品牌与本项目无合作关系。
