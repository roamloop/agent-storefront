# Third-party notices

## Store names and materials

Agent Storefront is an independent public-endpoint observation project. It is not affiliated with, sponsored by, or endorsed by any listed merchant or platform. All company names, product names and trademarks belong to their respective owners and are used solely for nominative factual identification.

The package and offline HTML Explorer redistribute no third-party logos, copyrighted product photos or copyrighted product descriptions. The category illustrations are generic, locally drawn symbols. The interface uses system fonts. The index contains measurement data, timestamps and response digests. It contains no merchant page bodies or policy excerpts.

HTTP statuses describe a single UTC snapshot of rate-limited, read-only public requests with `User-Agent: AgentStorefront/1.0`. No payment or checkout actions were performed. Merchants may request a re-check, correction or removal from the snapshot at [yorukagari@proton.me](mailto:yorukagari@proton.me).

本项目与所列商家及平台无关联，未获其赞助或背书。名称和商标均归各自权利人所有，仅用于客观指明观测对象。商家可通过上述邮箱申请复核、更正或从本次榜单中移除。

The local handoff also includes two dated, minimized MCP sessions in `proof/`. Store names identify observations. Product and variant IDs, titles, handles, SKUs, queries and checkout URLs are represented by SHA-256 digests. Counts, timings, units, observed prices, stock flags and policy day counts remain for consistency checks. These sessions are separate from the distributed package and Explorer.

## Runtime

