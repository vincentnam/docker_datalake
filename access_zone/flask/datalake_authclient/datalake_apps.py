"""Applications of the users : one namespace per environment, one Deployment + Service (+ Ingress, volume, variables) per app.

Kubernetes platform only : Flask talks to the Kubernetes API with the account of its pod (ServiceAccount flask-app).
An environment with the service apps (Keystone project tagged rawdata and apps, see the Keystone bootstrap) gets the
namespace datalake-apps-<project id> the first time one of its apps is created : Flask creates it, gives itself the
role flask-app-apps in it, then writes its quota, resources and network rules (ConfigMap apps-settings). What Flask may
write is bounded by the ValidatingAdmissionPolicy flask-app-apps (kubernetes/process_zone/apps/admission).

- public app : served on its own domain <app>.<environment>.<APPS_DOMAIN> (Ingress read by Traefik), so its pages never
  share the origin of the web GUI (token, session) ;
- internal app (database...) : no route, the apps of the same environment reach it at <app>:<port>.

An app is stopped (0 replica) by any role but reader, removed only by its creator or an admin of the project
(bucket_owner, bucket_admin, admin). Its volume is kept unless asked : an app created again with the same name finds
its data.

On the docker-compose platform the routes answer 503.
"""

import json
import os
import re
import secrets
import time

import requests
from flask import Blueprint, current_app, g, jsonify, request
from kubernetes import client as kubernetes_client
from kubernetes import config as kubernetes_config
from kubernetes.client.rest import ApiException


NAMESPACE_PREFIX = "datalake-apps-"
# Role that Flask binds to itself in each namespace of the apps (kubernetes/process_zone/apps/rbac)
NAMESPACE_ROLE = "flask-app-apps"
FLASK_SERVICE_ACCOUNT = "flask-app"
FLASK_NAMESPACE = "datalake"
# Services of an environment = tags of its Keystone project
ENVIRONMENT_TAG = "rawdata"
APPS_TAG = "apps"
# Every role of the project manages the apps, but reader
READ_ONLY_ROLES = {"reader"}
# Remove any app of the project, not only their own (same roles as the administration panel of the web GUI)
PROJECT_ADMIN_ROLES = {"admin", "bucket_owner", "bucket_admin"}
# UID of every app : Pod Security "restricted" refuses root, whatever the USER of the image
APPS_RUN_AS_USER = 1000
STORAGE_CLASS = "apps-volumes"

APP_LABEL = "app.kubernetes.io/name"
PART_OF_LABEL = "app.kubernetes.io/part-of"
PROJECT_LABEL = "datalake/apps-project"
ENVIRONMENT_LABEL = "datalake/environment"
EXPOSURE_LABEL = "datalake/exposure"
# Ids of federated users are 64 characters : annotations, not labels
OWNER_ID_ANNOTATION = "datalake/owner-id"
OWNER_NAME_ANNOTATION = "datalake/owner-name"
# Label env.datalake/<environment> = member : notebooks of JupyterHub (groups of the user) and task pods of Airflow
# (team of the DAG) of the environment, let in by its apps. Set only by the hub and the Airflow scheduler (admission
# policy environment-labels).
ENVIRONMENT_POD_LABEL_PREFIX = "env.datalake/"
TOOLS_NAMESPACES = ["datalake-jupyter", "datalake-airflow"]

# Same rule as the Keystone bootstrap : the environment name is a label of the host of its apps
ENVIRONMENT_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PROJECT_ID_PATTERN = re.compile(r"^[a-z0-9]{1,48}$")
# Name of an app = name of its Service (DNS label starting with a letter) and first label of its host
APP_NAME_PATTERN = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")
IMAGE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")
VARIABLE_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
VOLUME_PATH_PATTERN = re.compile(r"^(/[A-Za-z0-9._-]+)+$")
MAX_VARIABLES = 50
MAX_VARIABLE_VALUE = 4096
MAX_VOLUME_SIZE_GI = 1024
# The app runs without root : it cannot listen on a port below 1024
MIN_PORT = 1024

