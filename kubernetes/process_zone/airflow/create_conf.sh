#!/bin/bash


export $(grep -v '^#' ./conf.env | sed 's/\r$//' | xargs)
AIRFLOW_PATH="./process_zone/airflow"
AIRFLOW_KUBE_PATH="./kubernetes/process_zone/airflow"

if [ -z "$AIRFLOW_CHART_VERSION" ]; then
  echo "Set the Airflow chart version in conf.env file."
  exit 1
fi

if [ -z "$AIRFLOW_VERSION" ]; then
  echo "Set the Airflow version in conf.env file."
  exit 1
fi

if [ -z "$AIRFLOW_ADMIN" ]; then
  echo "Set the Airflow admin username in conf.env file."
  exit 1
fi

if [ -z "$AIRFLOW_SWIFT_USER" ]; then
  echo "Set the Airflow Swift service user in conf.env file."
  exit 1
fi

if [ -z "$AIRFLOW_SWIFT_PASSWORD" ]; then
  echo "Set the Airflow Swift service password in conf.env file."
  exit 1
fi

if [ -z "$AIRFLOW_SWIFT_PROJECT" ]; then
  echo "Set the Airflow Swift project in conf.env file."
  exit 1
fi

if [ -z "$AIRFLOW_POSTGRES_PASSWORD" ]; then
  echo "Set the Airflow PostgreSQL password in conf.env file."
  exit 1
fi

if [ -z "$SHARED_GROUP_PREFIX" ]; then
  echo "Set the shared group prefix in conf.env file."
  exit 1
fi

if [ -z "$WEB_GUI_URL" ]; then
  echo "Set the web GUI URL in conf.env file."
  exit 1
fi

# Airflow runs in the datalake-airflow namespace : Flask is reached by its full Service name
FLASK_URL="http://flask-app.datalake.svc.cluster.local:5000"
# Public URL of Airflow : /airflow/ of the nginx-proxy, like /hub/ for JupyterHub
AIRFLOW_BASE_URL="${WEB_GUI_URL%/}/airflow"

mkdir -p $AIRFLOW_KUBE_PATH/volumes


###################################
# AIRFLOW POSTGRESQL
###################################
# POSTGRES_PASSWORD : read by the PostgreSQL pod (user and database "airflow" created at first start).
# connection : read by the chart (data.metadataSecretName). The password goes in a URL : no @ : / ? # inside.
cat << EOF > $AIRFLOW_KUBE_PATH/volumes/secret_airflow_postgres.yml
apiVersion: v1
kind: Secret
metadata:
  name: airflow-postgres
  namespace: datalake-airflow
  labels:
    app.kubernetes.io/name: airflow-postgres
    app.kubernetes.io/part-of: process-zone
type: Opaque
stringData:
  POSTGRES_PASSWORD: "$AIRFLOW_POSTGRES_PASSWORD"
  connection: "postgresql://airflow:$AIRFLOW_POSTGRES_PASSWORD@airflow-postgres.datalake-airflow.svc.cluster.local:5432/airflow"
EOF
chmod 600 $AIRFLOW_KUBE_PATH/volumes/secret_airflow_postgres.yml


###################################
# AIRFLOW SWIFT SERVICE ACCOUNT
###################################
# Password of the Keystone service account (created by the Keystone bootstrap), given to every Airflow pod
cat << EOF > $AIRFLOW_KUBE_PATH/volumes/secret_airflow_swift.yml
apiVersion: v1
kind: Secret
metadata:
  name: airflow-swift
  namespace: datalake-airflow
  labels:
    app.kubernetes.io/name: airflow
    app.kubernetes.io/part-of: process-zone
type: Opaque
stringData:
  password: "$AIRFLOW_SWIFT_PASSWORD"
EOF
chmod 600 $AIRFLOW_KUBE_PATH/volumes/secret_airflow_swift.yml


###################################
# AIRFLOW KEYS (fernet, API, JWT)
###################################
# Created ONCE, straight in the cluster (never written on disk, never in git) :
#  - a new fernet key makes the connections and variables of the database unreadable
#  - new API / JWT keys log every user out
# Keys given to the chart by fernetKeySecretName, apiSecretKeySecretName and jwtSecretName :
# without them the chart would make new ones at each upgrade.
kubectl apply --server-side -f $AIRFLOW_KUBE_PATH/namespace_datalake_airflow.yml

if kubectl -n datalake-airflow get secret airflow-keys >/dev/null 2>&1; then
  echo "Secret airflow-keys already in the cluster : keys kept."
else
  kubectl -n datalake-airflow create secret generic airflow-keys \
    --from-literal=fernet-key="$(head -c 32 /dev/urandom | base64 | tr '+/' '-_')" \
    --from-literal=api-secret-key="$(head -c 32 /dev/urandom | base64)" \
    --from-literal=jwt-secret="$(head -c 32 /dev/urandom | base64)"
  kubectl -n datalake-airflow label secret airflow-keys app.kubernetes.io/name=airflow app.kubernetes.io/part-of=process-zone
fi


