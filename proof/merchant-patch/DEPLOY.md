# your-store.example.com deployment

Install Agent Storefront 1.0.0 in your WSGI environment. Route only POST `/ucp/catalog/search` to `catalog_service:application` with the full path intact. Use a single worker with a request limit at the proxy. Test the route with `{"query":""}` and JSON content type before publishing the UCP profile. It offers free-text catalog search only. Cached reads expire after 120 seconds. A restricted response, rate limit or challenge stops further reads. Review the store policy before restarting.

The ACP file declares no services. Do not list checkout, cart, order or payment services until implemented. Confirm the REST base with the operator before enabling ACP.

1. Review against the merchant's current configuration. Preserve existing profiles on the origin, especially platform-managed files. Serve the reviewed `.well-known` files at the root over HTTPS as `application/json`.
2. Merge the shopping links into the existing `/llms.txt` or use the included file if there is none.
3. Merge the JSON-LD into the store template once. Replace the domain label with the official trading name. Bind product prices, stock and shipping to the merchant's own live product template.
4. Review the robots fragment with the operator. Keep existing rules for private paths and restricted crawlers.
5. Confirm the deployed documents by running `agent-storefront audit https://your-store.example.com --json`. A published profile does not create an account, purchase, payment provider or sales channel.