# Waiting reasons of a container that only mean "not ready yet"
STARTING_REASONS = {"ContainerCreating", "PodInitializing"}
# Out of the namespace, the apps only reach the public internet : no service of the cluster, no private network
PRIVATE_RANGES = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10", "127.0.0.0/8"]


def _get_kubernetes_apis():
    """APIs of the cluster with the account of the Flask pod, None outside Kubernetes."""
    try:
        kubernetes_config.load_incluster_config()
    except kubernetes_config.ConfigException:
        return None
    return {
        "apps": kubernetes_client.AppsV1Api(),
        "core": kubernetes_client.CoreV1Api(),
        "networking": kubernetes_client.NetworkingV1Api(),
        "rbac": kubernetes_client.RbacAuthorizationV1Api(),
    }


def _kubernetes_error(api_exception):
    """Message of the Kubernetes API (quota exceeded, invalid object...), else its HTTP reason."""
    try:
        return json.loads(api_exception.body).get("message") or api_exception.reason
    except (TypeError, ValueError, AttributeError):
        return api_exception.reason


def _error_response(api_exception):
    # Refused by the cluster (quota, admission, invalid object) : the message is for the user
    status = 400 if api_exception.status in (403, 409, 422) else 502
    return jsonify({"error": _kubernetes_error(api_exception)}), status


def _keystone_error(exception):
    """Project not read : refused by Keystone (its HTTP status, policy.yaml) or Keystone not reached."""
    response = getattr(exception, "response", None)
    if response is not None:
        current_app.logger.warning("Keystone refused to read project %s : HTTP %s", g.user.get("project_id"),
                                   response.status_code)
        return jsonify({"error": f"Keystone refused to read the project (HTTP {response.status_code})"}), 502
    current_app.logger.warning("Keystone not reached : %s", exception)
    return jsonify({"error": "Keystone unavailable"}), 502


def _platform_error():
    return jsonify({"error": "Applications are only available on the Kubernetes platform"}), 503


def _namespace_of_project():
    project_id = g.user.get("project_id") or ""
    if not PROJECT_ID_PATTERN.match(project_id):
        return None
    return NAMESPACE_PREFIX + project_id


def _get_environment():
    """Name of the current project when it is an environment with the service apps, else None."""
    project_id = g.user.get("project_id")
    if not project_id:
        return None
    # A user can always read the project of their token
    keystone_url = os.getenv("KEYSTONE_URL", "http://keystone:5000/v3").rstrip("/")
    response = requests.get(
        f"{keystone_url}/projects/{project_id}",
        headers={"X-Auth-Token": g.user["access_token"]},
        timeout=10,
    )
    response.raise_for_status()
    project = response.json().get("project") or {}
    name = project.get("name") or ""
    tags = project.get("tags") or []
    if ENVIRONMENT_TAG not in tags or APPS_TAG not in tags or project.get("domain_id") != "default":
        return None
    if not ENVIRONMENT_PATTERN.match(name) or not 3 <= len(name) <= 50 or "name" in name:
        return None
    return name


def _can_manage_applications():
    return any(role not in READ_ONLY_ROLES for role in (g.user.get("roles") or []))


def _can_delete_application(deployment):
    """Creator of the app (id written at its creation) or admin of the project."""
    if not _can_manage_applications():
        return False
    if PROJECT_ADMIN_ROLES & set(g.user.get("roles") or []):
        return True
    owner_id = (deployment.metadata.annotations or {}).get(OWNER_ID_ANNOTATION)
    return bool(owner_id) and owner_id == g.user.get("id")


def _delete_if_present(delete, name):
    """Delete an object of an app ; already gone (404) is not an error."""
    try:
        delete(name)
    except ApiException as api_exception:
        if api_exception.status != 404:
            raise


def _host(app_name, environment):
    return f"{app_name}.{environment}.{os.getenv('APPS_DOMAIN', '')}"


def _public_url(app_name, environment):
    # Same scheme and port as the web GUI (Traefik serves both), no port for 80 / 443
    scheme = os.getenv("APPS_PUBLIC_SCHEME", "http")
    port = os.getenv("APPS_PUBLIC_PORT", "")
    return f"{scheme}://{_host(app_name, environment)}{port}/"


