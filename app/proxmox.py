"""Minimal Proxmox API client for LXC lifecycle, deployment and metrics."""
import asyncio

import httpx


class ProxmoxClient:
    def __init__(self, base_url, token_id, token_secret, verify_tls=False, root_password=None):
        self.base_url = base_url.rstrip("/")
        self.token_id = token_id
        self.token_secret = token_secret
        self.verify_tls = verify_tls
        self.root_password = root_password
        self._ticket = None
        self._csrf = None
        self._ticket_expiry = 0.0

    def _headers(self):
        return {"Authorization": f"PVEAPIToken={self.token_id}={self.token_secret}"}

    async def _login(self):
        """Obtain a root@pam ticket; API tokens cannot set host bind mounts or GPU passthrough."""
        import time

        if self._ticket and time.time() < self._ticket_expiry:
            return
        async with httpx.AsyncClient(verify=self.verify_tls, timeout=20) as client:
            r = await client.post(
                f"{self.base_url}/api2/json/access/ticket",
                data={"username": "root@pam", "password": self.root_password},
            )
            if r.status_code != 200:
                raise RuntimeError(f"root@pam ticket login failed ({r.status_code}): {r.text[:300]}")
            data = r.json().get("data") or {}
            self._ticket = data.get("ticket")
            self._csrf = data.get("CSRFPreventionToken")
            if not self._ticket:
                raise RuntimeError("root@pam ticket login returned no ticket")
            self._ticket_expiry = time.time() + 5400

    async def _auth_headers(self, method="GET"):
        # Use the root@pam ticket for mutating requests (needed for bind mounts/GPU) and
        # fall back to it for reads only when no API token is configured.
        has_token = bool(self.token_id and self.token_secret)
        if not self.root_password or (method.upper() in ("GET", "HEAD") and has_token):
            return self._headers()
        await self._login()
        headers = {"Cookie": f"PVEAuthCookie={self._ticket}"}
        if method.upper() not in ("GET", "HEAD"):
            headers["CSRFPreventionToken"] = self._csrf or ""
        return headers

    async def _request(self, method, path, data=None, timeout=20):
        headers = await self._auth_headers(method)
        async with httpx.AsyncClient(verify=self.verify_tls, timeout=timeout) as client:
            r = await client.request(method, f"{self.base_url}/api2/json{path}", headers=headers, data=data)
            r.raise_for_status()
            return r.json().get("data")

    async def _get(self, path, timeout=20):
        return await self._request("GET", path, timeout=timeout)

    async def nodes(self):
        return await self._get("/nodes")

    async def cluster_resources(self):
        return await self._get("/cluster/resources")

    async def next_id(self):
        return await self._get("/cluster/nextid")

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

    async def lxc_config(self, node, vmid):
        return await self._get(f"/nodes/{node}/lxc/{vmid}/config")

    async def lxc_create(self, node, data):
        return await self._request("POST", f"/nodes/{node}/lxc", data=data, timeout=120)

    async def lxc_delete(self, node, vmid, purge=True, force=True):
        """Delete an LXC container (force-stops and purges its config/disks)."""
        query = f"purge={1 if purge else 0}&force={1 if force else 0}"
        return await self._request("DELETE", f"/nodes/{node}/lxc/{vmid}?{query}", timeout=120)

    async def task_status(self, node, upid):
        from urllib.parse import quote

        return await self._get(f"/nodes/{node}/tasks/{quote(str(upid), safe='')}/status")

    async def wait_task(self, node, upid, timeout=900, interval=1.0):
        """Wait for a Proxmox UPID task; returns status dict or raises on failure."""
        if not upid:
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            st = await self.task_status(node, upid)
            if isinstance(st, dict) and st.get("status") == "stopped":
                if st.get("exitstatus") not in (None, "OK"):
                    raise RuntimeError(f"Proxmox task {upid} failed: {st.get('exitstatus')}")
                return st
            await asyncio.sleep(interval)
        raise TimeoutError(f"Proxmox task {upid} timed out after {timeout}s")

    async def upload_vztmpl(self, node, storage, filename, local_path, timeout=900):
        """Upload a template archive into a node's vztmpl storage. Returns task UPID."""
        url = f"{self.base_url}/api2/json/nodes/{node}/storage/{storage}/upload"
        # Proxmox's multipart handler expects text fields first and the file part named "filename".
        headers = await self._auth_headers("POST")
        with open(local_path, "rb") as fh:
            files = {"filename": (filename, fh, "application/octet-stream")}
            data = {"content": "vztmpl"}
            async with httpx.AsyncClient(verify=self.verify_tls, timeout=timeout) as client:
                r = await client.post(url, headers=headers, data=data, files=files)
                r.raise_for_status()
                return r.json().get("data")
