"""Airflow logging configuration sending the task logs to Swift (dags/logs/).

Used with [logging] logging_config_class = swift_task_log.LOGGING_CONFIG and
[logging] remote_logging left to False : Airflow takes REMOTE_TASK_LOG from
this module by itself (the workers upload, the API server reads).

The log of a task goes next to the DAGs of its team : project of the team found
in the DAG id (<team>__..., datalake_swift.project_of_dag), Airflow project otherwise.
"""

import logging
from copy import deepcopy
from pathlib import Path

import requests

from airflow.config_templates.airflow_local_settings import BASE_LOG_FOLDER, DEFAULT_LOGGING_CONFIG

from datalake_swift import LOGS_PREFIX, REQUEST_TIMEOUT, get_swift_session, object_url, project_of_dag

log = logging.getLogger(__name__)


class SwiftRemoteLogIO:
    """Upload and read the task logs in the logs/ folder of the Swift DAG container."""

    processors = ()

    def __init__(self, base_log_folder):
        self.base_log_folder = Path(base_log_folder).resolve()

    def upload(self, path, ti=None):
        local_file = Path(path)
        if not local_file.is_absolute():
            local_file = self.base_log_folder / local_file
        local_file = local_file.resolve()
        if not local_file.is_relative_to(self.base_log_folder) or not local_file.is_file():
            return
        new_lines = local_file.read_text()
        if not new_lines:
            return

        name = LOGS_PREFIX + local_file.relative_to(self.base_log_folder).as_posix()
        try:
            token, container_url = get_swift_session(project_of_dag(getattr(ti, "dag_id", None)))
            url = object_url(container_url, name)
            # A deferred task uploads the same log several times : keep what Swift already has
            response = requests.get(url, headers={"X-Auth-Token": token}, timeout=REQUEST_TIMEOUT)
            if response.status_code == 200 and response.text:
                separator = "" if response.text.endswith("\n") else "\n"
                new_lines = response.text + separator + new_lines
            elif response.status_code != 404:
                response.raise_for_status()
            response = requests.put(
                url,
                headers={"X-Auth-Token": token, "Content-Type": "text/plain; charset=utf-8"},
                data=new_lines.encode("utf-8"),
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
        except Exception as exception:
            log.warning("Could not upload the task log %s to Swift: %s", name, exception)
            return

        # Same as the S3 handler of Airflow : the local copy is emptied, the next upload only sends new lines
        local_file.write_text("")

    def read(self, relative_path, ti=None):
        name = LOGS_PREFIX + relative_path.lstrip("/")
        try:
            token, container_url = get_swift_session(project_of_dag(getattr(ti, "dag_id", None)))
            response = requests.get(
                object_url(container_url, name),
                headers={"X-Auth-Token": token},
                timeout=REQUEST_TIMEOUT,
            )
        except Exception as exception:
            return [f"Could not read {name} from Swift: {exception}"], None

        if response.status_code == 404:
            return [], None
        if response.status_code != 200:
            return [f"Could not read {name} from Swift: HTTP {response.status_code}"], None
        return [f"swift: {name}"], [response.text]


LOGGING_CONFIG = deepcopy(DEFAULT_LOGGING_CONFIG)
REMOTE_TASK_LOG = SwiftRemoteLogIO(BASE_LOG_FOLDER)