def _create_or_update(create, update, name, body):
    """Create an object ; when it exists, write it again (update) or keep it (update None).

    Just after the RoleBinding of a new namespace, the API server may not apply the new role yet :
    a refusal of RBAC ("... cannot create resource ...") is retried for a few seconds. A quota exceeded is also a 403,
    never retried.
    """
    for attempt in range(10):
        try:
            create(body)
            return
        except ApiException as api_exception:
            if api_exception.status == 409:
                if update is not None:
                    update(name, body)
                return
            if api_exception.status == 403 and " cannot " in str(_kubernetes_error(api_exception)) and attempt < 9:
                time.sleep(1)
                continue
            raise


# ----------------------------------------------------------------------------------------------------------------------
# Namespace of an environment
# ----------------------------------------------------------------------------------------------------------------------

def _build_namespace(namespace, project_id, environment):
    return {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": namespace,
            "labels": {
                PROJECT_LABEL: project_id,
                ENVIRONMENT_LABEL: environment,
                PART_OF_LABEL: "datalake",
                "datalake/zone": "process",
                # The images come from the users : a pod that breaks "restricted" is refused
                "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/enforce-version": "latest",
                "pod-security.kubernetes.io/warn": "restricted",
                "pod-security.kubernetes.io/audit": "restricted",
            },
        },
    }


def _build_role_binding(namespace):
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "RoleBinding",
        "metadata": {"name": NAMESPACE_ROLE, "namespace": namespace, "labels": {PART_OF_LABEL: "datalake-apps"}},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": NAMESPACE_ROLE},
        "subjects": [{"kind": "ServiceAccount", "name": FLASK_SERVICE_ACCOUNT, "namespace": FLASK_NAMESPACE}],
    }


def _build_resource_quota(namespace):
    # Total of the running apps of the environment (a stopped app counts for nothing) and of its volumes
    return {
        "apiVersion": "v1",
        "kind": "ResourceQuota",
        "metadata": {"name": "apps", "namespace": namespace, "labels": {PART_OF_LABEL: "datalake-apps"}},
        "spec": {
            "hard": {
                "limits.cpu": os.getenv("APPS_QUOTA_CPU", "4"),
                "limits.memory": os.getenv("APPS_QUOTA_MEMORY", "8Gi"),
                "pods": os.getenv("APPS_QUOTA_PODS", "10"),
                "requests.storage": os.getenv("APPS_QUOTA_STORAGE", "20Gi"),
                "persistentvolumeclaims": os.getenv("APPS_QUOTA_VOLUMES", "5"),
                "services.nodeports": "0",
                "services.loadbalancers": "0",
            }
        },
    }


def _build_limit_range(namespace):
    # Flask writes no resources in the pods : each container gets these values, and cannot ask for more
    return {
        "apiVersion": "v1",
        "kind": "LimitRange",
        "metadata": {"name": "apps", "namespace": namespace, "labels": {PART_OF_LABEL: "datalake-apps"}},
        "spec": {
            "limits": [
                {
                    "type": "Container",
                    "defaultRequest": {
                        "cpu": os.getenv("APPS_CPU_REQUEST", "50m"),
                        "memory": os.getenv("APPS_MEMORY_REQUEST", "128Mi"),
                    },
                    "default": {
                        "cpu": os.getenv("APPS_CPU_LIMIT", "500m"),
                        "memory": os.getenv("APPS_MEMORY_LIMIT", "2Gi"),
                    },
                    "max": {
                        "cpu": os.getenv("APPS_CPU_LIMIT", "500m"),
                        "memory": os.getenv("APPS_MEMORY_LIMIT", "2Gi"),
                    },
                }
            ]
        },
    }