###################################
# AIRFLOW TOOLS
###################################
# Python modules of the service folder ($AIRFLOW_PATH/tools), mounted one by one in /opt/airflow/config
# of every Airflow pod (PYTHONPATH, set in the chart below). airflow_local_settings.py goes through the
# airflowLocalSettings value of the chart instead : the chart mounts its own file at the same place.
cat << EOF > $AIRFLOW_KUBE_PATH/volumes/configmap_airflow_tools.yml
apiVersion: v1
kind: ConfigMap
metadata:
  name: airflow-tools
  namespace: datalake-airflow
  labels:
    app.kubernetes.io/name: airflow
    app.kubernetes.io/part-of: process-zone
data:
  datalake_swift.py: |
$(sed -e 's/\r$//' -e 's/^/    /' $AIRFLOW_PATH/tools/datalake_swift.py)
  swift_dag_bundle.py: |
$(sed -e 's/\r$//' -e 's/^/    /' $AIRFLOW_PATH/tools/swift_dag_bundle.py)
  swift_task_log.py: |
$(sed -e 's/\r$//' -e 's/^/    /' $AIRFLOW_PATH/tools/swift_task_log.py)
  datalake_auth_manager.py: |
$(sed -e 's/\r$//' -e 's/^/    /' $AIRFLOW_PATH/tools/datalake_auth_manager.py)
EOF


###################################
# AIRFLOW (official chart)
###################################
# Installed by k3s itself (HelmChart object, like JupyterHub) : no helm tool needed.
# Values of the chart : https://airflow.apache.org/docs/helm-chart/stable/parameters-ref.html
# The DAG bundles (one per team) are not here : the -r of start.sh adds them with a HelmChartConfig
# (helmchartconfig_airflow_bundles.yml), once the Keystone bootstrap gave the list of the teams.
cat << EOF > $AIRFLOW_KUBE_PATH/volumes/helmchart_airflow.yml
apiVersion: helm.cattle.io/v1
kind: HelmChart
metadata:
  name: airflow
  namespace: kube-system
spec:
  repo: https://airflow.apache.org
  chart: airflow
  version: "$AIRFLOW_CHART_VERSION"
  targetNamespace: datalake-airflow
  createNamespace: false
  valuesContent: |-
    airflowVersion: "$AIRFLOW_VERSION"
    defaultAirflowTag: "$AIRFLOW_VERSION"
    executor: KubernetesExecutor
    postgresql:
      enabled: false                        # dedicated PostgreSQL, deployed by start.sh (pods/statefulset_airflow_postgres.yml)
    redis:
      enabled: false                        # Celery only
    statsd:
      enabled: false
    data:
      metadataSecretName: airflow-postgres
    fernetKeySecretName: airflow-keys
    apiSecretKeySecretName: airflow-keys
    jwtSecretName: airflow-keys
    createUserJob:
      enabled: false                        # no local Airflow user : the users come from Flask (datalake_auth_manager.py)
    migrateDatabaseJob:
      args:                                 # the teams of the bundles are created in the database after each migration
        - "bash"
        - "-c"
        - "airflow db migrate && airflow teams sync"
    triggerer:
      persistence:
        enabled: false                      # task logs go to Swift : no disk for the triggerer
    env:
      - name: PYTHONPATH                    # the tools below, also for the task pods
        value: /opt/airflow/config
      - name: DATALAKE_FLASK_URL
        value: "$FLASK_URL"
      - name: AIRFLOW_SWIFT_USER
        value: "$AIRFLOW_SWIFT_USER"
      - name: AIRFLOW_SWIFT_PROJECT
        value: "$AIRFLOW_SWIFT_PROJECT"
      - name: SHARED_GROUP_PREFIX
        value: "$SHARED_GROUP_PREFIX"
      - name: AIRFLOW_ADMIN
        value: "$AIRFLOW_ADMIN"
    secret:
      - envName: AIRFLOW_SWIFT_PASSWORD
        secretName: airflow-swift
        secretKey: password
    volumes:
      - name: airflow-tools
        configMap:
          name: airflow-tools
    volumeMounts:
      - {name: airflow-tools, mountPath: /opt/airflow/config/datalake_swift.py, subPath: datalake_swift.py, readOnly: true}
      - {name: airflow-tools, mountPath: /opt/airflow/config/swift_dag_bundle.py, subPath: swift_dag_bundle.py, readOnly: true}
      - {name: airflow-tools, mountPath: /opt/airflow/config/swift_task_log.py, subPath: swift_task_log.py, readOnly: true}
      - {name: airflow-tools, mountPath: /opt/airflow/config/datalake_auth_manager.py, subPath: datalake_auth_manager.py, readOnly: true}
    airflowLocalSettings: |-
$(sed -e 's/\r$//' -e 's/^/      /' $AIRFLOW_PATH/tools/airflow_local_settings.py)
    config:
      core:
        auth_manager: datalake_auth_manager.DatalakeAuthManager
        multi_team: "True"
      api:
        base_url: "$AIRFLOW_BASE_URL"
      logging:
        logging_config_class: swift_task_log.LOGGING_CONFIG
EOF
chmod 600 $AIRFLOW_KUBE_PATH/volumes/helmchart_airflow.yml
