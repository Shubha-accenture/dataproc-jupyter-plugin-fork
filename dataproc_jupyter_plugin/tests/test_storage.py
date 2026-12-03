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
from unittest.mock import AsyncMock, Mock

import pytest
import requests
from google.api_core.exceptions import Forbidden, GoogleAPICallError

from dataproc_jupyter_plugin.services import storage
from dataproc_jupyter_plugin.tests import mocks


def _patch_credentials(
    monkeypatch,
    project_id="credentials-project",
    access_token="tok-123",
):
    async def fake_get_cached():
        return {
            "project_id": project_id,
            "region_id": "us-central1",
            "access_token": access_token,
        }

    monkeypatch.setattr(storage.credentials, "get_cached", fake_get_cached)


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
    _patch_credentials(monkeypatch, access_token="tok-123")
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

    status, body = await storage.list_buckets(Mock(), "  my-project  ")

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
        fields=storage.LIST_BUCKETS_FIELDS,
        timeout=storage.REQUEST_TIMEOUT_SECONDS,
        retry=storage.LIST_BUCKETS_RETRY,
    )
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_defaults_to_signed_in_project(monkeypatch):
    _patch_credentials(
        monkeypatch, project_id="signed-in-project", access_token="tok-123"
    )
    client = Mock()
    client.list_buckets.return_value = [SimpleNamespace(name="default-bucket")]
    captured = _patch_storage_client(monkeypatch, client)

    status, body = await storage.list_buckets(Mock(), "")

    assert status == 200
    assert body == {"buckets": ["default-bucket"]}
    assert captured["project_id"] == "signed-in-project"


@pytest.mark.asyncio
async def test_service_list_buckets_requires_sign_in(monkeypatch):
    _patch_credentials(monkeypatch, project_id="", access_token="")
    create_client = Mock()
    monkeypatch.setattr(storage, "_create_client", create_client)

    status, body = await storage.list_buckets(Mock(), "my-project")

    assert status == 401
    assert body == {
        "error": {
            "code": 401,
            "message": storage.UNAUTHENTICATED_ERROR_MESSAGE,
        }
    }
    create_client.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("project_id", ["a/../b", "..", ".", "Bad_Project"])
async def test_service_list_buckets_rejects_invalid_project(
    monkeypatch, project_id
):
    _patch_credentials(monkeypatch, project_id="valid-default", access_token="tok-123")
    create_client = Mock()
    monkeypatch.setattr(storage, "_create_client", create_client)

    status, body = await storage.list_buckets(Mock(), project_id)

    assert status == 400
    assert body["error"]["code"] == 400
    assert project_id in body["error"]["message"]
    create_client.assert_not_called()


@pytest.mark.asyncio
async def test_service_list_buckets_rejects_missing_project(monkeypatch):
    _patch_credentials(monkeypatch, project_id="", access_token="tok-123")
    create_client = Mock()
    monkeypatch.setattr(storage, "_create_client", create_client)

    status, body = await storage.list_buckets(Mock(), None)

    assert status == 400
    assert body["error"]["code"] == 400
    create_client.assert_not_called()


@pytest.mark.asyncio
async def test_service_list_buckets_maps_google_api_error(monkeypatch):
    _patch_credentials(monkeypatch)
    client = Mock()
    client.list_buckets.side_effect = Forbidden("Access denied to project")
    _patch_storage_client(monkeypatch, client)

    status, body = await storage.list_buckets(Mock(), "my-project")

    assert status == 403
    assert body == {"error": {"code": 403, "message": "Access denied to project"}}
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_handles_non_int_error_code(monkeypatch):
    _patch_credentials(monkeypatch)
    err = GoogleAPICallError("Unknown upstream error")
    err.code = None
    client = Mock()
    client.list_buckets.side_effect = err
    _patch_storage_client(monkeypatch, client)

    status, body = await storage.list_buckets(Mock(), "my-project")

    assert status == 500
    assert body["error"]["code"] == 500
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_maps_timeout_to_504(monkeypatch):
    _patch_credentials(monkeypatch)
    client = Mock()
    client.list_buckets.side_effect = requests.exceptions.ReadTimeout("timed out")
    _patch_storage_client(monkeypatch, client)

    status, body = await storage.list_buckets(Mock(), "my-project")

    assert status == 504
    assert body == {
        "error": {"code": 504, "message": storage.TIMEOUT_ERROR_MESSAGE}
    }
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_maps_connection_error_to_502(monkeypatch):
    _patch_credentials(monkeypatch)
    client = Mock()
    client.list_buckets.side_effect = requests.exceptions.ConnectionError(
        "connection refused"
    )
    _patch_storage_client(monkeypatch, client)
    log = Mock()

    status, body = await storage.list_buckets(log, "my-project")

    assert status == 502
    assert body == {
        "error": {"code": 502, "message": storage.CONNECTION_ERROR_MESSAGE}
    }
    log.exception.assert_called_once()
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_unexpected_error(monkeypatch):
    _patch_credentials(monkeypatch)
    client = Mock()
    client.list_buckets.side_effect = RuntimeError("boom")
    _patch_storage_client(monkeypatch, client)
    log = Mock()

    status, body = await storage.list_buckets(log, "my-project")

    assert status == 500
    assert body["error"]["code"] == 500
    assert "boom" not in body["error"]["message"]
    log.exception.assert_called_once()
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_service_list_buckets_handles_credentials_lookup_error(monkeypatch):
    async def broken_credentials():
        raise RuntimeError("gcloud failed")

    monkeypatch.setattr(storage.credentials, "get_cached", broken_credentials)
    log = Mock()

    status, body = await storage.list_buckets(log, "my-project")

    assert status == 500
    assert body == {
        "error": {"code": 500, "message": storage.UNEXPECTED_ERROR_MESSAGE}
    }
    log.exception.assert_called_once()


# --- Handler tests via jp_fetch (registered by setup_storage_handlers) ---


async def test_storage_buckets_handler_delegates_raw_param_to_service(
    jp_fetch, monkeypatch
):
    mock_list_buckets = AsyncMock(return_value=(200, {"buckets": ["delegated"]}))
    monkeypatch.setattr(storage, "list_buckets", mock_list_buckets)

    response = await jp_fetch(
        "dataproc-plugin",
        "storageBuckets",
        params={"project_id": "  raw_Unvalidated_Param  "},
    )

    assert response.code == 200
    assert response.headers["Content-Type"].startswith("application/json")
    assert json.loads(response.body) == {"buckets": ["delegated"]}
    mock_list_buckets.assert_awaited_once()
    _, passed_project_id = mock_list_buckets.call_args.args
    assert passed_project_id == "  raw_Unvalidated_Param  "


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


async def test_storage_buckets_handler_propagates_service_errors(
    jp_fetch, monkeypatch
):
    mocks.patch_mocks(monkeypatch)

    response = await jp_fetch(
        "dataproc-plugin",
        "storageBuckets",
        params={"project_id": "Bad_Project"},
        raise_error=False,
    )

    assert response.code == 400
    assert json.loads(response.body)["error"]["code"] == 400
