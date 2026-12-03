"""Cluster policies of the shared Airflow (module name fixed by Airflow, read from its config folder).

Multi-team asks for DAG ids unique across all the teams, and the task logs are put in
the project of the team found in the DAG id (datalake_swift.project_of_dag) :
- a DAG of a team bundle (bundle name = team name) has an id starting with "<team>__" ;
- a DAG of another bundle (shared DAGs) has no "__" in its id (a team name never has one).
A DAG that breaks the rule is not loaded, the error shows in the import errors of the UI.

On Kubernetes, the task pods of a team DAG get the label env.datalake/<team> (pod_mutation_hook) : the apps of
the environment of the team (team = environment) let them in.
"""

from pathlib import Path

from airflow.dag_processing.bundles.base import get_bundle_storage_root_path
from airflow.exceptions import AirflowClusterPolicyViolation


ENVIRONMENT_LABEL_PREFIX = "env.datalake/"


def dag_policy(dag):
    # Imported here : this module is loaded while Airflow starts, before the tools are needed
    from datalake_swift import team_projects

    try:
        # Swift bundles live in <bundle storage>/<bundle name>/dags/...
        bundle_name = Path(dag.fileloc).resolve().relative_to(get_bundle_storage_root_path().resolve()).parts[0]
    except (TypeError, ValueError, IndexError):
        bundle_name = None

    if bundle_name and bundle_name in team_projects():
        if not dag.dag_id.startswith(bundle_name + "__"):
            raise AirflowClusterPolicyViolation(
                f"DAG '{dag.dag_id}': the DAG ids of the team {bundle_name} must start with '{bundle_name}__'"
            )
    elif "__" in dag.dag_id:
        raise AirflowClusterPolicyViolation(
            f"DAG '{dag.dag_id}': '__' is kept for the DAGs of the teams (<team>__<name>)"
        )


def pod_mutation_hook(pod):
    """Label env.datalake/<team> = member on the pods of the KubernetesExecutor that run a task of a team DAG.

    The team comes from the annotation dag_id written by Airflow ("<team>__<name>", dag_policy above). The NetworkPolicy
    of the environment (namespace of its apps, written by Flask) lets in the pods with its label. Any other label
    env.datalake/ is removed (executor_config of a DAG...). The pods of KubernetesPodOperator get none : they are created
    by the account of the workers, and only the scheduler may set these labels (admission policy environment-labels).
    """
    from datalake_swift import team_projects

    if pod.metadata is None:
        return
    labels = {
        key: value
        for key, value in (pod.metadata.labels or {}).items()
        if not key.startswith(ENVIRONMENT_LABEL_PREFIX)
    }
    dag_id = (pod.metadata.annotations or {}).get("dag_id") or ""
    if "kubernetes_pod_operator" not in labels and "__" in dag_id:
        team = dag_id.split("__", 1)[0]
        if team in team_projects():
            labels[ENVIRONMENT_LABEL_PREFIX + team] = "member"
    pod.metadata.labels = labels
