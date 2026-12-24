"""Minimal Proxmox API client for LXC lifecycle + metrics."""
import httpx


class ProxmoxClient:
    def __init__(self, base_url, token_id, token_secret, verify_tls=False):
        self.base_url = base_url.rstrip("/")
        self.token_id = token_id
        self.token_secret = token_secret
        self.verify_tls = verify_tls

    def _headers(self):
        return {"Authorization": f"PVEAPIToken={self.token_id}={self.token_secret}"}

    async def _request(self, method, path, data=None):
        async with httpx.AsyncClient(verify=self.verify_tls, timeout=20) as client:
            r = await client.request(method, f"{self.base_url}/api2/json{path}", headers=self._headers(), data=data)
            r.raise_for_status()
            return r.json().get("data")

    async def _get(self, path):
        return await self._request("GET", path)

    async def nodes(self):
        return await self._get("/nodes")

    async def cluster_resources(self):
        return await self._get("/cluster/resources")

    async def lxc_status(self, node, vmid):
        return await self._get(f"/nodes/{node}/lxc/{vmid}/status/current")

    async def lxc_start(self, node, vmid):
        return await self._request("POST", f"/nodes/{node}/lxc/{vmid}/status/start")

    async def lxc_stop(self, node, vmid):
        return await self._request("POST", f"/nodes/{node}/lxc/{vmid}/status/stop")

    async def lxc_shutdown(self, node, vmid, timeout=60):
        return await self._request("POST", f"/nodes/{node}/lxc/{vmid}/status/shutdown", data={"timeout": timeout})

    async def lxc_resize(self, node, vmid, disk="rootfs", size="+0.5G"):
        return await self._request("PUT", f"/nodes/{node}/lxc/{vmid}/resize", data={"disk": disk, "size": size})

    async def lxc_update_config(self, node, vmid, data):
        return await self._request("PUT", f"/nodes/{node}/lxc/{vmid}/config", data=data)
