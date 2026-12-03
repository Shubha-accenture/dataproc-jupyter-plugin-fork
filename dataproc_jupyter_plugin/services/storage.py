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
from urllib.parse import urlparse

from google.api_core.client_options import ClientOptions
from google.api_core.exceptions import GoogleAPICallError
from google.cloud import storage
from google.oauth2 import credentials as oauth2

from dataproc_jupyter_plugin import urls
from dataproc_jupyter_plugin.commons import constants

# Bounded timeout so silently dropped firewall/VPC-SC connections fail fast.
REQUEST_TIMEOUT_SECONDS = 15

# Single-page upper bound matching Cloud Storage JSON API defaults.
MAX_RESULTS = 1000


def error_response(code, message):
    """Returns a (status, body) pair in Google Cloud's standard error shape."""
    return code, {"error": {"code": code, "message": message}}


def _google_api_error_response(exc):
    """Maps a GoogleAPICallError to a valid HTTP status and error body."""
    raw_code = getattr(exc, "code", None)
    status = raw_code if isinstance(raw_code, int) and 400 <= raw_code < 600 else 500
    message = getattr(exc, "message", None) or str(exc)
    return error_response(status, message)


async def _resolve_api_endpoint():
    """Resolves the Cloud Storage API origin, respecting gcloud endpoint overrides."""
    storage_url = await urls.gcp_service_url(
        constants.STORAGE_SERVICE_NAME,
        default_url=constants.STORAGE_SERVICE_DEFAULT_URL,
    )
    parsed = urlparse(storage_url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return None


def _create_client(project_id, access_token, api_endpoint):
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


async def list_buckets(log, project_id, access_token):
    """Lists Cloud Storage bucket names in a project using google-cloud-storage."""
    api_endpoint = await _resolve_api_endpoint()

    def _list():
        client = _create_client(project_id, access_token, api_endpoint)
        try:
            buckets_iter = client.list_buckets(
                project=project_id,
                max_results=MAX_RESULTS,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            return [bucket.name for bucket in buckets_iter]
        finally:
            client.close()

    try:
        buckets = await asyncio.to_thread(_list)
        return 200, {"buckets": buckets}
    except GoogleAPICallError as exc:
        log.error(f"Cloud Storage API error listing buckets for {project_id}: {exc}")
        return _google_api_error_response(exc)
    except Exception:
        log.exception(f"Unexpected error listing Cloud Storage buckets for {project_id}")
        return error_response(
            500,
            "Failed to fetch buckets. See the Jupyter server log for details.",
        )
