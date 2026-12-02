#!/bin/bash


export $(grep -v '^#' ./conf.env | sed 's/\r$//' | xargs)
APPS_KUBE_PATH="./kubernetes/process_zone/apps"

if [ -z "$APPS_QUOTA_CPU" ]; then
  echo "Set the CPU quota of the applications in conf.env file."
  exit 1
fi

if [ -z "$APPS_QUOTA_MEMORY" ]; then
  echo "Set the memory quota of the applications in conf.env file."
  exit 1
fi

if [ -z "$APPS_QUOTA_PODS" ]; then
  echo "Set the maximum number of running applications in conf.env file."
  exit 1
fi

if [ -z "$APPS_CPU_REQUEST" ]; then
  echo "Set the CPU request of an application in conf.env file."
  exit 1
fi

if [ -z "$APPS_CPU_LIMIT" ]; then
  echo "Set the CPU limit of an application in conf.env file."
  exit 1
fi

if [ -z "$APPS_MEMORY_REQUEST" ]; then
  echo "Set the memory request of an application in conf.env file."
  exit 1
fi

if [ -z "$APPS_MEMORY_LIMIT" ]; then
  echo "Set the memory limit of an application in conf.env file."
  exit 1
fi

mkdir -p $APPS_KUBE_PATH/volumes


###################################
# APPLICATIONS QUOTA
###################################
# Total of every running application of the namespace. A stopped app (0 replica) counts for nothing.
# Above the quota, the pod of a started app is refused (kubectl -n datalake-apps get events).
cat << EOF > $APPS_KUBE_PATH/volumes/resourcequota_apps.yml
apiVersion: v1
kind: ResourceQuota
metadata:
  name: apps
  namespace: datalake-apps
  labels:
    app.kubernetes.io/name: apps
    app.kubernetes.io/part-of: datalake-apps
spec:
  hard:
    limits.cpu: "$APPS_QUOTA_CPU"
    limits.memory: "$APPS_QUOTA_MEMORY"
    pods: "$APPS_QUOTA_PODS"
EOF


###################################
# APPLICATION RESOURCES
###################################
# Flask writes no resources in the pods : each container gets these values, and cannot ask for more.
cat << EOF > $APPS_KUBE_PATH/volumes/limitrange_apps.yml
apiVersion: v1
kind: LimitRange
metadata:
  name: apps
  namespace: datalake-apps
  labels:
    app.kubernetes.io/name: apps
    app.kubernetes.io/part-of: datalake-apps
spec:
  limits:
    - type: Container
      defaultRequest:
        cpu: "$APPS_CPU_REQUEST"
        memory: "$APPS_MEMORY_REQUEST"
      default:
        cpu: "$APPS_CPU_LIMIT"
        memory: "$APPS_MEMORY_LIMIT"
      max:
        cpu: "$APPS_CPU_LIMIT"
        memory: "$APPS_MEMORY_LIMIT"
EOF