Agent Storefront 1.0.1 is distributed under [Apache-2.0](LICENSE). It has **no third-party Python runtime dependencies**. Python 3.11 or later and its standard library are supplied by the operator under the [Python license and included component notices](https://docs.python.org/3/license.html) (PSF-2.0 and the terms documented there). The standalone HTML needs a modern browser. It does not bundle a browser, fonts, external scripts or UI libraries.

## Build and development

The table lists every Python distribution in the CPython 3.14.6 development environment for this review, including transitive packages and installer tooling. Versions and declared license expressions come from installed distribution metadata. Package names link to the corresponding release. `requirements-dev.txt` pins the direct tools. Resolutions may differ on other systems. None of these distributions is included in the Agent Storefront wheel.

| Package | Version | Declared license | Use |
|---|---|---|---|
| [annotated-types](https://pypi.org/project/annotated-types/0.9.0/) | 0.9.0 | MIT | Transitive |
| [anyio](https://pypi.org/project/anyio/4.17.0/) | 4.17.0 | MIT | Transitive |
| [attrs](https://pypi.org/project/attrs/26.2.0/) | 26.2.0 | MIT | Transitive |
| [build](https://pypi.org/project/build/1.6.1/) | 1.6.1 | MIT | Build frontend |
| [cffi](https://pypi.org/project/cffi/2.1.1/) | 2.1.1 | MIT-0 | Transitive |
| [click](https://pypi.org/project/click/8.5.1/) | 8.5.1 | BSD-3-Clause | Transitive |
| [cryptography](https://pypi.org/project/cryptography/51.0.1/) | 51.0.1 | Apache-2.0 OR BSD-3-Clause | Transitive |
| [greenlet](https://pypi.org/project/greenlet/3.5.6/) | 3.5.6 | MIT AND PSF-2.0 | Transitive |
| [h11](https://pypi.org/project/h11/0.16.0/) | 0.16.0 | MIT | Transitive |
| [httpcore2](https://pypi.org/project/httpcore2/2.18.4/) | 2.18.4 | BSD-3-Clause | Transitive |
| [httpx2](https://pypi.org/project/httpx2/2.18.4/) | 2.18.4 | BSD-3-Clause AND MIT | Transitive |
| [idna](https://pypi.org/project/idna/3.22/) | 3.22 | BSD-3-Clause | Transitive |
| [jsonschema](https://pypi.org/project/jsonschema/4.26.0/) | 4.26.0 | MIT | Schema checks |
| [jsonschema-path](https://pypi.org/project/jsonschema-path/0.5.0/) | 0.5.0 | Apache-2.0 | Transitive |
| [jsonschema-specifications](https://pypi.org/project/jsonschema-specifications/2025.9.1/) | 2025.9.1 | MIT | Transitive |
| [lazy-object-proxy](https://pypi.org/project/lazy-object-proxy/1.13.1/) | 1.13.1 | BSD-2-Clause | Transitive |
| [mcp](https://pypi.org/project/mcp/2.4.1/) | 2.4.1 | MIT | MCP client tests |
| [mcp-types](https://pypi.org/project/mcp-types/2.4.1/) | 2.4.1 | MIT | Transitive |
| [openapi-schema-validator](https://pypi.org/project/openapi-schema-validator/0.9.0/) | 0.9.0 | BSD-3-Clause | Transitive |
| [openapi-spec-validator](https://pypi.org/project/openapi-spec-validator/0.9.0/) | 0.9.0 | Apache-2.0 | OpenAPI checks |
| [opentelemetry-api](https://pypi.org/project/opentelemetry-api/1.46.2/) | 1.46.2 | Apache-2.0 | Transitive |
| [packaging](https://pypi.org/project/packaging/26.4/) | 26.4 | Apache-2.0 OR BSD-2-Clause | Transitive |
| [pathable](https://pypi.org/project/pathable/0.6.0/) | 0.6.0 | Apache-2.0 | Transitive |
| [pip](https://pypi.org/project/pip/26.1.2/) | 26.1.2 | MIT | Environment installer |
| [playwright](https://pypi.org/project/playwright/1.66.1/) | 1.66.1 | Apache-2.0 | Browser tests |
| [pycparser](https://pypi.org/project/pycparser/3.13/) | 3.13 | BSD-3-Clause | Transitive |
| [pydantic](https://pypi.org/project/pydantic/2.14.4/) | 2.14.4 | MIT | Transitive |
| [pydantic-settings](https://pypi.org/project/pydantic-settings/2.16.4/) | 2.16.4 | MIT | Transitive |
| [pydantic_core](https://pypi.org/project/pydantic_core/2.50.5/) | 2.50.5 | MIT | Transitive |
| [PyJWT](https://pypi.org/project/PyJWT/2.15.1/) | 2.15.1 | MIT | Transitive |
| [pyproject_hooks](https://pypi.org/project/pyproject_hooks/1.3.3/) | 1.3.3 | MIT | Transitive |
| [python-dotenv](https://pypi.org/project/python-dotenv/1.2.5/) | 1.2.5 | BSD-3-Clause | Transitive |
| [python-multipart](https://pypi.org/project/python-multipart/0.0.37/) | 0.0.37 | Apache-2.0 | Transitive |
| [PyYAML](https://pypi.org/project/PyYAML/6.0.5/) | 6.0.5 | MIT | OpenAPI fixture |
| [referencing](https://pypi.org/project/referencing/0.37.0/) | 0.37.0 | MIT | Schema references |
| [rfc3339-validator](https://pypi.org/project/rfc3339-validator/0.1.4/) | 0.1.4 | MIT | Transitive |
| [rpds-py](https://pypi.org/project/rpds-py/2026.12.2/) | 2026.12.2 | MIT | Transitive |
| [ruff](https://pypi.org/project/ruff/0.17.8/) | 0.17.8 | MIT | Lint and format |
| [setuptools](https://pypi.org/project/setuptools/84.2.1/) | 84.2.1 | MIT | Build backend |
| [six](https://pypi.org/project/six/1.17.0/) | 1.17.0 | MIT | Transitive |
| [sse-starlette](https://pypi.org/project/sse-starlette/5.0.1/) | 5.0.1 | BSD-3-Clause | Transitive |
| [starlette](https://pypi.org/project/starlette/1.11.2/) | 1.11.2 | BSD-3-Clause | Transitive |
| [truststore](https://pypi.org/project/truststore/0.10.5/) | 0.10.5 | MIT | Transitive |
| [typing-inspection](https://pypi.org/project/typing-inspection/0.4.5/) | 0.4.5 | MIT | Transitive |
| [typing_extensions](https://pypi.org/project/typing_extensions/4.16.0/) | 4.16.0 | PSF-2.0 | Transitive |
| [uv](https://pypi.org/project/uv/0.14.0/) | 0.14.0 | MIT OR Apache-2.0 | Local uvx tests |
| [uvicorn](https://pypi.org/project/uvicorn/0.58.0/) | 0.58.0 | BSD-3-Clause | Transitive |

The clean CPython 3.11.15 installation test also used [pip 26.0.1](https://pypi.org/project/pip/26.0.1/) and [setuptools 82.0.0](https://pypi.org/project/setuptools/82.0.0/), both MIT. The build backend minimum is setuptools 77.0.3.

## External tools and interoperability

These tools and reference materials are used separately. Their code and schema files are not redistributed with the wheel or Explorer.

| Tool or reference | Upstream terms and scope |
|---|---|
| [Google Chrome](https://www.google.com/chrome/terms/) | Google Chrome terms and component licenses, locally installed for screenshot tests. |
| [Node.js](https://github.com/nodejs/node/blob/main/LICENSE) and the Playwright driver | MIT for Node.js, Apache-2.0 for Playwright. See the installed driver's `LICENSE` and `package/ThirdPartyNotices.txt` for its component notices. |
| [Universal Commerce Protocol](https://github.com/Universal-Commerce-Protocol/ucp/blob/main/LICENSE) and [Agentic Commerce Protocol](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol/blob/main/LICENSE) | Apache-2.0. Validation uses versioned schemas and pinned hashes. |
| [MCP Registry and mcp-publisher v1.8.50](https://github.com/modelcontextprotocol/registry/blob/v1.8.50/LICENSE) | Apache-2.0 for new code and re-licensed contributions. Legacy contributions can remain MIT. Documentation outside the specification uses CC-BY-4.0 as described upstream. |
| [actions/checkout](https://github.com/actions/checkout/blob/main/LICENSE) and [actions/setup-python](https://github.com/actions/setup-python/blob/main/LICENSE) | MIT. CI workflow references. |
| [gh-action-pypi-publish](https://github.com/pypa/gh-action-pypi-publish/blob/release/v1/LICENSE.md) | BSD-3-Clause. Release workflow reference. |
| [cosign-installer](https://github.com/sigstore/cosign-installer/blob/main/LICENSE) and [Cosign](https://github.com/sigstore/cosign/blob/main/LICENSE) | Apache-2.0. Release verification references. |

This inventory records technical checks for this build. Consult the linked upstream terms for each external tool.
