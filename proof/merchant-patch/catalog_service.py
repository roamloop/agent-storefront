"""Expose only POST /ucp/catalog/search through your HTTPS reverse proxy."""

from agent_storefront.bridge import CatalogApplication

application = CatalogApplication('https://your-store.example.com/')
