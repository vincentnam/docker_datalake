#!/bin/bash


export $(grep -v '^#' ./conf.env | sed 's/\r$//' | xargs)
APPS_KUBE_PATH="./kubernetes/process_zone/apps"

if [ -z "$KUBE_APPS_DOMAIN" ]; then
  echo "Set the domain of the applications in conf.env file."
  exit 1
fi

if [ -z "$KUBE_PUBLIC_PORT" ]; then
  echo "Set the public port of Kubernetes in conf.env file."
  exit 1
fi

if [ -z "$WEB_GUI_URL" ]; then
  echo "Set the web GUI URL in conf.env file."
  exit 1
fi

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

if [ -z "$APPS_QUOTA_STORAGE" ]; then
  echo "Set the storage quota of the applications in conf.env file."
  exit 1
fi

if [ -z "$APPS_QUOTA_VOLUMES" ]; then
  echo "Set the maximum number of volumes of the applications in conf.env file."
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

# Public address of an app : <scheme>://<app>.<environment>.<KUBE_APPS_DOMAIN><port>, same scheme and port as the
# web GUI (Traefik serves both). No port in the address for 80 and 443.
APPS_PUBLIC_SCHEME="${WEB_GUI_URL%%://*}"
APPS_PUBLIC_PORT=":$KUBE_PUBLIC_PORT"
if [ "$KUBE_PUBLIC_PORT" = "80" ] || [ "$KUBE_PUBLIC_PORT" = "443" ]; then
  APPS_PUBLIC_PORT=""
fi

mkdir -p $APPS_KUBE_PATH/volumes


###################################
# APPLICATIONS SETTINGS (read by Flask)
###################################
# Flask creates one namespace per environment (datalake-apps-<project id>) the first time one of its apps is created,
# with these rules, written again at each new app (a change of conf.env applies at the next app of each environment) :
#  - ResourceQuota : total of the running apps of the environment (a stopped app counts for nothing), volumes
#  - LimitRange : resources of each container (Flask writes none in the pods, a container cannot ask for more)
#  - NetworkPolicy : in from Traefik and from the apps of the environment ; out to the apps of the environment, the DNS
#    and the public internet (private ranges refused, plus APPS_EGRESS_EXCEPT)
cat << EOF > $APPS_KUBE_PATH/volumes/configmap_apps_settings.yml
apiVersion: v1
kind: ConfigMap
metadata:
  name: apps-settings
  namespace: datalake
  labels:
    app.kubernetes.io/name: flask-app
    app.kubernetes.io/part-of: access-zone
data:
  APPS_DOMAIN: "$KUBE_APPS_DOMAIN"
  APPS_PUBLIC_SCHEME: "$APPS_PUBLIC_SCHEME"
  APPS_PUBLIC_PORT: "$APPS_PUBLIC_PORT"
  APPS_QUOTA_CPU: "$APPS_QUOTA_CPU"
  APPS_QUOTA_MEMORY: "$APPS_QUOTA_MEMORY"
  APPS_QUOTA_PODS: "$APPS_QUOTA_PODS"
  APPS_QUOTA_STORAGE: "$APPS_QUOTA_STORAGE"
  APPS_QUOTA_VOLUMES: "$APPS_QUOTA_VOLUMES"
  APPS_CPU_REQUEST: "$APPS_CPU_REQUEST"
  APPS_CPU_LIMIT: "$APPS_CPU_LIMIT"
  APPS_MEMORY_REQUEST: "$APPS_MEMORY_REQUEST"
  APPS_MEMORY_LIMIT: "$APPS_MEMORY_LIMIT"
  APPS_EGRESS_EXCEPT: "$APPS_EGRESS_EXCEPT"
EOF