def _build_network_policy(namespace, environment):
    # In : the apps of the environment, Traefik (public apps), the notebooks and Airflow tasks of the environment
    # (label env.datalake/<environment>). Out : the apps of the environment, the DNS of the cluster and the public
    # internet. Private ranges refused (pods 10.42.0.0/16 and Services 10.43.0.0/16 of k3s), plus APPS_EGRESS_EXCEPT
    # (public IP of the machine...).
    egress_except = PRIVATE_RANGES + [
        cidr.strip() for cidr in os.getenv("APPS_EGRESS_EXCEPT", "").split(",") if cidr.strip()
    ]
    kube_system = {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}}
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "apps", "namespace": namespace, "labels": {PART_OF_LABEL: "datalake-apps"}},
        "spec": {
            "podSelector": {},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [
                {"from": [{"podSelector": {}}]},
                {"from": [{
                    "namespaceSelector": kube_system,
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}},
                }]},
                {"from": [{
                    "namespaceSelector": {"matchExpressions": [{
                        "key": "kubernetes.io/metadata.name", "operator": "In", "values": TOOLS_NAMESPACES,
                    }]},
                    "podSelector": {"matchLabels": {ENVIRONMENT_POD_LABEL_PREFIX + environment: "member"}},
                }]},
            ],
            "egress": [
                {"to": [{"podSelector": {}}]},
                {
                    "to": [{"namespaceSelector": kube_system, "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                    "ports": [{"port": 53, "protocol": "UDP"}, {"port": 53, "protocol": "TCP"}],
                },
                {"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": egress_except}}]},
            ],
        },
    }


def _ensure_namespace(apis, namespace, project_id, environment):
    """Namespace of the environment with its rules, written again at each new app (they follow conf.env)."""
    core_api = apis["core"]
    try:
        core_api.read_namespace(namespace)
    except ApiException as api_exception:
        if api_exception.status != 404:
            raise
        try:
            core_api.create_namespace(_build_namespace(namespace, project_id, environment))
        except ApiException as create_exception:
            # Created meanwhile by another request
            if create_exception.status != 409:
                raise

    _create_or_update(
        lambda body: apis["rbac"].create_namespaced_role_binding(namespace, body),
        None, NAMESPACE_ROLE, _build_role_binding(namespace),
    )
    _create_or_update(
        lambda body: core_api.create_namespaced_resource_quota(namespace, body),
        lambda name, body: core_api.patch_namespaced_resource_quota(name, namespace, body),
        "apps", _build_resource_quota(namespace),
    )
    _create_or_update(
        lambda body: core_api.create_namespaced_limit_range(namespace, body),
        lambda name, body: core_api.patch_namespaced_limit_range(name, namespace, body),
        "apps", _build_limit_range(namespace),
    )
    _create_or_update(
        lambda body: apis["networking"].create_namespaced_network_policy(namespace, body),
        lambda name, body: apis["networking"].patch_namespaced_network_policy(name, namespace, body),
        "apps", _build_network_policy(namespace, environment),
    )


# ----------------------------------------------------------------------------------------------------------------------
# Objects of an app
# ----------------------------------------------------------------------------------------------------------------------

def _build_deployment(namespace, app_name, image, port, labels, environment, internal, secret_name, volume):
    container = {
        "name": "app",
        "image": image,
        "ports": [{"name": "app", "containerPort": port}],
        "env": [
            # The app is served at the root of its own domain
            {"name": "DATALAKE_APP_PATH", "value": "/"},
            {"name": "DATALAKE_APP_PORT", "value": str(port)},
            {"name": "DATALAKE_APP_URL", "value": "" if internal else _public_url(app_name, environment)},
        ],
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        },
    }
    pod_spec = {
        # The app never talks to the Kubernetes API, and does not see the other Services in its env
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": APPS_RUN_AS_USER,
            "runAsGroup": APPS_RUN_AS_USER,
            "fsGroup": APPS_RUN_AS_USER,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        # No resources here : the LimitRange of the namespace gives them
        "containers": [container],
    }
    if secret_name:
        container["envFrom"] = [{"secretRef": {"name": secret_name}}]
    if volume:
        container["volumeMounts"] = [{"name": "data", "mountPath": volume["path"]}]
        pod_spec["volumes"] = [{"name": "data", "persistentVolumeClaim": {"claimName": f"{app_name}-data"}}]

    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": app_name,
            "namespace": namespace,
            "labels": labels,
            "annotations": {
                OWNER_ID_ANNOTATION: g.user.get("id") or "",
                OWNER_NAME_ANNOTATION: g.user.get("username") or "",
            },
        },
        "spec": {
            "replicas": 1,
            # With a volume, the old pod stops before the new one starts : never two pods on the same data
            "strategy": {"type": "Recreate"} if volume else {"type": "RollingUpdate"},
            "selector": {"matchLabels": {APP_LABEL: app_name}},
            "template": {"metadata": {"labels": labels}, "spec": pod_spec},
        },
    }


