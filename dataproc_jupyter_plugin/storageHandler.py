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

import tornado
import tornado.web
from jupyter_server.base.handlers import APIHandler
from jupyter_server.utils import url_path_join

from dataproc_jupyter_plugin.services import storage

APPLICATION_URL = "dataproc-plugin"


class StorageBucketsHandler(APIHandler):
    """HTTP handler for Cloud Storage bucket endpoints."""

    @tornado.web.authenticated
    async def get(self) -> None:
        """Handles GET /dataproc-plugin/storageBuckets."""
        project_id = self.get_argument("project_id", "", strip=False)
        status, body = await storage.list_buckets(self.log, project_id)
        self.set_status(status)
        self.finish(body)


def setup_storage_handlers(web_app: tornado.web.Application) -> None:
    """Registers Cloud Storage API routes on the Jupyter Server web application."""
    host_pattern = ".*$"
    base_url = web_app.settings["base_url"]

    def full_path(name: str) -> str:
        return url_path_join(base_url, APPLICATION_URL, name)

    handlers_map = {
        "storageBuckets": StorageBucketsHandler,
    }
    handlers = [(full_path(name), handler) for name, handler in handlers_map.items()]
    web_app.add_handlers(host_pattern, handlers)
