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

import re

import tornado
from jupyter_server.base.handlers import APIHandler
from jupyter_server.utils import url_path_join

from dataproc_jupyter_plugin import credentials
from dataproc_jupyter_plugin.commons import constants
from dataproc_jupyter_plugin.services import storage


def _is_valid_project_id(project_id):
    return bool(
        project_id
        and re.fullmatch(constants.PROJECT_REGEXP, project_id)
        and project_id not in (".", "..")
    )


class StorageBucketsHandler(APIHandler):
    """Lists Cloud Storage buckets via the google-cloud-storage SDK."""

    @tornado.web.authenticated
    async def get(self):
        status, body = await self._list_buckets(
            self.get_argument("project_id", "").strip()
        )
        self.set_status(status)
        self.finish(body)

    async def _list_buckets(self, project_id):
        try:
            cached = await credentials.get_cached()
            access_token = cached.get("access_token")
            if not access_token:
                return storage.error_response(
                    401,
                    "Not signed in to Google Cloud. Sign in with gcloud auth login and try again.",
                )
            target_project = project_id or (cached.get("project_id") or "").strip()
            if not _is_valid_project_id(target_project):
                return storage.error_response(
                    400, f"Unsupported project ID: {target_project}"
                )
            return await storage.list_buckets(
                self.log, target_project, access_token
            )
        except Exception:
            self.log.exception("Error listing Cloud Storage buckets")
            return storage.error_response(
                500,
                "Failed to fetch buckets. See the Jupyter server log for details.",
            )


def setup_storage_handlers(web_app):
    """Registers Cloud Storage API routes on the Jupyter Server web application."""
    host_pattern = ".*$"
    base_url = web_app.settings["base_url"]
    application_url = "dataproc-plugin"

    def full_path(name):
        return url_path_join(base_url, application_url, name)

    handlers_map = {
        "storageBuckets": StorageBucketsHandler,
    }
    handlers = [(full_path(name), handler) for name, handler in handlers_map.items()]
    web_app.add_handlers(host_pattern, handlers)