def _build_service(namespace, app_name, port, labels):
    # Port of the container : the apps of the environment reach the app at <app>:<port> (database...)
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": app_name, "namespace": namespace, "labels": labels},
        "spec": {
            "selector": {APP_LABEL: app_name},
            "ports": [{"name": "app", "port": port, "targetPort": port}],
        },
    }


def _build_ingress(namespace, app_name, port, labels, environment):
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "Ingress",
        "metadata": {
            "name": app_name,
            "namespace": namespace,
            "labels": labels,
            "annotations": {"traefik.ingress.kubernetes.io/router.entrypoints": "web"},
        },
        "spec": {
            "rules": [{
                "host": _host(app_name, environment),
                "http": {"paths": [{
                    "path": "/",
                    "pathType": "Prefix",
                    "backend": {"service": {"name": app_name, "port": {"number": port}}},
                }]},
            }]
        },
    }


def _build_secret(namespace, secret_name, labels, variables):
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": secret_name, "namespace": namespace, "labels": labels},
        "type": "Opaque",
        "stringData": variables,
    }


def _build_volume_claim(namespace, app_name, labels, size_gi):
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": f"{app_name}-data", "namespace": namespace, "labels": labels},
        "spec": {
            "storageClassName": STORAGE_CLASS,
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": f"{size_gi}Gi"}},
        },
    }


# ----------------------------------------------------------------------------------------------------------------------
# Status of an app
# ----------------------------------------------------------------------------------------------------------------------

def _get_pod_problem(pod):
    """Why the pod of an app is not running (image not found, image running as root, crash...), else None."""
    for container_status in pod.status.container_statuses or []:
        waiting = container_status.state.waiting if container_status.state else None
        if waiting and waiting.reason and waiting.reason not in STARTING_REASONS:
            return f"{waiting.reason} : {waiting.message or ''}".rstrip(" :")
    for condition in pod.status.conditions or []:
        if condition.type == "PodScheduled" and condition.status == "False":
            return f"{condition.reason} : {condition.message or ''}".rstrip(" :")
    return None


def _get_deployment_problem(deployment):
    """Pod refused by the cluster (quota exceeded, Pod Security...), else None."""
    for condition in deployment.status.conditions or []:
        if condition.type == "ReplicaFailure" and condition.status == "True":
            return condition.message
        if condition.type == "Progressing" and condition.status == "False":
            return condition.message
    return None


def _describe_application(deployment, pods, environment):
    name = deployment.metadata.name
    container = deployment.spec.template.spec.containers[0]
    annotations = deployment.metadata.annotations or {}
    labels = deployment.metadata.labels or {}
    replicas = deployment.spec.replicas or 0
    ready_replicas = deployment.status.ready_replicas or 0
    port = container.ports[0].container_port if container.ports else None
    internal = labels.get(EXPOSURE_LABEL) == "internal"
    volume_mounts = container.volume_mounts or []

    message = None
    if replicas == 0:
        status = "stopped"
    elif ready_replicas > 0:
        status = "running"
    else:
        status = "starting"
        app_pods = [pod for pod in pods if (pod.metadata.labels or {}).get(APP_LABEL) == name]
        for pod in app_pods:
            message = _get_pod_problem(pod)
            if message:
                break
        if not message:
            message = _get_deployment_problem(deployment)
        if message:
            status = "error"

    return {
        "name": name,
        "image": container.image,
        "port": port,
        "internal": internal,
        "internal_address": f"{name}:{port}",
        # From the notebooks of JupyterHub and the Airflow tasks of the environment (other namespaces)
        "cluster_address": f"{name}.{deployment.metadata.namespace}.svc.cluster.local:{port}",
        "volume_path": volume_mounts[0].mount_path if volume_mounts else None,
        "owner": annotations.get(OWNER_NAME_ANNOTATION),
        "created_at": deployment.metadata.creation_timestamp.isoformat()
        if deployment.metadata.creation_timestamp else None,
        "replicas": replicas,
        "ready_replicas": ready_replicas,
        "status": status,
        "message": message,
        "url": None if internal or not environment else _public_url(name, environment),
        "can_delete": _can_delete_application(deployment),
    }


