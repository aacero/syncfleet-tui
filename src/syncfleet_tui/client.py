from __future__ import annotations

from typing import Any

import httpx


class SyncthingClientError(RuntimeError):
    """Raised when a Syncthing REST API request fails."""


class SyncthingClient:
    """Async REST API client for a single Syncthing node."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        verify_tls: bool = True,
        timeout: float = 8.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.verify_tls = verify_tls
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"X-API-Key": self.api_key}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        async with httpx.AsyncClient(verify=self.verify_tls, timeout=self.timeout) as client:
            resp = await client.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=json_body,
            )
            if resp.status_code >= 400:
                raise SyncthingClientError(
                    f"{method} {url} -> HTTP {resp.status_code}: {resp.text[:200]}"
                )
            if not resp.content:
                return None
            return resp.json()

    async def get_system_status(self) -> dict[str, Any]:
        return await self._request("GET", "/rest/system/status")

    async def get_config(self) -> dict[str, Any]:
        return await self._request("GET", "/rest/config")

    async def get_connections(self) -> dict[str, Any]:
        return await self._request("GET", "/rest/system/connections")

    async def get_folder_status(self, folder_id: str) -> dict[str, Any]:
        return await self._request("GET", "/rest/db/status", params={"folder": folder_id})

    async def get_default_folder(self) -> dict[str, Any]:
        return await self._request("GET", "/rest/config/defaults/folder")

    async def put_folder(self, folder_cfg: dict[str, Any]) -> Any:
        fid = folder_cfg["id"]
        return await self._request("PUT", f"/rest/config/folders/{fid}", json_body=folder_cfg)

    async def patch_folder(self, folder_id: str, patch_body: dict[str, Any]) -> Any:
        return await self._request("PATCH", f"/rest/config/folders/{folder_id}", json_body=patch_body)

    async def delete_folder(self, folder_id: str) -> Any:
        return await self._request("DELETE", f"/rest/config/folders/{folder_id}")

    async def put_device(self, device_cfg: dict[str, Any]) -> Any:
        did = device_cfg["deviceID"]
        return await self._request("PUT", f"/rest/config/devices/{did}", json_body=device_cfg)

    async def get_default_device(self) -> dict[str, Any]:
        return await self._request("GET", "/rest/config/defaults/device")

    async def put_config(self, cfg: dict[str, Any]) -> Any:
        return await self._request("PUT", "/rest/config", json_body=cfg)

    async def get_pending_devices(self) -> dict[str, Any]:
        return await self._request("GET", "/rest/cluster/pending/devices")

    async def dismiss_pending_device(self, device_id: str) -> Any:
        return await self._request("DELETE", "/rest/cluster/pending/devices", params={"device": device_id})

    async def get_pending_folders(self, device_id: str | None = None) -> dict[str, Any]:
        params = {"device": device_id} if device_id else None
        return await self._request("GET", "/rest/cluster/pending/folders", params=params)

    async def dismiss_pending_folder(self, folder_id: str, device_id: str | None = None) -> Any:
        params: dict[str, Any] = {"folder": folder_id}
        if device_id:
            params["device"] = device_id
        return await self._request("DELETE", "/rest/cluster/pending/folders", params=params)

    async def rescan_folder(self, folder_id: str) -> Any:
        return await self._request("POST", "/rest/db/scan", params={"folder": folder_id})

    async def get_ignores(self, folder_id: str) -> list[str]:
        resp = await self._request("GET", "/rest/db/ignores", params={"folder": folder_id})
        if not isinstance(resp, dict):
            return []
        raw = resp.get("ignore") or []
        return [str(line) for line in raw]

    async def set_ignores(self, folder_id: str, lines: list[str]) -> Any:
        return await self._request(
            "POST",
            "/rest/db/ignores",
            params={"folder": folder_id},
            json_body={"ignore": lines},
        )
