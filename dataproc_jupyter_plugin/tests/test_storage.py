# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from google.api_core.exceptions import Forbidden, GoogleAPICallError

from dataproc_jupyter_plugin.services import storage
from dataproc_jupyter_plugin.tests import mocks


def _patch_storage_client(
    monkeypatch,
    client_mock,
    storage_url="https://storage.googleapis.com/storage/v1/",
):
    captured = {}

    def fake_create_client(project_id, access_token, api_endpoint):
        captured["project_id"] = project_id
        captured["access_token"] = access_token
        captured["api_endpoint"] = api_endpoint
        return client_mock

    async def fake_gcp_service_url(service_name, default_url=None):
        return storage_url

    monkeypatch.setattr(storage, "_create_client", fake_create_client)
    monkeypatch.setattr(storage.urls, "gcp_service_url", fake_gcp_service_url)
    return captured


# --- Service unit tests ---


@pytest.mark.asyncio
async def test_service_list_buckets_success_and_endpoint_override(monkeypatch):
    client = Mock()
    client.list_buckets.return_value = [
        SimpleNamespace(name="bucket-a"),
        SimpleNamespace(name="bucket-b"),
    ]
    captured = _patch_storage_client(
        monkeypatch,
        client,
        storage_url="https://custom-storage.example.com/storage/v1/",
    )

    status, body = await storage.list_buckets(Mock(), "my-project", "tok-123")

    assert status == 200
    assert body == {"buckets": ["bucket-a", "bucket-b"]}
    assert captured == {
        "project_id": "my-project",
        "access_token": "tok-123",
        "api_endpoint": "https://custom-storage.example.com",
    }
    client.list_buckets.assert_called_once_with(
        project="my-project",
        max_results=storage.MAX_RESULTS,
        timeout=storage.REQUEST_TIMEOUT_SECONDS,
    )
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_maps_google_api_error(monkeypatch):
    client = Mock()
    client.list_buckets.side_effect = Forbidden("Access denied to project")
    _patch_storage_client(monkeypatch, client)

    status, body = await storage.list_buckets(Mock(), "my-project", "tok-123")

    assert status == 403
    assert body == {"error": {"code": 403, "message": "Access denied to project"}}
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_handles_non_int_error_code(monkeypatch):
    err = GoogleAPICallError("Unknown upstream error")
    err.code = None
    client = Mock()
    client.list_buckets.side_effect = err
    _patch_storage_client(monkeypatch, client)

    status, body = await storage.list_buckets(Mock(), "my-project", "tok-123")

    assert status == 500
    assert body["error"]["code"] == 500
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_unexpected_error(monkeypatch):
    client = Mock()
    client.list_buckets.side_effect = RuntimeError("boom")
    _patch_storage_client(monkeypatch, client)
    log = Mock()

    status, body = await storage.list_buckets(log, "my-project", "tok-123")

    assert status == 500
    assert body["error"]["code"] == 500
    assert "boom" not in body["error"]["message"]
    log.exception.assert_called_once()
    client.close.assert_called_once()


# --- Handler integration tests via jp_fetch (registered by setup_storage_handlers) ---


async def test_storage_buckets_handler_get_success(jp_fetch, monkeypatch):
    mocks.patch_mocks(monkeypatch)
    client = Mock()
    client.list_buckets.return_value = [
        SimpleNamespace(name="dataproc-staging"),
        SimpleNamespace(name="analytics-bucket"),
    ]
    _patch_storage_client(monkeypatch, client)

    response = await jp_fetch(
        "dataproc-plugin",
        "storageBuckets",
        params={"project_id": "google.com:my-project"},
    )

    assert response.code == 200
    assert response.headers["Content-Type"].startswith("application/json")
    assert json.loads(response.body) == {
        "buckets": ["dataproc-staging", "analytics-bucket"]
    }


async def test_storage_buckets_handler_defaults_to_signed_in_project(
    jp_fetch, monkeypatch
):
    mocks.patch_mocks(monkeypatch)
    client = Mock()
    client.list_buckets.return_value = [SimpleNamespace(name="default-bucket")]
    captured = _patch_storage_client(monkeypatch, client)

    response = await jp_fetch("dataproc-plugin", "storageBuckets")

    assert response.code == 200
    assert json.loads(response.body) == {"buckets": ["default-bucket"]}
    assert captured["project_id"] == "credentials-project"


async def test_storage_buckets_handler_requires_sign_in(jp_fetch, monkeypatch):
    async def signed_out():
        return {"project_id": "", "region_id": "", "access_token": ""}

    monkeypatch.setattr("dataproc_jupyter_plugin.credentials.get_cached", signed_out)

    response = await jp_fetch(
        "dataproc-plugin",
        "storageBuckets",
        params={"project_id": "my-project"},
        raise_error=False,
    )

    assert response.code == 401
    assert json.loads(response.body)["error"]["code"] == 401


@pytest.mark.parametrize("project_id", ["a/../b", "..", "Bad_Project"])
async def test_storage_buckets_handler_rejects_invalid_project(
    jp_fetch, monkeypatch, project_id
):
    mocks.patch_mocks(monkeypatch)

    response = await jp_fetch(
        "dataproc-plugin",
        "storageBuckets",
        params={"project_id": project_id},
        raise_error=False,
    )

    assert response.code == 400
    assert json.loads(response.body)["error"]["code"] == 400