# ----------------------------------------------------------------------------------------------------------------------
# Checks of a new app
# ----------------------------------------------------------------------------------------------------------------------

def _read_variables(raw_variables):
    """Variables of the app as a dict, or an error message."""
    if raw_variables in (None, ""):
        return {}, None
    if not isinstance(raw_variables, list) or len(raw_variables) > MAX_VARIABLES:
        return None, f"Variables : a list of {MAX_VARIABLES} name / value pairs max"
    variables = {}
    for variable in raw_variables:
        if not isinstance(variable, dict):
            return None, "Variables : name / value pairs expected"
        name = str(variable.get("name") or "").strip()
        value = str(variable.get("value") if variable.get("value") is not None else "")
        if not name and not value:
            continue
        if not VARIABLE_PATTERN.match(name) or name.startswith("DATALAKE_"):
            return None, f"Variable '{name}' : letters, digits and _, not starting with a digit nor DATALAKE_"
        if len(value) > MAX_VARIABLE_VALUE:
            return None, f"Variable '{name}' : {MAX_VARIABLE_VALUE} characters max"
        variables[name] = value
    return variables, None


def _read_volume(raw_volume):
    """Volume of the app ({path, size}), None without volume, or an error message."""
    if not raw_volume:
        return None, None
    if not isinstance(raw_volume, dict):
        return None, "Volume : path and size expected"
    path = str(raw_volume.get("path") or "").strip().rstrip("/")
    if not path:
        return None, None
    if not VOLUME_PATH_PATTERN.match(path) or ".." in path.split("/"):
        return None, "Volume : absolute path of a folder (e.g. /data)"
    try:
        size = int(raw_volume.get("size"))
    except (TypeError, ValueError):
        return None, "Volume : size in Gi expected"
    if not 1 <= size <= MAX_VOLUME_SIZE_GI:
        return None, f"Volume : size between 1 and {MAX_VOLUME_SIZE_GI} Gi"
    return {"path": path, "size": size}, None


