"""Minimal Proxmox API client (read-only metrics for now)."""
import httpx


class ProxmoxClient:
    def __init__(self, base_url, token_id, token_secret, verify_tls=False):
        self.base_url = base_url.rstrip("/")
        self.token_id = token_id
        self.token_secret = token_secret
        self.verify_tls = verify_tls

    def _headers(self):
        return {"Authorization": f"PVEAPIToken={self.token_id}={self.token_secret}"}

    async def _get(self, path):
        async with httpx.AsyncClient(verify=self.verify_tls, timeout=8) as client:
            r = await client.get(f"{self.base_url}/api2/json{path}", headers=self._headers())
            r.raise_for_status()
            return r.json()["data"]

    async def nodes(self):
        return await self._get("/nodes")

    async def cluster_resources(self):
        return await self._get("/cluster/resources")
