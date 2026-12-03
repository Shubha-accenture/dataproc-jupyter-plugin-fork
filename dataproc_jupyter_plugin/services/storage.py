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

import asyncio
import logging
import re
from typing import Any
from urllib.parse import urlparse

import requests
from google.api_core.client_options import ClientOptions
from google.api_core.exceptions import GoogleAPICallError
from google.cloud import storage
from google.cloud.storage.retry import DEFAULT_RETRY
from google.oauth2 import credentials as oauth2

from dataproc_jupyter_plugin import credentials, urls
from dataproc_jupyter_plugin.commons import constants

# Bounded timeout & retry deadline so silently dropped firewall/VPC-SC connections fail fast.
REQUEST_TIMEOUT_SECONDS = 15
LIST_BUCKETS_RETRY = DEFAULT_RETRY.with_deadline(REQUEST_TIMEOUT_SECONDS)

# Single-page upper bound matching Cloud Storage JSON API defaults.
MAX_RESULTS = 1000

# Only fetch bucket names and pagination token to avoid downloading full bucket metadata.
LIST_BUCKETS_FIELDS = "items/name,nextPageToken"

UNAUTHENTICATED_ERROR_MESSAGE = (
    "Not signed in to Google Cloud. Sign in with gcloud auth login and try again."
)
TIMEOUT_ERROR_MESSAGE = (
    "Cloud Storage didn't respond in time. Check your network connection and try again."
)
CONNECTION_ERROR_MESSAGE = (
    "Couldn't connect to Cloud Storage. See the Jupyter server log for details."
)
UNEXPECTED_ERROR_MESSAGE = (
    "Failed to fetch buckets. See the Jupyter server log for details."
)


def error_response(code: int, message: str) -> tuple[int, dict[str, Any]]:
    """Returns a (status, body) pair in Google Cloud's standard error shape."""
    return code, {"error": {"code": code, "message": message}}


def _is_valid_project_id(project_id: str) -> bool:
    """Validates a GCP project ID and rejects path traversal segments."""
    return bool(
        project_id
        and re.fullmatch(constants.PROJECT_REGEXP, project_id)
        and project_id not in (".", "..")
    )


def _resolve_project_id(
    project_id: str | None, cached_credentials: dict[str, Any]
) -> str:
    """Normalizes the requested project ID or falls back to the signed-in project."""
    requested = (project_id or "").strip()
    if requested:
        return requested
    return (cached_credentials.get("project_id") or "").strip()


def _google_api_error_response(exc: GoogleAPICallError) -> tuple[int, dict[str, Any]]:
    """Maps a GoogleAPICallError to a valid HTTP status and error body."""
    raw_code = getattr(exc, "code", None)
    status = raw_code if isinstance(raw_code, int) and 400 <= raw_code < 600 else 500
    message = (
        getattr(exc, "message", None)
        or str(exc)
        or "Cloud Storage API request failed."
    )
    return error_response(status, message)


async def _resolve_api_endpoint() -> str | None:
    """Resolves the Cloud Storage API origin, respecting gcloud endpoint overrides."""
    storage_url = await urls.gcp_service_url(
        constants.STORAGE_SERVICE_NAME,
        default_url=constants.STORAGE_SERVICE_DEFAULT_URL,
    )
    parsed = urlparse(storage_url or "")
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return None


def _create_client(
    project_id: str, access_token: str, api_endpoint: str | None
) -> storage.Client:
    """Creates a Cloud Storage SDK client authenticated with the user's OAuth token."""
    creds = oauth2.Credentials(token=access_token)
    client_options = (
        ClientOptions(api_endpoint=api_endpoint) if api_endpoint else None
    )
    return storage.Client(
        project=project_id,
        credentials=creds,
        client_options=client_options,
    )


def _list_buckets_sync(
    project_id: str, access_token: str, api_endpoint: str | None
) -> list[str]:
    """Executes the synchronous Cloud Storage list_buckets call and closes the client."""
    client = _create_client(project_id, access_token, api_endpoint)
    try:
        buckets_iter = client.list_buckets(
            project=project_id,
            max_results=MAX_RESULTS,
            fields=LIST_BUCKETS_FIELDS,
            timeout=REQUEST_TIMEOUT_SECONDS,
            retry=LIST_BUCKETS_RETRY,
        )
        return [bucket.name for bucket in buckets_iter]
    finally:
        client.close()


async def list_buckets(
    log: logging.Logger,
    project_id: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Lists Cloud Storage bucket names in a project using google-cloud-storage.

    Resolves GCP credentials, validates the target project ID (falling back to
    the active gcloud project when omitted), and queries Cloud Storage off the
    event loop.
    """
    target_project = ""
    try:
        cached = await credentials.get_cached() or {}
        access_token = (cached.get("access_token") or "").strip()
        if not access_token:
            return error_response(401, UNAUTHENTICATED_ERROR_MESSAGE)

        target_project = _resolve_project_id(project_id, cached)
        if not _is_valid_project_id(target_project):
            return error_response(
                400, f"Unsupported project ID: {target_project}"
            )

        api_endpoint = await _resolve_api_endpoint()
        buckets = await asyncio.to_thread(
            _list_buckets_sync, target_project, access_token, api_endpoint
        )
        return 200, {"buckets": buckets}
    except GoogleAPICallError as exc:
        log.error(
            "Cloud Storage API error listing buckets for %s: %s",
            target_project,
            exc,
        )
        return _google_api_error_response(exc)
    except requests.exceptions.Timeout:
        log.error(
            "Timed out listing Cloud Storage buckets for %s",
            target_project,
        )
        return error_response(504, TIMEOUT_ERROR_MESSAGE)
    except requests.exceptions.ConnectionError:
        log.exception(
            "Failed to connect to Cloud Storage for %s",
            target_project,
        )
        return error_response(502, CONNECTION_ERROR_MESSAGE)
    except Exception:
        log.exception(
            "Unexpected error listing Cloud Storage buckets for %r",
            target_project or project_id or "<unknown>",
        )
        return error_response(500, UNEXPECTED_ERROR_MESSAGE)