def create_apps_blueprint(login_required):
    """Routes /apps, protected by the login_required of the authentication client of app.py."""
    apps_blueprint = Blueprint("datalake_apps", __name__)

    @apps_blueprint.route("/apps", methods=["GET"])
    @login_required
    def list_applications():
        apis = _get_kubernetes_apis()
        if apis is None:
            return _platform_error()

        namespace = _namespace_of_project()
        if namespace is None:
            return jsonify({"error": "No project selected"}), 400
        try:
            environment = _get_environment()
        except (requests.RequestException, ValueError) as exception:
            return _keystone_error(exception)

        payload = {
            "applications": [],
            "environment": environment,
            # Host of a public app : <app>.<host_suffix>
            "host_suffix": f"{environment}.{os.getenv('APPS_DOMAIN', '')}" if environment else None,
            "can_manage": environment is not None and _can_manage_applications(),
        }
        try:
            apis["core"].read_namespace(namespace)
        except ApiException as api_exception:
            if api_exception.status == 404:
                return jsonify(payload), 200
            return _error_response(api_exception)

        try:
            deployments = apis["apps"].list_namespaced_deployment(namespace)
            pods = apis["core"].list_namespaced_pod(namespace)
        except ApiException as api_exception:
            return _error_response(api_exception)

        applications = [_describe_application(deployment, pods.items, environment) for deployment in deployments.items]
        applications.sort(key=lambda application: application["name"])
        payload["applications"] = applications
        return jsonify(payload), 200

    @apps_blueprint.route("/apps", methods=["POST"])
    @login_required
    def create_application():
        apis = _get_kubernetes_apis()
        if apis is None:
            return _platform_error()

        namespace = _namespace_of_project()
        if namespace is None:
            return jsonify({"error": "No project selected"}), 400
        if not _can_manage_applications():
            return jsonify({"error": "A role other than reader is needed in this project"}), 403
        try:
            environment = _get_environment()
        except (requests.RequestException, ValueError) as exception:
            return _keystone_error(exception)
        if environment is None:
            return jsonify({"error": "This project is not an environment with the service apps"}), 403

        request_payload = request.get_json(silent=True) or {}
        app_name = str(request_payload.get("name") or "").strip()
        image = str(request_payload.get("image") or "").strip()
        internal = request_payload.get("internal") is True
        try:
            port = int(request_payload.get("port"))
        except (TypeError, ValueError):
            return jsonify({"error": "Port must be a number"}), 400

        if not APP_NAME_PATTERN.match(app_name):
            return jsonify({"error": "Name : lowercase letters, digits and -, starting with a letter, 63 max"}), 400
        if not IMAGE_PATTERN.match(image):
            return jsonify({"error": "Invalid image (e.g. docker.io/user/image:tag)"}), 400
        if not MIN_PORT <= port <= 65535:
            return jsonify({"error": f"Port between {MIN_PORT} and 65535 (the app runs without root)"}), 400
        variables, error = _read_variables(request_payload.get("variables"))
        if error:
            return jsonify({"error": error}), 400
        volume, error = _read_volume(request_payload.get("volume"))
        if error:
            return jsonify({"error": error}), 400

        project_id = g.user["project_id"]
        labels = {
            APP_LABEL: app_name,
            PART_OF_LABEL: "datalake-apps",
            PROJECT_LABEL: project_id,
            EXPOSURE_LABEL: "internal" if internal else "public",
        }

        try:
            _ensure_namespace(apis, namespace, project_id, environment)

            try:
                apis["apps"].read_namespaced_deployment(app_name, namespace)
                return jsonify({"error": f"Application '{app_name}' already exists"}), 409
            except ApiException as api_exception:
                if api_exception.status != 404:
                    raise

            # Volume first : the quota of the environment refuses it before anything else is created.
            # Already there (app created before, removed by hand) : kept with its data.
            if volume:
                _create_or_update(
                    lambda body: apis["core"].create_namespaced_persistent_volume_claim(namespace, body),
                    None, f"{app_name}-data", _build_volume_claim(namespace, app_name, labels, volume["size"]),
                )
            # Variables in a Secret of their own, never read back by Flask. Random suffix : a Secret left by a
            # failed attempt never blocks a new one.
            secret_name = None
            if variables:
                secret_name = f"{app_name}-env-{secrets.token_hex(3)}"
                apis["core"].create_namespaced_secret(
                    namespace, _build_secret(namespace, secret_name, labels, variables)
                )
            apis["apps"].create_namespaced_deployment(
                namespace,
                _build_deployment(namespace, app_name, image, port, labels, environment, internal, secret_name, volume),
            )
            # Service already there (app created before, then removed by hand) : kept as is
            _create_or_update(
                lambda body: apis["core"].create_namespaced_service(namespace, body),
                None, app_name, _build_service(namespace, app_name, port, labels),
            )
            if not internal:
                _create_or_update(
                    lambda body: apis["networking"].create_namespaced_ingress(namespace, body),
                    None, app_name, _build_ingress(namespace, app_name, port, labels, environment),
                )
        except ApiException as api_exception:
            return _error_response(api_exception)

        return jsonify({
            "name": app_name,
            "url": None if internal else _public_url(app_name, environment),
            "internal_address": f"{app_name}:{port}",
            "cluster_address": f"{app_name}.{namespace}.svc.cluster.local:{port}",
        }), 201

    @apps_blueprint.route("/apps/<app_name>/scale", methods=["POST"])
    @login_required
    def scale_application(app_name):
        apis = _get_kubernetes_apis()
        if apis is None:
            return _platform_error()

        namespace = _namespace_of_project()
        if namespace is None:
            return jsonify({"error": "No project selected"}), 400
        if not _can_manage_applications():
            return jsonify({"error": "A role other than reader is needed in this project"}), 403

        request_payload = request.get_json(silent=True) or {}
        replicas = request_payload.get("replicas")
        if isinstance(replicas, bool) or replicas not in (0, 1):
            return jsonify({"error": "replicas must be 0 (stop) or 1 (start)"}), 400

        # The namespace comes from the project of the token : an app of another project is never reached
        try:
            apis["apps"].read_namespaced_deployment(app_name, namespace)
        except ApiException as api_exception:
            if api_exception.status in (403, 404):
                return jsonify({"error": "Application not found"}), 404
            return _error_response(api_exception)

        try:
            apis["apps"].patch_namespaced_deployment_scale(app_name, namespace, {"spec": {"replicas": replicas}})
        except ApiException as api_exception:
            return _error_response(api_exception)

        return jsonify({"name": app_name, "replicas": replicas}), 200

    @apps_blueprint.route("/apps/<app_name>", methods=["DELETE"])
    @login_required
    def delete_application(app_name):
        """Remove an app : Ingress, Deployment, Service, Secret of its variables. Volume only with ?delete_volume=true."""
        apis = _get_kubernetes_apis()
        if apis is None:
            return _platform_error()

        namespace = _namespace_of_project()
        if namespace is None:
            return jsonify({"error": "No project selected"}), 400
        if not APP_NAME_PATTERN.match(app_name):
            return jsonify({"error": "Application not found"}), 404
        delete_volume = request.args.get("delete_volume") == "true"

        # The namespace comes from the project of the token : an app of another project is never reached
        try:
            deployment = apis["apps"].read_namespaced_deployment(app_name, namespace)
        except ApiException as api_exception:
            if api_exception.status in (403, 404):
                return jsonify({"error": "Application not found"}), 404
            return _error_response(api_exception)
        if not _can_delete_application(deployment):
            return jsonify({"error": "Only the creator of the app or an admin of the project can remove it"}), 403

        # Names read in the Deployment written by Flask : Flask never lists nor reads the Secrets
        pod_spec = deployment.spec.template.spec
        secret_names = [
            env_from.secret_ref.name
            for container in pod_spec.containers
            for env_from in (container.env_from or [])
            if env_from.secret_ref and env_from.secret_ref.name.startswith(f"{app_name}-env-")
        ]
        claim_names = [
            volume.persistent_volume_claim.claim_name
            for volume in (pod_spec.volumes or [])
            if volume.persistent_volume_claim and volume.persistent_volume_claim.claim_name == f"{app_name}-data"
        ]

        core_api = apis["core"]
        try:
            # Route first : nothing reaches the app any more while it is removed
            _delete_if_present(lambda name: apis["networking"].delete_namespaced_ingress(name, namespace), app_name)
            _delete_if_present(
                lambda name: apis["apps"].delete_namespaced_deployment(name, namespace, propagation_policy="Background"),
                app_name,
            )
            _delete_if_present(lambda name: core_api.delete_namespaced_service(name, namespace), app_name)
            for secret_name in secret_names:
                _delete_if_present(lambda name: core_api.delete_namespaced_secret(name, namespace), secret_name)
            # The volume goes once its pod is stopped (protection of Kubernetes). StorageClass apps-volumes in Retain :
            # its files stay on the disk of the machine until an admin removes them.
            if delete_volume:
                for claim_name in claim_names:
                    _delete_if_present(
                        lambda name: core_api.delete_namespaced_persistent_volume_claim(name, namespace), claim_name
                    )
        except ApiException as api_exception:
            return _error_response(api_exception)

        volume = None
        if claim_names:
            volume = "deleted" if delete_volume else "kept"
        return jsonify({"name": app_name, "volume": volume}), 200

    return apps_blueprint
